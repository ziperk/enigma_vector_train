import asyncio
import json
import unittest
from time import monotonic
from unittest.mock import patch

import httpx

from support_agent.model_providers import ModelProvider
from support_agent.replies import render_reply


class ReplyTests(unittest.IsolatedAsyncioTestCase):
    async def render(self, respond, budget=1):
        template = {"type": "card", "title": "Ваш счёт", "rows": [{"label": "Баланс", "value": "123,45 ₽"}]}
        provider = ModelProvider("deepseek", "https://flash.test", "deepseek-flash", "")
        with patch("support_agent.replies.primary_provider", return_value=provider):
            async with httpx.AsyncClient(transport=httpx.MockTransport(respond)) as client:
                event = await render_reply(client, template, "Какой баланс?", 15, monotonic() + budget)
        self.assertEqual(event["rows"], template["rows"])
        return event["text"]

    async def test_only_placeholder_goes_to_flash(self):
        def respond(request):
            body = json.loads(request.content)
            self.assertNotIn("123,45", body["messages"][-1]["content"])
            self.assertEqual(body["thinking"]["type"], "disabled")
            return httpx.Response(200, json={"choices": [{"finish_reason": "stop",
                "message": {"content": "На вашем счёте ⟦A⟧."}}]})
        self.assertEqual(await self.render(respond), "На вашем счёте 123,45 ₽.")

    async def test_service_catalogue_preserves_every_choice_and_follow_up(self):
        for intent in (9, 14):
            event = {"type": "card", "title": "Услуги", "rows": [{"label": "Пакет", "value": "Включён"}],
                     "buttons": [{"kind": "service", "service_id": 42}], "follow_up": "Выберите услугу."}
            with patch("support_agent.replies.primary_provider") as provider:
                result = await render_reply(None, event, "Покажите услуги", intent, monotonic() + 1)
            provider.assert_not_called()
            self.assertEqual(result, event)

    async def test_slow_generation_returns_balance_template(self):
        async def stalled(request):
            await asyncio.sleep(10)
        self.assertEqual(await self.render(stalled, 0.02), "Баланс: 123,45 ₽.")

    async def test_flash_sees_only_the_selected_answer_from_a_kb_article(self):
        fact = "В Армении доступен роуминг."
        row = {"label": "Роуминг", "value": fact + " В Латвии доступна только голосовая связь."}
        event = {"type": "card", "text": fact, "collapsible_sources": True, "rows": [row]}

        def respond(request):
            body = json.loads(request.content)
            self.assertEqual(json.loads(body["messages"][-1]["content"])["справка"], fact)
            return httpx.Response(200, json={"choices": [{"finish_reason": "stop",
                "message": {"content": "Да, в Армении роуминг доступен."}}]})

        provider = ModelProvider("deepseek", "https://flash.test", "flash", "")
        with patch("support_agent.replies.primary_provider", return_value=provider):
            async with httpx.AsyncClient(transport=httpx.MockTransport(respond)) as client:
                reply = await render_reply(client, event, "Будет ли связь в Армении?", 10, monotonic() + 1)
        self.assertIn("Да, в Армении", reply["text"])
        self.assertEqual(reply["rows"], [row])

    async def test_kb_instructions_and_exact_conditions_are_delivered_verbatim(self):
        provider = ModelProvider("deepseek", "https://flash.test", "flash", "")
        for answer in ("1. Откройте настройки.\n2. Включите режим модема.",
                       "Первый мегабайт стоит 12,50 ₽.", "Услуга действует только в домашней сети.",
                       "В этой стране роуминг недоступен."):
            with self.subTest(answer=answer), patch("support_agent.replies.primary_provider", return_value=provider):
                event = {"type": "card", "text": answer, "collapsible_sources": True,
                         "rows": [{"label": "Справка", "value": answer}]}
                reply = await render_reply(None, event, "Расскажите подробнее", 11, monotonic() + 1)
                self.assertEqual(reply, event)
