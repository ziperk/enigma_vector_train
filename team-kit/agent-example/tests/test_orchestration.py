"""Проверки LangGraph через публичный поток событий /chat."""

import json
import os
import unittest
from unittest.mock import patch

import httpx
from fastapi.testclient import TestClient

import main
from support_agent.classification.prompts import Classification
from support_agent.responses.events import message


class OrchestrationTests(unittest.TestCase):
    def setUp(self):
        self.enterContext(patch.dict(os.environ, ORCHESTRATOR_LLM_ENABLED="1",
                                     ORCHESTRATOR_LLM_BASE_URL="https://planner.test/v1",
                                     ORCHESTRATOR_LLM_MODEL="planner"))
        self.route = self.enterContext(patch("support_agent.dialogue.chat.classify",
                                             return_value=Classification.motif(5)))
        self.lookup = self.enterContext(patch("support_agent.dialogue.chat.lookup",
                                              return_value=message("Результат проверки.")))
        self.enterContext(patch("support_agent.dialogue.chat.render_reply",
                                side_effect=lambda client, event, context: event))
        client = httpx.AsyncClient
        self.enterContext(patch.object(httpx, "AsyncClient", side_effect=lambda **kwargs:
            client(transport=httpx.MockTransport(self.respond), **kwargs)))
        self.client = self.enterContext(TestClient(main.app))
        self.analysis = {"goal": "Разобраться с пополнением", "missing_detail": None}
        self.requests = []

    def respond(self, request):
        self.assertEqual(request.url.path, "/v1/chat/completions")
        self.assertNotIn("subscriber-token", str(request.content))
        body = json.loads(request.content)
        context = json.loads(body["messages"][-1]["content"])
        self.requests.append(context)
        answer = self.analysis if len(self.requests) == 1 else self.selection
        return httpx.Response(200, json={"choices": [{
            "finish_reason": "stop", "message": {"content": json.dumps(answer)},
        }]})

    def chat(self, text="Покажите, сколько сейчас денег на счёте", history=()):
        response = self.client.post("/chat", headers={"Authorization": "Bearer subscriber-token"},
                                    json={"message": text, "history": list(history)})
        self.assertEqual(response.status_code, 200)
        return [json.loads(line.removeprefix("data: ")) for line in response.text.splitlines() if line.startswith("data: ")]

    def test_analysis_reaches_action_model_and_selected_tool_runs_once(self):
        self.analysis = {"goal": "Узнать текущий остаток средств", "missing_detail": None}
        self.selection = {"action": "show_balance"}
        events = self.chat()
        self.assertEqual(len(self.requests), 2)
        self.assertNotIn("резюме_задачи", self.requests[0])
        self.assertEqual(self.requests[1]["резюме_задачи"], self.analysis)
        self.lookup.assert_awaited_once()
        self.assertEqual(self.lookup.await_args.args[1], 15)
        self.assertEqual(events[-1]["classification"]["intent_id"], 15)
        self.assertEqual(events[1]["label"], "Выбираю следующий шаг…")
        self.assertEqual(events[2]["label"], "Проверяю баланс…")
        self.assertNotIn("резюме_задачи", json.dumps(events, ensure_ascii=False))

    def test_payment_followup_offers_operator_without_another_lookup(self):
        self.selection = {"action": "offer_operator"}
        events = self.chat("Вчера на пятьсот рублей", [
            {"role": "user", "content": "Не дошло пополнение"},
            {"role": "assistant", "content": "Когда и на какую сумму вы пополнили счёт?",
             "dialogue_state": {"active_intent": 5}},
        ])
        self.assertIn("continue_dialogue", self.requests[1]["доступные_действия"])
        self.lookup.assert_not_awaited()
        self.assertEqual(events[-1]["type"], "message")
        self.assertEqual(events[-1]["buttons"][0]["kind"], "handoff")

    def test_unavailable_action_falls_back_to_classified_tool(self):
        self.selection = {"action": "check_activation"}
        self.chat()
        self.lookup.assert_awaited_once()
        self.assertEqual(self.lookup.await_args.args[1], 5)

    def test_invalid_analysis_skips_action_model(self):
        self.analysis = {"action": "check_activation"}
        self.chat()
        self.assertEqual(len(self.requests), 1)
        self.lookup.assert_awaited_once()
        self.assertEqual(self.lookup.await_args.args[1], 5)
