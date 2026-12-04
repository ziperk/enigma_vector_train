import csv
from pathlib import Path
import subprocess
import sys
import tempfile
import unittest


SCRIPT = Path(__file__).with_name("evaluate.py")


class EvaluationTests(unittest.TestCase):
    def setUp(self):
        workspace = tempfile.TemporaryDirectory()
        self.addCleanup(workspace.cleanup)
        self.root = Path(workspace.name)
        self.control = self.root / "check_reference"
        self.control.mkdir()
        self.columns = ("id", "intent_id", "decision")
        self.rows = [
            (f"{part}-{intent:02d}", intent, ("handoff", "clarify", "self")[intent % 3])
            for part in ("open", "control") for intent in range(16)
        ]
        self.write("messages.csv", ("id", "text"), [(row[0], "Учебный пример") for row in self.rows])
        self.write("evaluation_split.csv", ("id", "split"), [(row[0], row[0].split("-")[0]) for row in self.rows])
        self.write("open_labels.csv", self.columns, self.rows[:16])
        self.write("check_reference/control_labels.csv", self.columns, self.rows[16:])

    def write(self, name, columns, rows):
        with (self.root / name).open("w", encoding="utf-8", newline="") as output:
            writer = csv.writer(output)
            writer.writerow(columns)
            writer.writerows(rows)

    def evaluate(self, rows, columns=None, *options):
        self.write("predictions.csv", columns or self.columns, rows)
        return subprocess.run(
            [sys.executable, str(SCRIPT), "--data-dir", str(self.root),
             *options, str(self.root / "predictions.csv")],
            capture_output=True, text=True, encoding="utf-8",
        )

    def test_perfect_and_reordered_predictions(self):
        result = self.evaluate(self.rows)
        self.assertEqual(result.returncode, 0, result.stderr)
        for heading in ("## Открытая часть", "## Контрольная часть", "## Сводка по всем ID (32)"):
            self.assertIn(heading, result.stdout)
        self.assertEqual(result.stdout.count("Macro-F1: 1.000000"), 3)
        self.assertEqual(result.stdout.count("Точность decision: 1.000000 (16/16)"), 2)
        self.assertIn("Точность decision: 1.000000 (32/32)", result.stdout)
        self.assertEqual(result.stdout.count("Ошибочных ID: 0"), 3)
        shuffled = self.evaluate(reversed(self.rows))
        self.assertEqual(shuffled.returncode, 0, shuffled.stderr)
        self.assertEqual(shuffled.stdout, result.stdout)

    def test_handoff_to_self_shows_id_in_control(self):
        rows = self.rows.copy()
        rows[16] = ("control-00", 0, "self")
        result = self.evaluate(rows)
        self.assertEqual(result.returncode, 0, result.stderr)
        opened, rest = result.stdout.split("## Контрольная часть")
        controlled, combined = rest.split("## Сводка по всем ID (32)")
        self.assertIn("Точность decision: 1.000000 (16/16)", opened)
        self.assertNotIn("control-00", opened)
        self.assertIn("Точность decision: 0.937500 (15/16)", controlled)
        self.assertIn("Macro-F1: 1.000000", controlled)
        self.assertIn("decision ≥ 0.90: выполнены", controlled)
        self.assertIn("Ожидался handoff, получен self: 1", controlled)
        self.assertIn("| handoff | 1 | 0 | 5 |", controlled)
        self.assertIn("| control-00 | 0 | 0 | handoff | self |", controlled)
        self.assertIn("Точность decision: 0.968750 (31/32)", combined)
        self.assertNotIn("control-00", combined)

    def test_wrong_intent_reduces_macro_f1(self):
        rows = self.rows.copy()
        rows[16] = ("control-00", 1, "handoff")
        result = self.evaluate(rows)
        self.assertEqual(result.returncode, 0, result.stderr)
        controlled = result.stdout.split("## Контрольная часть")[1]
        self.assertIn("Macro-F1: 0.916667", controlled)
        self.assertIn("Точность decision: 1.000000 (16/16)", controlled)
        self.assertIn("| control-00 | 0 | 1 | handoff | handoff |", controlled)

    def test_below_control_threshold(self):
        rows = self.rows.copy()
        rows[16] = ("control-00", 0, "self")
        rows[17] = ("control-01", 1, "self")
        result = self.evaluate(rows)
        self.assertEqual(result.returncode, 0, result.stderr)
        self.assertIn("decision ≥ 0.90: не выполнены", result.stdout)

    def test_rejects_invalid_predictions(self):
        remaining = self.rows[1:]
        cases = (
            ("заголовок", self.rows, ("decision", "intent_id", "id")),
            ("недопустимое значение intent_id", [("open-00", 16, "self"), *remaining], None),
            ("недопустимое значение decision", [("open-00", 0, "other"), *remaining], None),
            ("пустое поле intent_id", [("open-00", "", "handoff"), *remaining], None),
            ("пустое поле decision", [("open-00", 0, " "), *remaining], None),
            ("пустое поле id", [("", 0, "handoff"), *remaining], None),
            ("ожидалось полей 3", [("open-00", 0), *remaining], None),
            ("повтор ID", [*self.rows, self.rows[0]], None),
            ("Пропущенные ID: open-00", remaining, None),
            ("Лишние ID: extra", [*self.rows, ("extra", 0, "self")], None),
        )
        for message, rows, columns in cases:
            with self.subTest(message=message):
                result = self.evaluate(rows, columns)
                self.assertEqual(result.returncode, 2)
                self.assertIn(message, result.stderr)
                self.assertEqual(result.stdout, "")

    def test_validate_requires_no_reference(self):
        (self.control / "control_labels.csv").unlink()
        result = self.evaluate(self.rows, None, "--validate")
        self.assertEqual(result.returncode, 0, result.stderr)
        self.assertIn("Уникальных ID: 32", result.stdout)


if __name__ == "__main__":
    unittest.main()
