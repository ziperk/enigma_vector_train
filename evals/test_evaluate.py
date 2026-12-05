import csv
from pathlib import Path
import subprocess
import sys
import tempfile
import unittest
from unittest.mock import patch

from evals.evaluate import (
    InvalidInput,
    add_control_example,
    evaluate_predictions,
    load_csv,
    write_blind_review,
)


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


    def test_callable_scores_and_errors_match_cli(self):
        rows = self.rows.copy()
        rows[16] = ("control-00", 0, "self")
        cli = self.evaluate(rows)
        self.assertEqual(cli.returncode, 0, cli.stderr)
        result = evaluate_predictions(self.root / "predictions.csv", data_dir=self.root)
        self.assertEqual(result.splits["open"].decision_accuracy, 1)
        self.assertEqual(result.splits["control"].decision_accuracy, 15 / 16)
        self.assertEqual(result.splits["all"].decision_accuracy, 31 / 32)
        self.assertEqual(result.splits["control"].handoff_to_self_ids, ("control-00",))
        self.assertEqual(result.splits["control"].errors["control-00"], (("0", "handoff"), ("0", "self")))
        self.assertIn(result.reference_version, cli.stdout)
        self.assertTrue(result.passes_control)

    def test_blind_review_contains_control_text_without_gold(self):
        (self.control / "control_labels.csv").unlink()
        output = self.root / "review.csv"
        self.assertEqual(write_blind_review(output, data_dir=self.root), 16)
        with output.open(encoding="utf-8", newline="") as source:
            rows = list(csv.DictReader(source))
        self.assertEqual([row["id"] for row in rows], [row[0] for row in self.rows[16:]])
        for row in rows:
            self.assertEqual(row["text"], "Учебный пример")
            self.assertFalse(any(row[column] for column in ("intent_id", "decision", "reason")))

    def test_add_control_example_keeps_original_and_scores_new_version(self):
        output = self.root / "expanded"
        text = 'Новый пример, с "кавычками"\nи переносом строки'
        original = (self.root / "messages.csv").read_bytes()
        add_control_example("new-01", text, 7, "self", output_dir=output, data_dir=self.root)
        self.assertEqual((self.root / "messages.csv").read_bytes(), original)
        self.assertEqual(load_csv(output / "messages.csv", ("id", "text"))["new-01"], (text,))
        self.assertEqual(load_csv(output / "evaluation_split.csv", ("id", "split"))["new-01"], ("control",))
        private_gold = output / "check_reference" / "control_labels.csv"
        self.assertEqual(load_csv(private_gold, self.columns)["new-01"], ("7", "self"))
        self.assertEqual((output / "open_labels.csv").read_bytes(),
                         (self.root / "open_labels.csv").read_bytes().replace(b"\r\n", b"\n"))
        self.write("predictions.csv", self.columns, [*self.rows, ("new-01", 7, "self")])
        result = evaluate_predictions(self.root / "predictions.csv", data_dir=output)
        self.assertEqual(result.splits["control"].total, 17)
        self.assertEqual(result.splits["control"].macro_f1, 1)

    def test_add_control_example_rejects_invalid_or_repeated_id_without_creating_version(self):
        output = self.root / "expanded"
        for record_id, label, decision in (("open-00", 2, "self"), ("new-01", 16, "self"), ("new-01", 2, "other")):
            with self.subTest(record_id=record_id, label=label, decision=decision):
                with self.assertRaises(InvalidInput):
                    add_control_example(record_id, "Пример", label, decision, output_dir=output, data_dir=self.root)
                self.assertFalse(output.exists())


    def test_add_control_example_does_not_publish_partial_version_on_write_error(self):
        output = self.root / "expanded"
        with patch("evals.evaluate.write_records", side_effect=(None, None, OSError("disk full"))):
            with self.assertRaisesRegex(OSError, "disk full"):
                add_control_example("new-01", "Пример", 2, "self", output_dir=output, data_dir=self.root)
        self.assertFalse(output.exists())
        self.assertEqual(list(self.root.glob(".evals-*")), [])


if __name__ == "__main__":
    unittest.main()
