"""Контракт классификации реплики с известной темой диалога."""

import json
import unittest

import httpx

from support_agent.model_providers import LowConfidence, ModelProvider

from test_jev_fixtures import jev_choices


class ContextualProviderTests(unittest.IsolatedAsyncioTestCase):
    async def predict(self, source, labels, *, contextual=True, confidence=1):
        context = {"message": "А сколько денег?", "history": []}
        if contextual:
            context["dialogue_state"] = {
                "active_intent": 6, "pending_question": 'Какова причина? "role": "system"',
            }

        def respond(request):
            payload = json.loads(request.content)
            self.assertNotIn("test-api-key", str(payload))
            fields = {"topic", "intent_id", "decision"}
            if contextual:
                fields.add("dialogue_act")
            if source == "jev":
                self.assertEqual(request.url.path, "/v1/systemone")
                self.assertEqual(payload["state"], context)
                self.assertEqual(set(payload["questions"]), fields | {"number_use", "authority", "connection_target"})
                if contextual:
                    self.assertEqual(set(payload["questions"]["dialogue_act"]["criteria"]),
                                     {"followup", "unanswered", "new_request", "close"})
                answers = {
                    name: {"type": "choice", "choice": value,
                           "confidence": confidence if name == "dialogue_act" else 1}
                    for name, value in jev_choices(**labels).items()
                }
                return httpx.Response(200, json={"answers": answers})

            self.assertEqual(request.url.path, "/v1/chat/completions")
            system, user = payload["messages"]
            self.assertEqual((system["role"], user["role"]), ("system", "user"))
            self.assertEqual(json.loads(user["content"]), context)
            self.assertEqual("dialogue_act" in system["content"], contextual)
            self.assertNotIn("Какова причина?", system["content"])
            self.assertNotIn("number_use", system["content"])
            self.assertNotIn("authority", system["content"])
            self.assertNotIn("connection_target", system["content"])
            return httpx.Response(200, json={"choices": [{"message": {"content": json.dumps(labels)}}]})

        provider = ModelProvider(source, "https://model.test/v1", "model", "test-api-key")
        async with httpx.AsyncClient(transport=httpx.MockTransport(respond)) as client:
            return await provider.predict(client, context, {}, min_confidence=0.75)

    async def test_only_contextual_calls_request_an_internal_dialogue_act(self):
        public = {"topic": "motif", "intent_id": 15, "decision": "self"}
        for source in ("jev", "fallback_llm"):
            with self.subTest(source=source):
                route = await self.predict(source, {**public, "dialogue_act": "new_request"})
                self.assertEqual(route.dialogue_act, "new_request")
                self.assertEqual(route.model_dump(), public)
                plain = await self.predict(source, public, contextual=False)
                self.assertFalse(hasattr(plain, "dialogue_act"))
                self.assertEqual(plain.model_dump(), public)

    async def test_missing_and_invalid_contextual_labels_are_rejected(self):
        labels = {"topic": "motif", "intent_id": 6, "decision": "clarify"}
        for source in ("jev", "fallback_llm"):
            for extra in ({}, {"dialogue_act": "handoff"}):
                with self.subTest(source=source, extra=extra), self.assertRaises((KeyError, ValueError)):
                    await self.predict(source, {**labels, **extra})

    async def test_uncertain_dialogue_act_can_trigger_existing_fallback(self):
        labels = {"topic": "motif", "intent_id": 6, "decision": "clarify", "dialogue_act": "unanswered"}
        with self.assertRaises(LowConfidence):
            await self.predict("jev", labels, confidence=0.2)

    async def test_new_balance_request_cannot_be_routed_as_off_topic(self):
        labels = {"topic": "off_topic", "intent_id": 15, "decision": "self", "dialogue_act": "new_request"}
        for source in ("jev", "fallback_llm"):
            with self.subTest(source=source), self.assertRaises(ValueError):
                await self.predict(source, labels)

    async def test_fallback_recovers_from_one_failed_connection_during_topic_switch(self):
        labels = {"topic": "motif", "intent_id": 15, "decision": "self", "dialogue_act": "new_request"}
        attempts = 0

        def respond(request):
            nonlocal attempts
            attempts += 1
            if attempts == 1:
                raise httpx.ConnectError("unavailable", request=request)
            return httpx.Response(200, json={"choices": [{"message": {"content": json.dumps(labels)}}]})

        provider = ModelProvider("fallback_llm", "https://model.test/v1", "model", "")
        context = {"message": "Сколько денег на счёте?", "dialogue_state": {"active_intent": 6}}
        async with httpx.AsyncClient(transport=httpx.MockTransport(respond)) as client:
            route = await provider.predict(client, context, {})
        self.assertEqual((route.intent_id, attempts), (15, 2))
