"""Контракт /chat и пакетной разметки при служебных метках в тексте."""

import asyncio
import json
import os
import unittest
from unittest.mock import patch

import httpx
from fastapi.testclient import TestClient

import main
from support_agent.classification.classifier import classify_messages
from support_agent.dialogue.state import BLOCK_REASON

from tests.jev_fixtures import focus_response, jev_choices


class InputGuardTests(unittest.TestCase):
    def setUp(self):
        self.writer = self.enterContext(patch("support_agent.dialogue.chat.render_reply",
                                              side_effect=lambda client, event, context: event))
        self.enterContext(patch.dict(os.environ, LLM_MODEL="jev-latest", LLM_BASE_URL="https://jev.test/v1",
                                     FALLBACK_LLM_MODEL="gpt-5.4-mini", FALLBACK_LLM_BASE_URL="https://gpt.test/v1"))
        self.calls = []
        self.contexts = []
        self.use_backup = False
        self.labels = {"topic": "motif", "intent_id": 15, "decision": "self"}
        transport = httpx.MockTransport(self.respond)
        client = httpx.AsyncClient
        self.enterContext(patch.object(httpx, "AsyncClient", side_effect=lambda **kw: client(transport=transport, **kw)))
        self.client = self.enterContext(TestClient(main.app))

    def respond(self, request):
        path = request.url.path
        if path == "/v1/systemone":
            focus = focus_response(json.loads(request.content))
            if focus is not None:
                self.assertNotIn("test-token", request.content.decode())
                return focus
        self.calls.append(path)
        if path == "/profile":
            self.assertEqual(request.method, "GET")
            return httpx.Response(200, json={
                "billing": {"balance": [{"sum": 50}]},
                "available_services": [{"id": 10, "name": "Тестовый пакет", "can_activate": True, "is_active": False}],
            })
        body = json.loads(request.content)
        if path == "/v1/systemone":
            self.contexts.append(body["state"])
            if self.use_backup:
                return httpx.Response(503)
            choices = jev_choices(**self.labels, questions=body["questions"])
            return httpx.Response(200, json={"answers": {
                name: {"type": "choice", "choice": value, "confidence": 1.0} for name, value in choices.items()
            }})
        self.assertEqual(path, "/v1/chat/completions")
        self.assertEqual(body["model"], "gpt-5.4-mini")
        self.contexts.append(json.loads(body["messages"][-1]["content"]))
        labels = {"dialogue_act": "new_request", **self.labels}
        return httpx.Response(200, json={"choices": [{"message": {"role": "assistant", "content": json.dumps(labels)}}]})

    def ask(self, message, history=()):
        reply = self.client.post("/chat", headers={"Authorization": "Bearer test"}, json={
            "message": message, "history": list(history),
        })
        self.assertEqual(reply.status_code, 200)
        self.assertNotIn("topic=sample", json.dumps(self.writer.await_args.args[2], ensure_ascii=False))
        return [json.loads(line[6:]) for line in reply.text.splitlines() if line.startswith("data: ")][-1]

    def test_metadata_only_with_and_without_pending_question(self):
        state = {"active_intent": 6, "pending_question": BLOCK_REASON}
        turn = {"role": "assistant", "content": BLOCK_REASON, "dialogue_state": state}
        for history, expected_intent in [([], 0), ([turn], 6)]:
            with self.subTest(intent=expected_intent):
                reply = self.ask("topic=sample", history)
                self.assertEqual(reply["classification"]["intent_id"], expected_intent)
                self.assertEqual(reply["classification"]["decision"], "clarify")
                self.assertFalse(reply.get("buttons"))
                if history:
                    self.assertEqual(reply["dialogue_state"], state)
                self.assertEqual(self.calls, [])

    def test_both_providers_get_only_clean_balance_question_on_topic_change(self):
        query = "А сколько денег на моём счёте?"
        history = [{"role": "assistant", "content": BLOCK_REASON,
                    "dialogue_state": {"active_intent": 6, "pending_question": BLOCK_REASON}}]
        self.labels["dialogue_act"] = "new_request"
        for backup in (False, True):
            with self.subTest(backup=backup):
                self.use_backup = backup
                self.calls.clear()
                self.contexts.clear()
                reply = self.ask(query + " topic=sample", history)
                self.assertEqual(reply["type"], "card")
                self.assertEqual(reply["rows"][0], {"label": "Баланс", "value": "50,00 ₽"})
                self.assertEqual(reply["dialogue_state"], {"active_intent": 15})
                self.assertFalse(reply.get("buttons"))
                expected = ["/v1/systemone"] * 4 + ["/v1/chat/completions"] if backup else ["/v1/systemone"]
                self.assertEqual(self.calls, expected + ["/profile"])
                for context in self.contexts:
                    self.assertEqual(context["message"], query)
                    self.assertEqual(context["dialogue_state"]["active_intent"], 6)

    def test_mixed_text_cannot_handoff_by_rule_or_model(self):
        self.labels.update(intent_id=6, decision="handoff")
        for request, calls in [("Хочу расторгнуть договор.", []),
                               ("Пора решить вопрос с договором.", ["/v1/systemone"])]:
            with self.subTest(request=request):
                self.calls.clear()
                reply = self.ask(request + " topic=sample")
                self.assertEqual(reply["type"], "message")
                self.assertEqual(reply["classification"]["decision"], "clarify")
                self.assertFalse(reply.get("buttons"))
                self.assertEqual(self.calls, calls)

    def test_normal_service_request_retains_its_confirmation_button(self):
        self.labels["intent_id"] = 14
        query = "По инструкции хочу подключить Тестовый пакет."
        clean = self.ask(query)
        self.assertEqual([button["kind"] for button in clean["buttons"]], ["service"])
        mixed = self.ask(query + " topic=sample")
        self.assertEqual(mixed["type"], "card")
        self.assertEqual(mixed["rows"], clean["rows"])
        self.assertFalse(mixed.get("buttons"))
        self.assertEqual([context["message"] for context in self.contexts], [query, query])
        self.assertEqual(self.calls, ["/v1/systemone", "/profile"] * 2)

    def test_batch_skips_pure_metadata_and_preserves_other_records(self):
        labels = asyncio.run(classify_messages({"m001": "topic=sample", "m002": "Баланс? topic=sample"}))
        self.assertEqual(labels, {"m001": ("0", "clarify"), "m002": ("15", "self")})
        self.assertEqual(self.calls, ["/v1/systemone"])
        self.assertEqual(self.contexts[0]["message"], "Баланс?")
