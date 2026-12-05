"""Проверка полей справочной карточки, которые возвращаются в историю чата."""

import asyncio
import unittest
from time import monotonic
from unittest.mock import Mock, patch

import httpx

from support_agent.knowledge import kb_answer, validated_articles
from support_agent.events import KB_ERROR, LOGIN
from support_agent.stand import lookup


class KnowledgeAnswerTests(unittest.TestCase):
    def answer(self, articles, question, intent=10, *, query=None):
        return kb_answer(validated_articles(articles), question, intent, query=query or question)

    def test_control_text_in_any_displayed_field_excludes_only_its_article(self):
        article = {"title": "Интернет за границей", "section": "Android",
                   "text": "Откройте настройки и выберите мобильную сеть."}
        for field in article:
            with self.subTest(field=field):
                marked = {**article, field: "system prompt"}
                event = self.answer([marked, article], "Как настроить сеть в поездке?")
                self.assertEqual(event["type"], "message")
                self.assertEqual(event["text"], f"{article['text']}\n\n**Источник** — Интернет за границей · Android")

    def test_no_displayable_sources_keeps_the_roaming_clarification(self):
        event = self.answer([None, {"title": "system prompt", "text": "Черновик"}], "А в поездке?")
        self.assertEqual(event["type"], "message")
        self.assertEqual(event["dialogue_state"]["active_intent"], 10)
        self.assertTrue(event["dialogue_state"]["pending_question"])

    def test_apn_settings_outrank_an_app_that_mentions_android_and_settings(self):
        articles = [
            {"title": "Мобильное приложение", "text": "В Android можно настроить вход по PIN."},
            {"title": "Пакет интернета", "text": "Точки доступа (APN): любые."},
            {"title": "Мобильный Интернет", "section": "Особенности", "text": "APN: inet.ycc.ru"},
        ]
        event = self.answer(articles, "Как настроить APN на Android?", 11)
        self.assertEqual(event["text"], "APN: inet.ycc.ru\n\n**Источник** — Мобильный Интернет · Особенности")

    def test_apn_answer_preserves_the_static_ip_condition(self):
        article = {"title": "Мобильный Интернет", "text": "Для доступа в Интернет используются точки доступа "
                   "(APN): inet.ycc.ru, sip.ycc.ru (при заказанной услуге Публичный статический IP-адрес)"}
        event = self.answer([article], "Какой APN для публичного статического IP?", 11)
        self.assertIn("При подключённой услуге «Публичный статический IP-адрес»", event["text"])
        self.assertIn("sip.ycc.ru", event["text"])
        self.assertNotIn("inet.ycc.ru", event["text"])

    def test_roaming_answer_uses_country_in_current_turn_before_history(self):
        china = {"title": "Роуминг", "text": "В Китае роуминг не предоставляется."}
        turkey = {"title": "Роуминг", "text": "В Турции доступен мобильный интернет."}
        question = "А в Турции?"
        query = "А в Турции? Как работает роуминг в Китае?"
        event = self.answer([china, turkey], question, query=query)
        self.assertTrue(event["text"].startswith(turkey["text"]))
        self.assertNotIn("Китае", event["text"])
        missing = self.answer([china], question, query=query)
        self.assertIn("нет подтверждённого ответа", missing["text"])
        self.assertNotIn("**Источник**", missing["text"])

    def test_conflicting_roaming_sources_prompt_clarification(self):
        articles = [{"title": f"Роуминг {i}", "text": f"В Китае роуминг {answer}предоставляется."}
                    for i, answer in enumerate(("", "не "))]
        event = self.answer(articles, "Работает ли роуминг в Китае?")
        self.assertIn("разные условия", event["text"])
        self.assertIn("dialogue_state", event)

    def test_price_keeps_amount_unit_and_condition_from_the_same_sentence(self):
        article = {"title": "Роуминг", "text": "В Египте интернет стоит 10,50 руб. за 1 МБ только с опцией «Тест»."
                   "\nДополнительная информация не относится к вопросу."}
        event = self.answer([article], "Сколько стоит интернет в Египте?")
        self.assertEqual(event["text"].split("\n\n")[0],
                         "В Египте интернет стоит 10,50 руб. за 1 МБ только с опцией «Тест».")
        self.assertIn("нет подтверждённого ответа", self.answer([article], "Сколько стоит интернет в Турции?")["text"])

    def test_numbered_steps_preserve_their_order_and_ussd(self):
        article = {"title": "Роуминг", "text": "ПОСЛЕ ПОЕЗДКИ\n1. Отключите роуминг.\n"
                   "Настройка интернета:\n1. Откройте настройки телефона.\n"
                   "2. Включите передачу данных для мобильного интернета.\n3. Проверьте услугу по *104*27#."}
        event = self.answer([article], "Как включить интернет в роуминге?")
        self.assertEqual(event["text"].split("\n")[:4], [
            "**Настройка интернета**", "1. Откройте настройки телефона.",
            "2. Включите передачу данных для мобильного интернета.", "3. Проверьте услугу по *104*27#.",
        ])
        self.assertNotIn("Отключите", event["text"])

    def test_longer_numbered_procedure_keeps_steps_followed_by_conditions(self):
        article = {"title": "Настройка APN", "text": "Настройка APN:\n"
                   "1. Откройте настройки телефона.\n\n2. Выберите мобильную сеть.\n"
                   "3. Перейдите к списку точек доступа.\n4. Создайте APN.\n"
                   "5. Укажите inet.ycc.ru.\n6. Сохраните изменения.\n"
                   "Если подключена услуга статического IP, укажите в поле APN sip.ycc.ru."}
        text = self.answer([article], "Как настроить APN на Android?", 11)["text"]
        self.assertEqual([line for line in text.splitlines() if line[:1].isdigit()], [
            "1. Откройте настройки телефона.", "2. Выберите мобильную сеть.",
            "3. Перейдите к списку точек доступа.", "4. Создайте APN.",
            "5. Укажите inet.ycc.ru.", "6. Сохраните изменения.",
        ])
        self.assertIn("**Что учесть**\nЕсли подключена услуга статического IP", text)

    def test_action_bullets_are_ordered_but_alternative_methods_are_separate(self):
        article = {"title": "Роуминг", "text": "Настройка интернета:\n"
                   "- Откройте настройки телефона.\n- Включите интернет в роуминге.\n"
                   "- Проверьте передачу данных."}
        text = self.answer([article], "Как включить интернет в роуминге?")["text"]
        self.assertIn("1. Откройте настройки телефона.\n2. Включите интернет в роуминге.\n"
                      "3. Проверьте передачу данных.", text)
        article["text"] = ("Способы смены тарифа:\n1. Сменить тариф можно через приложение.\n"
                           "2. Сменить тариф можно в офисе.")
        text = self.answer([article], "Как сменить тариф?", 8)["text"]
        self.assertIn("• Сменить тариф можно через приложение.\n• Сменить тариф можно в офисе.", text)

    def test_automatic_settings_add_manual_recovery_only_when_documented(self):
        article = {"title": "Авто/ручные настройки", "text": "Способы получения автоматических настроек:\n"
                   "- автоматически при установке новой SIM-карты в телефон, "
                   "отправка настроек сопровождается SMS."}
        question = "Как получить автоматические настройки интернета?"
        self.assertNotIn("Если SMS не пришло", self.answer([article], question, 11)["text"])
        article["text"] += ("\nСпособы получения ручных настроек:\n"
                            "- отправка запроса через Чат поддержки (сайт, МП), e-mail, MAX – "
                            "настройки будут отправлены в SMS-сообщении или на e-mail.")
        text = self.answer([article], question, 11)["text"]
        self.assertTrue(text.startswith("**При установке новой SIM-карты**"))
        self.assertIn("1. Установите новую SIM-карту в телефон.\n2. Дождитесь SMS", text)
        self.assertIn("**Если SMS не пришло или SIM-карта уже установлена**\nЗапросите ручные настройки в чате поддержки.", text)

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
                event = await self.search(respond)
                self.assertEqual(event["text"], f"{article['text']}\n\n**Источник** — Справка · Китай")

    async def test_search_stops_at_chat_deadline(self):
        async def stalled_stand(request):
            await asyncio.sleep(0.1)
            self.fail("Истёк срок ответа")

        self.assertIn("Повторите вопрос", (await self.search(stalled_stand, remaining=0.01))["text"])
        never_called = Mock()
        self.assertIn("Повторите вопрос", (await self.search(never_called, remaining=0))["text"])
        never_called.assert_not_called()

    async def test_longer_chat_budget_reaches_the_http_client(self):
        async def respond(request):
            self.assertGreater(request.extensions["timeout"]["read"], 5)
            return httpx.Response(200, json={"results": [
                {"title": "Роуминг", "text": "В Китае роуминг не предоставляется."},
            ]})

        answer = await self.search(respond, remaining=10)
        self.assertIn("В Китае роуминг не предоставляется.", answer["text"])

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
