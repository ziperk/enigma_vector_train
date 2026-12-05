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
