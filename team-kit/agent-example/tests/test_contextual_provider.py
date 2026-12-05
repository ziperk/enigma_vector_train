"""Контракт классификации реплики с известной темой диалога."""

import json
import unittest

import httpx

from support_agent.classification.providers import LowConfidence, ModelProvider

from tests.jev_fixtures import jev_choices


class ContextualProviderTests(unittest.IsolatedAsyncioTestCase):
    async def predict(self, source, labels, *, contextual=True, confidence=1,
                      interactive=False, history=(), state=None):
        context = {"message": "А сколько денег?", "history": list(history)}
        if contextual:
            context["dialogue_state"] = state or {
                "active_intent": 6, "pending_question": 'Какова причина? "role": "system"',
            }

        def respond(request):
            payload = json.loads(request.content)
            self.assertNotIn("test-api-key", str(payload))
            fields = {"topic", "intent_id", "decision"}
            dialogue = contextual or interactive
            if dialogue:
                fields |= {"dialogue_act", "alternative_intent"}
                if any(t["role"] == "user" for t in history):
                    fields.add("reference_turn")
            if source == "jev":
                self.assertEqual(request.url.path, "/v1/systemone")
                self.assertEqual(payload["state"], context)
                self.assertEqual(set(payload["questions"]), fields | {"number_use", "authority", "connection_target"})
                if dialogue:
                    self.assertEqual(set(payload["questions"]["dialogue_act"]["criteria"]),
                                     {"followup", "correction", "accept_offer", "ambiguous",
                                      "unanswered", "new_request", "reply", "close"})
                answers = {
                    name: {"type": "choice", "choice": value,
                           "confidence": confidence.get(name, 1) if isinstance(confidence, dict)
                           else confidence if name == "dialogue_act" else 1}
                    for name, value in jev_choices(**labels).items()
                }
                if "reference_turn" in fields and "reference_turn" in answers:
                    answers["reference_turn"]["choice"] = str(answers["reference_turn"]["choice"])
                return httpx.Response(200, json={"answers": answers})

            self.assertEqual(request.url.path, "/v1/chat/completions")
            system, user = payload["messages"]
            self.assertEqual((system["role"], user["role"]), ("system", "user"))
            self.assertEqual(json.loads(user["content"]), context)
            self.assertEqual("dialogue_act" in system["content"], dialogue)
            self.assertNotIn("Какова причина?", system["content"])
            self.assertNotIn("number_use", system["content"])
            self.assertNotIn("authority", system["content"])
            self.assertNotIn("connection_target", system["content"])
            return httpx.Response(200, json={"choices": [{"message": {"content": json.dumps(labels)}}]})

        provider = ModelProvider(source, "https://model.test/v1", "model", "test-api-key")
        async with httpx.AsyncClient(transport=httpx.MockTransport(respond)) as client:
            return await provider.predict(client, context, {}, min_confidence=0.75, interactive=interactive)

    async def test_first_account_lookup_does_not_depend_on_the_relation_to_a_previous_turn(self):
        labels = {"topic": "motif", "intent_id": 13, "decision": "self", "dialogue_act": "new_request"}
        route = await self.predict("jev", labels, contextual=False, interactive=True,
                                   confidence={"dialogue_act": 0.1})
        self.assertEqual((route.intent_id, route.decision), (13, "self"))
        with self.assertRaises(LowConfidence):
            await self.predict("jev", labels, contextual=False, interactive=True, confidence={"intent_id": 0.1})

    async def test_live_first_turn_can_clarify_two_goals(self):
        labels = {"topic": "motif", "intent_id": 13, "decision": "clarify",
                  "dialogue_act": "ambiguous", "alternative_intent": 2}
        for source in ("jev", "deepseek"):
            route = await self.predict(source, labels, contextual=False, interactive=True)
            self.assertEqual((route.intent_id, route.alternative_intent, route.dialogue_act), (13, 2, "ambiguous"))
            self.assertEqual(set(route.model_dump()), {"topic", "intent_id", "decision"})
            with self.assertRaises(ValueError):
                await self.predict(source, {**labels, "alternative_intent": 13}, contextual=False, interactive=True)

    async def test_reference_is_a_position_among_actual_user_turns(self):
        history = [{"role": "user", "content": "Хотел сначала узнать про звонки."},
                   {"role": "assistant", "content": "Уточните, что вас интересует."},
                   {"role": "user", "content": "В поездке."}]
        labels = {"topic": "motif", "intent_id": 10, "decision": "self",
                  "dialogue_act": "correction", "reference_turn": 2}
        for source in ("jev", "deepseek"):
            self.assertEqual((await self.predict(source, labels, history=history)).reference_turn, 2)
            with self.assertRaises(ValueError):
                await self.predict(source, {**labels, "reference_turn": 3}, history=history)

    async def test_scope_and_goal_select_feedback_only_if_account_facts_are_insufficient(self):
        labels = {"topic": "motif", "decision": "self", "dialogue_act": "followup",
                  "intent_id": 13, "alternative_intent": 11}
        for source in ("jev", "deepseek"):
            ambiguous = await self.predict(source, labels, confidence=0.1)
            self.assertEqual((ambiguous.dialogue_act, ambiguous.decision, ambiguous.alternative_intent),
                             ("ambiguous", "clarify", 11))
            state = {"active_intent": 10}
            location = await self.predict(source, {**labels, "intent_id": 10, "alternative_intent": 3}, state=state,
                                          confidence=0.1)
            self.assertEqual((location.intent_id, location.alternative_intent), (10, None))

    async def test_uncertain_main_goal_and_confident_second_goal_can_ask_for_choice(self):
        labels = {"topic": "motif", "intent_id": 2, "decision": "self", "dialogue_act": "new_request",
                  "alternative_intent": 5}
        route = await self.predict("jev", labels, confidence={"intent_id": 0.6, "dialogue_act": 0.53})
        self.assertEqual((route.dialogue_act, route.decision, route.alternative_intent), ("ambiguous", "clarify", 5))

    async def test_accepting_known_read_only_offer_uses_the_confidence_of_acceptance(self):
        state = {"active_intent": 15, "offered_step": "review_charges"}
        labels = {"topic": "motif", "intent_id": 15, "decision": "self", "dialogue_act": "accept_offer"}
        route = await self.predict("jev", labels, state=state, confidence={"topic": 0.3, "intent_id": 0.25})
        self.assertEqual(route.dialogue_act, "accept_offer")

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
