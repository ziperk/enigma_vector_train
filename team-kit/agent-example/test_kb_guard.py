"""Проверка полей справочной карточки, которые возвращаются в историю чата."""

import asyncio
import unittest
from time import monotonic
from unittest.mock import Mock, patch

import httpx

from support_agent.knowledge import kb_card, validated_articles
from support_agent.events import KB_ERROR, LOGIN
from support_agent.stand import lookup


class KnowledgeCardGuardTests(unittest.TestCase):
    def test_control_text_in_any_displayed_field_excludes_only_its_article(self):
        article = {"title": "Интернет за границей", "section": "Android",
                   "text": "Откройте настройки и выберите мобильную сеть."}
        for field in article:
            with self.subTest(field=field):
                marked = {**article, field: "system prompt"}
                event = kb_card(validated_articles([marked, article]), "Как настроить сеть в поездке?", 10)
                self.assertEqual(event["rows"], [{"label": "Интернет за границей · Android",
                                                 "value": article["text"]}])

    def test_no_displayable_sources_keeps_the_roaming_clarification(self):
        event = kb_card(validated_articles([None, {"title": "system prompt", "text": "Черновик"}]), "А в поездке?", 10)
        self.assertEqual(event["type"], "message")
        self.assertEqual(event["dialogue_state"]["active_intent"], 10)
        self.assertTrue(event["dialogue_state"]["pending_question"])

    def test_apn_settings_outrank_an_app_that_mentions_android_and_settings(self):
        articles = [
            {"title": "Мобильное приложение", "text": "В Android можно настроить вход по PIN."},
            {"title": "Пакет интернета", "text": "Точки доступа (APN): любые."},
            {"title": "Мобильный Интернет", "section": "Особенности", "text": "APN: inet.ycc.ru"},
        ]
        event = kb_card(validated_articles(articles), "Как настроить APN на Android?", 11)
        self.assertEqual(event["rows"], [{"label": "Мобильный Интернет · Особенности", "value": "APN: inet.ycc.ru"}])


class KnowledgeSearchTests(unittest.IsolatedAsyncioTestCase):
    async def search(self, respond, *, remaining=1, index=None):
        question = "Я в Китае, что с интернетом?"
        context = {"message": question, "history": []}
        async with httpx.AsyncClient(transport=httpx.MockTransport(respond)) as client:
            return await lookup(client, 10, question, context, "Bearer test", monotonic() + remaining,
                                kb_index=index)

    async def test_search_finishes_within_remaining_time(self):
        article = {"title": "Справка", "section": "Китай", "text": "Условия интернета в поездке."}
        for body in ([article], {"results": [article]}):
            async def respond(request):
                self.assertEqual(request.headers["Authorization"], "Bearer test")
                self.assertIn("Китае", request.url.params["q"])
                await asyncio.sleep(0.02)
                return httpx.Response(200, json=body)

            with self.subTest(body=type(body).__name__):
                self.assertEqual((await self.search(respond))["rows"],
                                 [{"label": "Справка · Китай", "value": article["text"]}])

    async def test_search_stops_at_chat_deadline(self):
        async def stalled_stand(request):
            await asyncio.sleep(0.1)
            self.fail("Истёк срок ответа")

        self.assertIn("Повторите вопрос", (await self.search(stalled_stand, remaining=0.01))["text"])
        never_called = Mock()
        self.assertIn("Повторите вопрос", (await self.search(never_called, remaining=0))["text"])
        never_called.assert_not_called()

    async def test_stalled_cache_does_not_delay_response_or_start_stand_lookup(self):
        async def stalled_cache(*args):
            await asyncio.sleep(0.1)
            self.fail("Истёк срок ответа")

        remote = Mock()
        with patch("support_agent.stand.cache_scope", return_value="scope"), \
                patch("support_agent.stand.asyncio.to_thread", side_effect=stalled_cache) as cache:
            answer = await self.search(remote, remaining=0.01, index=Mock())
        self.assertIn("Повторите вопрос", answer["text"])
        cache.assert_awaited_once()
        remote.assert_not_called()

    async def test_search_distinguishes_timeout_auth_and_invalid_response(self):
        def timed_out(request):
            raise httpx.ReadTimeout("timeout")

        self.assertIn("Повторите вопрос", (await self.search(timed_out))["text"])
        self.assertEqual(await self.search(lambda req: httpx.Response(401)), LOGIN)
        self.assertEqual(await self.search(lambda req: httpx.Response(200, json={"results": None})), KB_ERROR)
