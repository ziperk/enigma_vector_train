"""Учёт реальных попыток классификации на имитаторах HTTP-провайдеров."""

import asyncio
import json
import unittest
from dataclasses import replace
from time import monotonic
from unittest.mock import patch

import httpx

from support_agent.classification.classifier import ClassificationUnavailable, classify_with_providers
from support_agent.classification.prompts import model_context
from support_agent.dialogue.state import choice_question
from support_agent.classification.providers import ModelProvider
from tests.jev_fixtures import jev_choices


JEV = ModelProvider("jev", "https://jev.test/v1", "jev-latest", "synthetic-key")
GPT = ModelProvider("fallback_llm", "https://gpt.test/v1", "gpt-5.4-mini", "")
DEEPSEEK = ModelProvider("deepseek", "https://ds.test", "deepseek-flash", "")
CONTEXT = {"message": "Что с балансом?", "history": []}
ROUTE = {"topic": "motif", "intent_id": 15, "decision": "self"}


def completion(usage):
    return httpx.Response(200, json={"choices": [{"message": {"content": json.dumps(ROUTE)}}], "usage": usage})


class ProviderMeasurementTests(unittest.IsolatedAsyncioTestCase):
    async def test_old_profile_goal_after_an_article_is_resolved_using_only_the_latest_message(self):
        examples = (
            (10, 15, "Уточняю условия поездки в Польшу.", "10", 10),
            (11, 13, "Меня интересуют только настройки на планшете.", "11", 11),
            (8, 2, "Хочу именно сравнить возможные тарифы.", "8", 8),
            (11, 13, "С настройкой разобрался, сколько осталось трафика?", "0", 13),
            (10, 15, "А сколько у меня денег и сколько стоят звонки в Испании?", "none", None),
        )
        for article, account, text, focus, selected in examples:
            history = [{"role": "user", "content": "Проверьте мой счёт и условия для связи."},
                       {"role": "assistant", "content": "Вот сведения из справки.",
                        "dialogue_state": {"active_intent": article}}]
            context = model_context(text, history)

            async def respond(request):
                payload = json.loads(request.content)
                questions = payload["questions"]
                if "focus" in questions:
                    self.assertEqual(payload["state"], {"message": text})
                    self.assertEqual(set(questions["focus"]["criteria"]), {str(article), "0", "none"})
                    # Отдельная оценка может закончиться немного позже основной.
                    await asyncio.sleep(0.01)
                    choices = {"focus": focus}
                else:
                    choices = jev_choices("motif", account, "clarify", questions=questions,
                                          dialogue_act="ambiguous", alternative_intent=article)
                return httpx.Response(200, json={"answers": {
                    key: {"type": "choice", "choice": value, "confidence": 0.9} for key, value in choices.items()
                }})

            async with httpx.AsyncClient(transport=httpx.MockTransport(respond)) as client:
                route = await classify_with_providers(client, context, JEV, None, attempts=[], interactive=True)
            with self.subTest(article=article, focus=focus):
                if selected is None:
                    self.assertEqual((route.dialogue_act, route.intent_id, route.alternative_intent),
                                     ("ambiguous", account, article))
                else:
                    self.assertEqual((route.decision, route.intent_id, route.alternative_intent), ("self", selected, None))
                    self.assertEqual(route.reference_turn, 1 if selected == article else 0)

    async def test_only_confirmed_read_choices_can_replace_two_failed_classifiers(self):
        async def route_with_choice(first, second, focus):
            question = choice_question(first, second)
            menu = {"role": "assistant", "content": question,
                    "dialogue_state": {"active_intent": first, "alternative_intent": second, "pending_question": question}}
            history = [{"role": "user", "content": "Расскажите о связи в Армении и проверьте остаток минут."}, menu,
                       {"role": "user", "content": "Ещё раз покажите варианты."}, menu]
            context = model_context("Интересует именно этот вариант", history)
            attempts = []

            def respond(request):
                if "focus" in json.loads(request.content).get("questions", {}):
                    return httpx.Response(200, json={"answers": {"focus": {
                        "type": "choice", "choice": focus, "confidence": 0.94,
                    }}})
                return httpx.Response(400, json={"error": {"code": "model_not_found"}})

            async with httpx.AsyncClient(transport=httpx.MockTransport(respond)) as client:
                try:
                    return await classify_with_providers(client, context, JEV, DEEPSEEK, attempts=attempts,
                                                         interactive=True)
                finally:
                    failed = {a["provider"] for a in attempts if a["status"] == "provider_error"}
                    self.assertEqual(failed, {"jev", "deepseek"})

        for selected in (10, 13):
            route = await route_with_choice(13, 10, str(selected))
            self.assertEqual((route.intent_id, route.decision, route.dialogue_act), (selected, "self", "followup"))
            if selected == 10:
                self.assertEqual(route.reference_turn, 2)

        for selected in (6, 9, 14):
            with self.subTest(selected=selected), self.assertRaises(ClassificationUnavailable):
                await route_with_choice(13, selected, str(selected))
        for invalid in ("none", "2"):
            with self.subTest(focus=invalid), self.assertRaises(ClassificationUnavailable):
                await route_with_choice(13, 10, invalid)

    async def test_focus_check_can_clarify_a_profile_response_and_records_its_own_usage(self):
        context = {"message": "А для другого устройства?", "history": [{"role": "user", "content": "Мой тариф?"}],
                   "dialogue_state": {"active_intent": 2}}
        attempts = []

        def respond(request):
            payload = json.loads(request.content)
            questions = payload["questions"]
            if "focus" in questions:
                self.assertEqual(payload["state"], {"message": context["message"]})
                self.assertEqual(set(questions["focus"]["criteria"]), {"8", "10", "11", "none"})
                choices = {"focus": "11", "discarded": "no"}
            else:
                choices = jev_choices("motif", 2, "self", questions=questions, dialogue_act="followup")
            return httpx.Response(200, json={
                "answers": {key: {"type": "choice", "choice": value, "confidence": 1.0} for key, value in choices.items()},
                "usage": {"input_tokens": 23, "output_tokens": 1},
            })

        async with httpx.AsyncClient(transport=httpx.MockTransport(respond)) as client:
            route = await classify_with_providers(client, context, JEV, None, attempts=attempts, interactive=True)
        self.assertEqual((route.dialogue_act, route.intent_id, route.alternative_intent), ("ambiguous", 2, 11))
        self.assertEqual(sum(a["usage"]["prompt_tokens"] for a in attempts), 46)
        self.assertEqual(sum(a.get("purpose") == "context_focus" for a in attempts), 1)

    async def test_unavailable_focus_does_not_hold_a_completed_classification(self):
        context = {"message": "Повторите информацию о тарифе.", "history": [{"role": "user", "content": "Мой тариф?"}],
                   "dialogue_state": {"active_intent": 2}}
        cancelled = asyncio.Event()
        attempts = []

        async def respond(request):
            questions = json.loads(request.content)["questions"]
            if "focus" in questions:
                try:
                    await asyncio.Event().wait()
                finally:
                    cancelled.set()
            choices = jev_choices("motif", 2, "self", questions=questions, dialogue_act="followup")
            return httpx.Response(200, json={"answers": {
                key: {"type": "choice", "choice": value, "confidence": 1.0} for key, value in choices.items()
            }})

        async with httpx.AsyncClient(transport=httpx.MockTransport(respond)) as client:
            async with asyncio.timeout(1):
                route = await classify_with_providers(client, context, JEV, None, attempts=attempts, interactive=True)
        self.assertEqual((route.dialogue_act, route.intent_id), ("followup", 2))
        self.assertTrue(cancelled.is_set())
        focus = next(a for a in attempts if a.get("purpose") == "context_focus")
        self.assertEqual((focus["status"], focus["usage"]), ("cancelled", {}))

    async def test_explicit_choice_of_profile_goal_overrides_a_conflicting_old_interpretation(self):
        context = {"message": "Нужна только сумма на моём счёте, тип устройства мне безразличен.",
                   "history": [{"role": "user", "content": "Есть ли деньги для связи с планшета?"}],
                   "dialogue_state": {"active_intent": 15, "alternative_intent": 11}}

        def respond(request):
            questions = json.loads(request.content)["questions"]
            if set(questions) == {"focus"}:
                self.assertEqual(set(questions["focus"]["criteria"]), {"none", "15", "11"})
                choices = {"focus": "15"}
            else:
                choices = jev_choices("motif", 11, "self", questions=questions, dialogue_act="correction")
            return httpx.Response(200, json={"answers": {
                key: {"type": "choice", "choice": value, "confidence": 1.0} for key, value in choices.items()
            }})

        async with httpx.AsyncClient(transport=httpx.MockTransport(respond)) as client:
            route = await classify_with_providers(client, context, JEV, None, attempts=[], interactive=True)
        self.assertEqual((route.intent_id, route.decision, route.alternative_intent), (15, "self", None))

    async def test_declined_scope_resolves_a_pair_only_with_a_confident_exclusion(self):
        context = {"message": "Важно только сколько денег на моём счёте, тип устройства значения не имеет.",
                   "history": [{"role": "user", "content": "Какие у меня остатки пакетов?"}],
                   "dialogue_state": {"active_intent": 13}}
        for exclusion_confidence in (0.9, 0.1, None):
            def respond(request):
                questions = json.loads(request.content)["questions"]
                if "focus" in questions:
                    choices = {"focus": "11", "discarded": "yes"}
                else:
                    choices = jev_choices("motif", 15, "clarify", questions=questions,
                                          dialogue_act="ambiguous", alternative_intent=11)
                return httpx.Response(200, json={"answers": {
                    key: {"type": "choice", "choice": value,
                          "confidence": exclusion_confidence if key == "discarded" else 1}
                    for key, value in choices.items()
                }})

            async with httpx.AsyncClient(transport=httpx.MockTransport(respond)) as client:
                route = await classify_with_providers(client, context, JEV, None, attempts=[], interactive=True)
            self.assertEqual(route.intent_id, 15)
            self.assertEqual(route.decision, "self" if exclusion_confidence == 0.9 else "clarify")

    async def classify(self, respond, primary, fallback=None, *, timeout=1):
        self.attempts = []
        transport = httpx.MockTransport(respond)
        with patch("support_agent.classification.classifier.MODEL_REQUEST_TIMEOUT", timeout):
            async with httpx.AsyncClient(transport=transport) as client:
                return await classify_with_providers(client, CONTEXT, primary, fallback, attempts=self.attempts)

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

            route = await self.classify(respond, JEV, DEEPSEEK, timeout=3)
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

        with patch("support_agent.classification.classifier.CHAT_RETRY_DELAY", 0):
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

        with patch("support_agent.classification.classifier._min_confidence", return_value=0.75):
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

        with patch("support_agent.classification.classifier.FALLBACK_DELAY", 0.01):
            await self.classify(stalled_jev, JEV, GPT)
        self.assertCountEqual([(a["provider"], a["status"], a["winner"]) for a in self.attempts],
                              [("jev", "cancelled", False), ("fallback_llm", "ok", True)])
        with self.assertRaises(ClassificationUnavailable):
            await self.classify(stalled_jev, JEV, timeout=0.02)
        self.assertEqual(len(self.attempts), 1)
        self.assertEqual((self.attempts[0]["status"], self.attempts[0]["usage"]), ("timeout", {}))

    async def test_delayed_backup_gets_its_own_request_timeout(self):
        primary_finished = asyncio.Event()

        async def respond(request):
            if request.url.host == "jev.test":
                try:
                    await asyncio.Event().wait()
                finally:
                    primary_finished.set()
            await primary_finished.wait()
            return completion({})

        with patch("support_agent.classification.classifier.FALLBACK_DELAY", 0.05):
            route = await self.classify(respond, JEV, GPT, timeout=0.15)
        self.assertEqual(route.model_dump(), ROUTE)
        self.assertEqual([(a["provider"], a["status"]) for a in self.attempts],
                         [("jev", "timeout"), ("fallback_llm", "ok")])

    async def test_invalid_result_keeps_reported_usage(self):
        def respond(request):
            return httpx.Response(200, json={"choices": [], "usage": {"completion_tokens": 7}})

        with self.assertRaises(ClassificationUnavailable):
            await self.classify(respond, DEEPSEEK)
        self.assertEqual(self.attempts[0]["status"], "invalid_response")
        self.assertEqual(self.attempts[0]["usage"], {"completion_tokens": 7})
        self.assertFalse(self.attempts[0]["winner"])
