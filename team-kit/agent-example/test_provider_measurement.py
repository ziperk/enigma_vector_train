"""Учёт реальных попыток классификации на имитаторах HTTP-провайдеров."""

import asyncio
import json
import unittest
from dataclasses import replace
from time import monotonic
from unittest.mock import patch

import httpx

from classifier import FlashBudget, ClassificationUnavailable, classify_with_providers, handler_reserve
from support_agent.model_providers import ModelProvider
from test_jev_fixtures import jev_choices


JEV = ModelProvider("jev", "https://jev.test/v1", "jev-latest", "synthetic-key")
GPT = ModelProvider("fallback_llm", "https://gpt.test/v1", "gpt-5.4-mini", "")
DEEPSEEK = ModelProvider("deepseek", "https://ds.test", "deepseek-flash", "")
CONTEXT = {"message": "Что с балансом?", "history": []}
ROUTE = {"topic": "motif", "intent_id": 15, "decision": "self"}


def completion(usage):
    return httpx.Response(200, json={"choices": [{"message": {"content": json.dumps(ROUTE)}}], "usage": usage})


class ProviderMeasurementTests(unittest.IsolatedAsyncioTestCase):
    async def classify(self, respond, primary, fallback=None, *, budget=1):
        self.attempts = []
        transport = httpx.MockTransport(respond)
        async with httpx.AsyncClient(transport=transport) as client:
            return await classify_with_providers(client, CONTEXT, primary, fallback,
                                                 deadline=monotonic() + handler_reserve(primary, fallback) + budget,
                                                 attempts=self.attempts)

    def test_flash_deadline_does_not_restart_for_generation(self):
        budget = FlashBudget()
        with patch("classifier.monotonic", return_value=10):
            self.assertEqual(budget.deadline(20), 14)
        with patch("classifier.monotonic", return_value=13):
            self.assertEqual(budget.deadline(20), 14)
            self.assertEqual(FlashBudget().deadline(15), 15)

    async def test_jev_first_then_flash_after_two_seconds(self):
        for slow in (False, True):
            calls = {}

            async def respond(request):
                calls[request.url.host] = monotonic()
                if request.url.host == "ds.test":
                    return completion({})
                if slow:
                    await asyncio.sleep(10)
                answers = {k: {"type": "choice", "choice": v, "confidence": 0.99}
                           for k, v in jev_choices("motif", 15, "self").items()}
                return httpx.Response(200, json={"answers": answers})

            route = await self.classify(respond, JEV, DEEPSEEK, budget=3)
            self.assertEqual(route.model_dump(), ROUTE)
            if slow:
                delay = calls["ds.test"] - calls["jev.test"]
                self.assertAlmostEqual(delay, 2, delta=0.15)
            else:
                self.assertNotIn("ds.test", calls)

    async def test_deepseek_accounts_for_retried_call_and_cache_hit(self):
        calls = 0

        def respond(request):
            nonlocal calls
            calls += 1
            body = json.loads(request.content)
            self.assertEqual(body["thinking"], {"type": "disabled"})
            self.assertEqual(request.url.path, "/chat/completions")
            if calls == 1:
                return httpx.Response(503, json={"usage": {"cost": 0.001}})
            return completion({"prompt_tokens": 15, "completion_tokens": 7, "prompt_cache_hit_tokens": 3,
                               "cost": 0.01, "currency": "CNY"})

        with patch("classifier.CHAT_RETRY_DELAY", 0):
            route = await self.classify(respond, DEEPSEEK)
        self.assertEqual(route.model_dump(), ROUTE)
        self.assertEqual([(a["provider"], a["attempt"], a["status"], a["winner"]) for a in self.attempts],
                         [("deepseek", 1, "provider_error", False), ("deepseek", 2, "ok", True)])
        self.assertEqual(self.attempts[0]["usage"], {"cost": 0.001})
        self.assertEqual(self.attempts[0]["http_status"], 503)
        self.assertEqual(self.attempts[1]["usage"], {"prompt_tokens": 15, "completion_tokens": 7, "cached_tokens": 3})

    async def test_deepseek_low_effort_enables_thinking(self):
        def respond(request):
            body = json.loads(request.content)
            self.assertEqual(body["thinking"], {"type": "enabled"})
            self.assertEqual(body["reasoning_effort"], "low")
            return completion({})

        route = await self.classify(respond, replace(DEEPSEEK, reasoning_effort="low"))
        self.assertEqual(route.model_dump(), ROUTE)

    async def test_low_confidence_jev_is_still_counted_when_gpt_wins(self):
        def respond(request):
            if request.url.host == "jev.test":
                answers = {k: {"type": "choice", "choice": v, "confidence": 0.2}
                           for k, v in jev_choices("motif", 15, "self").items()}
                return httpx.Response(200, json={"answers": answers, "usage": {"input_tokens": 98, "output_tokens": 3}})
            self.assertNotIn("thinking", json.loads(request.content))
            return completion({"prompt_tokens": 122, "completion_tokens": 14, "cost": 0,
                               "prompt_tokens_details": {"cached_tokens": 60}})

        with patch("classifier._min_confidence", return_value=0.75):
            await self.classify(respond, JEV, GPT)
        self.assertEqual([a["status"] for a in self.attempts], ["low_confidence", "ok"])
        self.assertEqual(self.attempts[0]["usage"], {"prompt_tokens": 98, "completion_tokens": 3})
        self.assertEqual(self.attempts[1]["usage"]["cached_tokens"], 60)
        self.assertEqual(self.attempts[1]["usage"]["cost"], 0)
        self.assertEqual([a["provider"] for a in self.attempts if a["winner"]], ["fallback_llm"])
        self.assertNotIn("synthetic-key", json.dumps(self.attempts))

    async def test_cancelled_and_timed_out_calls_have_unknown_usage(self):
        async def stalled_jev(request):
            if request.url.host == "jev.test":
                await asyncio.sleep(10)
            return completion({})

        with patch("classifier.FALLBACK_DELAY", 0.01):
            await self.classify(stalled_jev, JEV, GPT)
        self.assertCountEqual([(a["provider"], a["status"], a["winner"]) for a in self.attempts],
                              [("jev", "cancelled", False), ("fallback_llm", "ok", True)])
        with self.assertRaises(ClassificationUnavailable):
            await self.classify(stalled_jev, JEV, budget=0.02)
        self.assertEqual(len(self.attempts), 1)
        self.assertEqual((self.attempts[0]["status"], self.attempts[0]["usage"]), ("timeout", {}))

    async def test_invalid_result_keeps_reported_usage(self):
        def respond(request):
            return httpx.Response(200, json={"choices": [], "usage": {"completion_tokens": 7}})

        with self.assertRaises(ClassificationUnavailable):
            await self.classify(respond, DEEPSEEK)
        self.assertEqual(self.attempts[0]["status"], "invalid_response")
        self.assertEqual(self.attempts[0]["usage"], {"completion_tokens": 7})
        self.assertFalse(self.attempts[0]["winner"])
