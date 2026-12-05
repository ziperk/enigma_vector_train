import csv
from pathlib import Path
from tempfile import TemporaryDirectory
import unittest

from evals.challenges import REFERENCE_COLUMNS, evaluate_challenges
from evals.evaluate import COLUMNS, MESSAGE_COLUMNS, InvalidInput


class ChallengeTests(unittest.TestCase):
    def setUp(self):
        directory = TemporaryDirectory()
        self.addCleanup(directory.cleanup)
        self.root = Path(directory.name)
        self.messages = self.write("messages.csv", MESSAGE_COLUMNS, [
            ("e001", "Верните деньги"),
            ("e002", "Здрасьте"),
        ])
        self.reference = self.write("reference.csv", REFERENCE_COLUMNS, [
            ("e001", "полномочия", "4", "handoff", "Нужен оператор"),
            ("e002", "опечатки", "0", "clarify", "Цель не указана"),
        ])

    def write(self, filename, columns, rows):
        path = self.root / filename
        with path.open("w", encoding="utf-8", newline="") as output:
            writer = csv.writer(output)
            writer.writerow(columns)
            writer.writerows(rows)
        return path

    def test_scores_by_scenario_and_reports_handoff_error_by_id(self):
        predictions = self.write("predictions.csv", COLUMNS, [
            ("e002", "0", "clarify"),
            ("e001", "4", "self"),
        ])
        _, scores, totals, failures = evaluate_challenges(self.messages, self.reference, predictions)
        self.assertEqual(scores.decision_accuracy, 0.5)
        self.assertEqual(scores.handoff_to_self_ids, ("e001",))
        self.assertEqual(totals, {"полномочия": 1, "опечатки": 1})
        self.assertEqual(failures, {"полномочия": 1})

    def test_rejects_missing_challenge_predictions(self):
        predictions = self.write("predictions.csv", COLUMNS, [("e001", "4", "self")])
        with self.assertRaisesRegex(InvalidInput, "Пропущенные ID: e002"):
            evaluate_challenges(self.messages, self.reference, predictions)
