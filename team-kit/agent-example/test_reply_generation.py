import asyncio
import json
import unittest
from time import monotonic
from unittest.mock import patch

import httpx

from support_agent.model_providers import ModelProvider
from support_agent.replies import render_reply


class ReplyTests(unittest.IsolatedAsyncioTestCase):
    async def test_profile_facts_are_rendered_without_a_model_reinterpreting_the_request(self):
        for intent, row in ((15, {"label": "Баланс", "value": "123,45 ₽"}),
                            (13, {"label": "Остаток SMS", "value": "29 из 100"})):
            with self.subTest(intent=intent), patch("support_agent.replies.primary_provider") as provider:
                card = {"type": "card", "rows": [row], "follow_up": "Рассказать подробнее?"}
                result = await render_reply(None, card, intent, monotonic() + 1)
                provider.assert_not_called()
                self.assertEqual(result, {**card, "text": f"{row['label']}: {row['value']}."})

    async def test_clarifications_statuses_and_diagnostics_do_not_become_model_evidence(self):
        with patch("support_agent.replies.primary_provider") as provider:
            for event in ({"type": "message", "text": "Какой платёж нужно проверить?"},
                          {"type": "message", "text": "Требуется подключить услугу.", "buttons": [{"kind": "service"}]},
                          {"type": "error", "text": "Профиль недоступен."}):
                self.assertEqual(await render_reply(None, event, 4, monotonic() + 1), event)
            provider.assert_not_called()

    async def test_service_catalogue_preserves_every_choice_and_follow_up(self):
        for intent in (9, 14):
            event = {"type": "card", "title": "Услуги", "rows": [{"label": "Пакет", "value": "Включён"}],
                     "buttons": [{"kind": "service", "service_id": 42}], "follow_up": "Выберите услугу."}
            with patch("support_agent.replies.primary_provider") as provider:
                result = await render_reply(None, event, intent, monotonic() + 1)
            provider.assert_not_called()
            self.assertEqual(result, event)

    async def test_slow_or_ungrounded_rewrite_returns_selected_fact(self):
        event = {"type": "card", "collapsible_sources": True, "text": "В Грузии доступен роуминг.",
                 "rows": [{"label": "Связь за границей", "value": "В Грузии доступен роуминг."}]}

        async def stalled(request):
            await asyncio.sleep(10)

        def unrelated(request):
            return httpx.Response(200, json={"choices": [{"finish_reason": "stop",
                "message": {"content": "В Грузии роуминг доступен только на дорогих тарифах."}}]})

        provider = ModelProvider("deepseek", "https://flash.test", "flash", "")
        for response in (stalled, unrelated):
            with self.subTest(response=response), patch("support_agent.replies.primary_provider", return_value=provider):
                async with httpx.AsyncClient(transport=httpx.MockTransport(response)) as client:
                    result = await render_reply(client, event, 10, monotonic() + 0.02)
                self.assertEqual(result, event)

    async def test_flash_sees_only_the_selected_answer_from_a_kb_article(self):
        fact = "В Армении доступен роуминг."
        row = {"label": "Роуминг", "value": fact + " В Латвии доступна только голосовая связь."}
        event = {"type": "card", "text": fact, "collapsible_sources": True, "rows": [row]}

        def respond(request):
            body = json.loads(request.content)
            self.assertEqual(json.loads(body["messages"][-1]["content"]), {"справка": fact})
            return httpx.Response(200, json={"choices": [{"finish_reason": "stop",
                "message": {"content": "Да, в Армении роуминг доступен."}}]})

        provider = ModelProvider("deepseek", "https://flash.test", "flash", "")
        with patch("support_agent.replies.primary_provider", return_value=provider):
            async with httpx.AsyncClient(transport=httpx.MockTransport(respond)) as client:
                reply = await render_reply(client, event, 10, monotonic() + 1)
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
                reply = await render_reply(None, event, 11, monotonic() + 1)
                self.assertEqual(reply, event)
