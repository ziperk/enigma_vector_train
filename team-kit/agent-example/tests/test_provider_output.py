"""Принимаем только однозначную завершённую разметку от провайдера."""

import json
import unittest

import httpx

from support_agent.classification.providers import LowConfidence, ModelProvider


def jev_answers(goal, decision, *, purpose="undisclosed", authority="ordinary", target="other"):
    choices = {"topic": "motif", "intent_id": goal, "decision": decision,
               "number_use": purpose, "authority": authority, "connection_target": target}
    return {name: {"type": "choice", "choice": value} for name, value in choices.items()}


class ProviderOutputTests(unittest.IsolatedAsyncioTestCase):
    async def test_deepseek_json_mode_on_independent_and_contextual_turns(self):
        labels = {"topic": "motif", "intent_id": 15, "decision": "self"}
        cases = [
            ({"message": "Сколько денег на счёте?", "history": []}, labels),
            ({"message": "А сколько осталось?", "history": [], "dialogue_state": {"active_intent": 15}},
             {**labels, "dialogue_act": "followup"}),
        ]
        model = ModelProvider("deepseek", "https://gateway.test/v1", "deepseek-flash", "")
        for context, expected in cases:
            def reply(request):
                payload = json.loads(request.content)
                self.assertEqual(payload["thinking"], {"type": "disabled"})
                self.assertEqual(payload["response_format"], {"type": "json_object"})
                return httpx.Response(200, json={"choices": [{"message": {"content": json.dumps(expected)}}]})

            with self.subTest(context=context):
                async with httpx.AsyncClient(transport=httpx.MockTransport(reply)) as client:
                    result = await model.predict(client, context, {})
                self.assertEqual(result.model_dump(), labels)
                self.assertEqual(getattr(result, "dialogue_act", None), expected.get("dialogue_act"))

    async def predict(self, source, body, *, min_confidence=None):
        content = body if isinstance(body, str) else json.dumps(body)
        transport = httpx.MockTransport(lambda request: httpx.Response(200, content=content))
        provider = ModelProvider(source, "https://model.test/v1", "model", "")
        async with httpx.AsyncClient(transport=transport) as client:
            return await provider.predict(client, {"message": "Мой тариф?", "history": []}, {}, min_confidence=min_confidence)

    async def test_completion_must_be_one_finished_assistant_text(self):
        labels = '{"topic":"motif","intent_id":2,"decision":"self"}'
        reply = {"role": "assistant", "content": labels}
        choice = {"message": reply, "finish_reason": "stop"}
        valid = {"choices": [choice], "usage": {"completion_tokens": 15}}
        self.assertEqual((await self.predict("llm", valid)).intent_id, 2)

        for choices in (
            [choice, choice],
            [{**choice, "finish_reason": "length"}],
            [{"message": {**reply, "role": "user"}}],
            [{"message": {**reply, "refusal": "unavailable"}}],
            [{"message": {**reply, "tool_calls": [{}]}}],
            [{"message": {**reply, "function_call": {}}}],
            [{"message": {**reply, "content": labels.replace('"intent_id":2', '"intent_id":1,"intent_id":2')}}],
        ):
            with self.subTest(choices=choices), self.assertRaises(ValueError):
                await self.predict("llm", {"choices": choices})

    async def test_jev_requires_exact_questions_and_valid_optional_confidence(self):
        answers = jev_answers("current_plan", "self")
        response = {"answers": answers, "model": "jev"}
        self.assertEqual((await self.predict("jev", response)).intent_id, 2)
        for body in (
            {"answers": {**answers, "other": answers["topic"]}},
            {"answers": {**answers, "topic": {**answers["topic"], "confidence": "1"}}},
            {"answers": {**answers, "decision": {**answers["decision"], "type": "text"}}},
            {"answers": {name: value for name, value in answers.items() if name != "authority"}},
            {"answers": {**answers, "number_use": {"type": "choice", "choice": "other"}}},
            json.dumps(response).replace('"choice": "current_plan"', '"choice": "mobile_data_outage", "choice": "current_plan"'),
        ):
            with self.subTest(body=body), self.assertRaises(ValueError):
                await self.predict("jev", body)

    async def test_jev_decodes_capability_from_specific_goal(self):
        for goal, general, intent, expected in (
            ("unclear_goal", "self", 0, "clarify"),
            ("unsupported_goal", "clarify", 0, "handoff"),
            ("standard_number_help", "handoff", 6, "self"),
            ("need_block_reason", "self", 6, "clarify"),
            ("number_manual_review", "self", 6, "handoff"),
            ("billed_charge", "self", 4, "self"),
            ("billed_charge", "handoff", 4, "handoff"),
        ):
            with self.subTest(goal=goal, general=general):
                answers = jev_answers(goal, general)
                route = await self.predict("jev", {"answers": answers})
                self.assertEqual((route.intent_id, route.decision), (intent, expected))

    async def test_additional_findings_can_escalate_a_goal(self):
        for goal, intent, purpose, authority in (
            ("need_block_reason", 6, "retire", "ordinary"),
            ("standard_number_help", 6, "preserve", "manual"),
            ("payment_missing", 5, "undisclosed", "manual"),
        ):
            with self.subTest(goal=goal, purpose=purpose, authority=authority):
                answers = jev_answers(goal, "self", purpose=purpose, authority=authority)
                route = await self.predict("jev", {"answers": answers})
                self.assertEqual((route.intent_id, route.decision), (intent, "handoff"))

    async def test_confidence_follows_finding_that_decides_route(self):
        for goal, deciding_field, choice in (
            ("need_block_reason", "number_use", "retire"), ("payment_missing", "authority", "manual"),
        ):
            with self.subTest(goal=goal, field=deciding_field):
                answers = jev_answers(goal, "self")
                answers[deciding_field].update(choice=choice, confidence=0.9)
                answers["decision"]["confidence"] = 0.1
                route = await self.predict("jev", {"answers": answers}, min_confidence=0.75)
                self.assertEqual(route.decision, "handoff")
                answers[deciding_field]["confidence"] = 0.1
                with self.assertRaises(LowConfidence):
                    await self.predict("jev", {"answers": answers}, min_confidence=0.75)

    async def test_device_and_account_target_resolve_conflicting_goals(self):
        for goal, target, expected in (
            ("network_setup_tethering", "account_option", 14),
            ("activate_service_or_pack", "device_function", 11),
        ):
            with self.subTest(goal=goal):
                answers = jev_answers(goal, "clarify", target=target)
                route = await self.predict("jev", {"answers": answers}, min_confidence=0.75)
                self.assertEqual((route.intent_id, route.decision), (expected, "clarify"))
                answers["connection_target"]["confidence"] = 0.1
                with self.assertRaises(LowConfidence):
                    await self.predict("jev", {"answers": answers}, min_confidence=0.75)

    async def test_irrelevant_findings_leave_goal_and_decision_intact(self):
        for goal, target, intent in (
            ("mobile_data_outage", "device_function", 1),
            ("activate_service_or_pack", "other", 14),
            ("network_setup_tethering", "other", 11),
        ):
            with self.subTest(goal=goal):
                answers = jev_answers(goal, "self", authority="manual", target=target)
                route = await self.predict("jev", {"answers": answers})
                self.assertEqual((route.intent_id, route.decision), (intent, "self"))
