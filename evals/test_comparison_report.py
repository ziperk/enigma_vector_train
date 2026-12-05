import unittest

from evals.comparison_report import render, summarize


BALANCE = {"topic": "motif", "intent_id": 15, "decision": "self"}
BLOCK = {"topic": "motif", "intent_id": 6, "decision": "handoff", "dialogue_act": "followup"}
REFERENCE = {"a": {**BALANCE, "group": "баланс"}, "b": {**BLOCK, "group": "блокировка"}}


def outcome(variant, case_id, prediction, ms, calls=()):
    return {"variant": variant, "id": case_id, "repeat": 1, "prediction": prediction,
            "elapsed_ms": ms, "attempts": list(calls)}


class ComparisonReportTests(unittest.TestCase):
    def test_denominators_include_failures_and_only_contextual_acts(self):
        rows = [outcome("deepseek", "a", None, 3500), outcome("deepseek", "b", BLOCK, 700),
                outcome("jev_gpt", "a", BALANCE, 400), outcome("jev_gpt", "b", {**BLOCK, "dialogue_act": "close"}, 1200)]
        report = summarize(rows, REFERENCE, {})
        ds, hybrid = report["variants"].values()
        self.assertEqual((ds["successful"], ds["correct_all"], ds["total"], ds["contextual"]), (1, 1, 2, 1))
        self.assertEqual(ds["correct_fields"], dict.fromkeys(BLOCK, 1))
        self.assertEqual(ds["latency_ms"], {"p50": 2100, "p95": 3500, "max": 3500})
        self.assertEqual((hybrid["correct_route"], hybrid["correct_all"]), (2, 1))
        self.assertEqual([row["id"] for row in report["differences"]], ["a", "b"])
        self.assertEqual(report["differences"][0]["actual"], {"deepseek": None, "jev_gpt": BALANCE})
        markdown = render(report)
        self.assertIn("1/1 (100.0%)", markdown)
        self.assertIn("нет результата", markdown)
        self.assertIn("motif / 6 / handoff / close", markdown)

    def test_markdown_exposes_missing_usage_from_cancelled_attempt(self):
        paid = {"provider": "jev", "model": "model", "usage": {"prompt_tokens": 72, "completion_tokens": 3,
                                                               "cost": "0.001"}}
        cancelled = {"provider": "fallback_llm", "model": "backup", "status": "cancelled", "usage": {}}
        rows = [outcome("jev_gpt", "a", BALANCE, 380, [paid, cancelled])]
        report = summarize(rows, REFERENCE, {})
        self.assertEqual(report["variants"]["jev_gpt"]["usage"]["attempts"], 2)
        markdown = render(report)
        self.assertIn("≥ 0.001", markdown)
        self.assertIn("неизвестно", markdown)
        self.assertIn("≥ 72", markdown)
        self.assertIn("↳ fallback_llm", markdown)

    def test_unpaired_or_duplicated_rows_are_rejected(self):
        ds = outcome("deepseek", "a", BALANCE, 900)
        with self.assertRaisesRegex(ValueError, "Наборы ID"):
            summarize([ds, outcome("jev_gpt", "b", BLOCK, 500)], REFERENCE, {})
        with self.assertRaisesRegex(ValueError, "Повтор"):
            summarize([ds, ds], REFERENCE, {})
