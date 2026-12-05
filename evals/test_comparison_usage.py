import json
import unittest
from datetime import datetime
from decimal import Decimal
from pathlib import Path
from tempfile import TemporaryDirectory
from types import SimpleNamespace

from evals.comparison_usage import attempt_cost, load_prices, official_prices, summarize_usage


def provider(source, model, host):
    return SimpleNamespace(source=source, model=model, base_url="https://" + host + "/v1")


JEV = provider("jev", "jev-latest", "api.typesafe.ai")
GPT = provider("fallback_llm", "gpt-5.4-mini", "api.openai.com")
DEEPSEEK = provider("deepseek", "deepseek-flash", "api.deepseek.com")


def attempt(model, usage, status="ok", at="2026-12-05T02:00:00+00:00"):
    return {"provider": model.source, "model": model.model, "status": status, "usage": usage,
            "started_at": datetime.fromisoformat(at).timestamp()}


class ComparisonUsageTests(unittest.TestCase):
    def setUp(self):
        self.prices = official_prices([JEV, GPT, DEEPSEEK])

    def test_partial_accounting_counts_losers_retries_and_cancellations(self):
        rows = [attempt(JEV, {"prompt_tokens": 2000, "completion_tokens": 1}, "low_confidence"),
                attempt(GPT, {}, "cancelled"),
                attempt(GPT, {"cost": 0.00007}, "invalid_response"),
                attempt(GPT, {"prompt_tokens": 200, "cached_tokens": 50, "completion_tokens": 3})]
        totals = summarize_usage(rows, self.prices)
        self.assertEqual(totals["attempts"], 4)
        self.assertFalse(totals["cost_complete"])
        self.assertEqual(totals["unknown_cost_attempts"], 1)
        self.assertFalse(totals["tokens_complete"])
        self.assertEqual(totals["known_prompt_tokens"], 2200)
        self.assertEqual(totals["known_completion_tokens"], 4)
        self.assertEqual(totals["known_cached_tokens"], 50)
        self.assertEqual(Decimal(totals["known_usd"]), Decimal("0.00028375"))
        self.assertEqual(Decimal(totals["billed_usd_known"]), Decimal("0.00007"))
        self.assertEqual(Decimal(totals["estimated_usd_known"]), Decimal("0.00021375"))
        self.assertTrue(totals["per_provider"]["jev"]["cost_complete"])
        self.assertTrue(totals["per_provider"]["jev"]["tokens_complete"])

    def test_cost_can_be_known_with_partial_usage_and_zero_price(self):
        self.assertEqual(attempt_cost(attempt(JEV, {"prompt_tokens": 1000}), self.prices),
                         (Decimal("0.000042"), "estimated"))
        self.assertEqual(attempt_cost(attempt(GPT, {"cost": 0}), {}), (Decimal(0), "reported"))
        for usage in ({}, {"prompt_tokens": 20, "completion_tokens": 2},
                      {"prompt_tokens": 20, "completion_tokens": 2, "cached_tokens": 21}):
            self.assertEqual(attempt_cost(attempt(GPT, usage), self.prices), (None, "unknown"))

    def test_dynamic_peak_uses_each_attempt_time(self):
        usage = {"prompt_tokens": 6000, "cached_tokens": 2000, "completion_tokens": 400}
        for at, expected in [("2026-12-07T01:00:00+00:00", "0.001692"),
                             ("2026-12-07T04:00:00+00:00", "0.000846"),
                             ("2026-12-05T02:00:00+00:00", "0.000846"),
                             ("2027-02-08T02:00:00+00:00", "0.000846")]:
            with self.subTest(at=at):
                self.assertEqual(attempt_cost(attempt(DEEPSEEK, usage, at=at), self.prices),
                                 (Decimal(expected), "estimated"))

    def test_unknown_gateway_needs_its_own_pricing(self):
        gateway = provider("fallback_llm", "gpt-5.4-mini", "private.test")
        self.assertEqual(official_prices([gateway]), {})
        with TemporaryDirectory() as tmp:
            path = Path(tmp) / "prices.json"
            rates = {"input_per_million_usd": 1, "cached_input_per_million_usd": 1, "output_per_million_usd": 2}
            path.write_text(json.dumps({gateway.source: {gateway.model: rates}}))
            self.assertEqual(attempt_cost(attempt(gateway, {"prompt_tokens": 23, "completion_tokens": 2}),
                                          load_prices(path)), (Decimal("0.000027"), "estimated"))
            rates["output_per_million_usd"] = -1
            path.write_text(json.dumps({gateway.source: {gateway.model: rates}}))
            with self.assertRaises(ValueError):
                load_prices(path)
