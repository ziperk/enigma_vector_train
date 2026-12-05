"""Проверка полей справочной карточки, которые возвращаются в историю чата."""

import asyncio
import unittest
from time import monotonic
from unittest.mock import Mock, patch

import httpx

from support_agent.knowledge import kb_card, validated_articles
from support_agent.dialogue import OPERATOR_OFFER, TOPIC_QUESTIONS, turn_state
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

    def test_missing_or_conflicting_conditions_offer_help_once_the_place_is_known(self):
        country = "Какие условия в Латвии?"
        followup = "А там доступен роуминг?"
        sources = [{"title": "Справка", "text": text} for text in
                   ("В Латвии роуминг доступен.", "В Латвии роуминг недоступен.")]
        for articles in ([], sources):
            for turns in (((0, country),), ((0, followup), (1, country))):
                with self.subTest(articles=articles, turns=turns):
                    event = kb_card(articles, turns[0][1], 10, turns=turns)
                    self.assertIn("разные условия" if articles else "нет подтверждённых условий", event["text"])
                    self.assertTrue(event["text"].endswith(OPERATOR_OFFER))
                    self.assertEqual(event["dialogue_state"]["pending_question"], OPERATOR_OFFER)
                    self.assertEqual([button["kind"] for button in event["buttons"]], ["handoff"])
                    parsed = turn_state({"role": "assistant", "content": event["text"],
                                         "dialogue_state": event["dialogue_state"]})
                    self.assertEqual(parsed.get("knowledge_turn"), 2 if len(turns) > 1 else None)
        unknown = kb_card([], followup, 10)
        self.assertEqual(unknown["dialogue_state"]["pending_question"], TOPIC_QUESTIONS[10])

    def test_apn_settings_outrank_an_app_that_mentions_android_and_settings(self):
        articles = [
            {"title": "Мобильное приложение", "text": "В Android можно настроить вход по PIN."},
            {"title": "Пакет интернета", "text": "Точки доступа (APN): любые."},
            {"title": "Мобильный Интернет", "section": "Особенности", "text": "APN: inet.ycc.ru"},
        ]
        event = kb_card(validated_articles(articles), "Как настроить APN на Android?", 11)
        self.assertEqual(event["rows"], [{"label": "Мобильный Интернет · Особенности", "value": "APN: inet.ycc.ru"}])

    def test_selects_current_destination_and_preserves_service_price_units_and_exception(self):
        source = {"title": "Справочник для поездок", "section": "В Норвегии",
                  "text": "В Норвегии разговор стоит 18 рублей за минуту.\n"
                          "В Швеции интернет стоит 31 рубль за МБ.\n"
                          "В Норвегии трафик стоит 4,25 ₽ за МБ.\nТолько с пакетом «Север»."}
        question = "Почём интернет в Норвегии?"
        event = kb_card([source], question, 10, query=f"{question} До этого спрашивал про связь в Швеции.")
        self.assertIn("4,25 ₽ за МБ.", event["text"])
        self.assertIn("Только с пакетом «Север».", event["text"])
        self.assertNotIn("31", event["text"])
        self.assertNotIn("18", event["text"])
        self.assertTrue(event["collapsible_sources"])
        self.assertEqual(event["rows"][0]["value"], source["text"])
        for unavailable in ("Сколько стоят звонки в Швеции?", "Какова цена SMS в Норвегии?"):
            self.assertEqual(kb_card([source], unavailable, 10)["type"], "message")

    def test_clarifies_conflicting_service_status_and_respects_article_section(self):
        sources = [{"title": "Доступность", "section": "В Исландии", "text": "Доступен мобильный интернет."},
                   {"title": "Международная связь", "text": "В Исландии мобильный интернет не работает."}]
        event = kb_card(sources, "Как работает интернет в Исландии?", 10)
        self.assertIn("разные условия", event["text"])
        self.assertTrue(event["dialogue_state"]["pending_question"])
        sources[1]["text"] = "В Финляндии мобильный интернет не работает."
        self.assertEqual(kb_card(sources, "Как работает интернет в Исландии?", 10)["type"], "card")

    def test_current_destination_overrides_the_country_in_a_referenced_turn(self):
        norway = {"title": "Роуминг", "text": "В Норвегии доступен интернет."}
        peru = {"title": "Условия поездки", "text": "В Перу предоставляется роуминг."}
        for current in ("Я про перу", "Насчёт Перу", "А Перу?", "связь перу"):
            query = f"{current} Я собираюсь в Норвегию, что с роумингом?"
            with self.subTest(current=current):
                reply = kb_card([norway, peru], current, 10, query=query)
                self.assertIn("В Перу", reply["text"])
                missing = kb_card([norway], current, 10, query=query)
                self.assertTrue(missing["dialogue_state"]["pending_question"])

    def test_demonstrative_uses_only_the_referenced_place_and_its_inflected_forms(self):
        source = {"title": "Условия за границей", "text": "В Египте интернет стоит 4 рубля за МБ."}
        other = {"title": "Роуминг в Литве", "text": "Интернет стоит 8 рублей за МБ."}
        for current in ("Сколько стоит интернет в этой стране?", "Сколько стоит мегабайт там?",
                        "А там?", "А здесь?", "Интересует именно мобильный интернет."):
            with self.subTest(current=current):
                query = f"{current} Лечу в Египет."
                self.assertIn("4 рубля за МБ", kb_card([other, source], current, 10, query=query)["text"])
                self.assertEqual(kb_card([other], current, 10, query=query)["type"], "message")
                self.assertEqual(kb_card([other, source], current, 10)["type"], "message")

    def test_destination_names_with_shared_adjective_are_not_interchangeable(self):
        source = {"title": "Роуминг", "text": "В Южной Корее роуминг не работает."}
        self.assertIn("Корее", kb_card([source], "Есть ли роуминг в Южной Корее?", 10)["text"])
        self.assertEqual(kb_card([source], "А в Южной Африке?", 10)["type"], "message")

    def test_price_can_be_answered_by_explicit_roaming_unavailability(self):
        source = {"title": "Памятка", "text": "В Армении роуминг недоступен."}
        self.assertEqual(kb_card([source], "Сколько стоит интернет в Армении?", 10)["text"], source["text"])
        for unrelated in ("В Армении не поддерживается автоплатёж.", "В Армении звонок стоит 3 рубля."):
            self.assertEqual(kb_card([{**source, "text": unrelated}],
                                     "Сколько стоит интернет в Армении?", 10)["type"], "message")

    def test_procedure_keeps_actions_in_order_and_following_qualifications(self):
        source = {"title": "Помощь с подключением", "text": "Параметры модема:\n"
                  "1) Откройте настройки.\n2) Создайте новый профиль модема.\n"
                  "3) Сохраните изменения.\nПри смене SIM повторите настройку.\n"
                  "Другие услуги:\n1) Нажмите кнопку оплаты."}
        answer = kb_card([source], "Как настроить модем?", 11)["text"]
        self.assertIn("1. Откройте настройки.\n2. Создайте новый профиль модема.\n3. Сохраните изменения.", answer)
        self.assertIn("При смене SIM повторите настройку.", answer)
        self.assertNotIn("оплаты", answer)

    def test_alternatives_are_not_ordered_and_recovery_only_uses_documented_channels(self):
        source = {"title": "Способы настройки", "text": "Варианты автоматической настройки:\n"
                  "• Профиль приходит в SMS после активации.\n"
                  "Способы ручной настройки:\n- Получить параметры у специалиста в салоне.\n"
                  "- Запросить файл в приложении."}
        question = "Как получить автоматические параметры?"
        answer = kb_card([source], question, 11)["text"]
        self.assertIn("Профиль приходит в SMS после активации.", answer)
        self.assertIn("• Получить параметры у специалиста в салоне.\n• Запросить файл в приложении.", answer)
        self.assertNotIn("1.", answer)
        source["text"] = source["text"].split("\nСпособы ручной")[0]
        self.assertNotIn("ручной", kb_card([source], question, 11)["text"])

    def test_qualified_apn_comes_from_article_and_matches_requested_plan(self):
        source = {"title": "Настройки точки доступа", "text":
                  "Доступные APN: basic.example, club.example (для корпоративной группы)."}
        answer = kb_card([source], "Какая APN нужна для корпоративной группы?", 11)["text"]
        self.assertIn("club.example (для корпоративной группы)", answer)
        self.assertNotIn("basic.example", answer)
        self.assertIn("basic.example", kb_card([source], "Подскажите APN", 11)["text"])

    def test_subscriber_summary_keeps_channel_and_exception_without_copying_notification_templates(self):
        source = {"title": "Личный кабинет абонента",
                  "text": "- Изменение тарифного плана, в т.ч. в МП (искл. тариф «Семейный»)."}
        text = kb_card([source], "Как изменить тарифный план?", 8)["text"]
        self.assertIn("В личном кабинете", text)
        self.assertIn("Семейный", text)
        self.assertIn("в том числе в мобильном приложении (исключение —", text)
        source = {"title": "Настройка", "text": "Варианты автоматической настройки:\n"
                  "- При активации настройки придут в СМС с текстом «Введите PIN 4321 и наберите *567#».\n"
                  "- КЦ, СО.\nСпособы ручной настройки:\n- В чате приложения подскажут параметры."}
        text = kb_card([source], "Как получить автоматические настройки?", 11)["text"]
        self.assertIn("При активации", text)
        self.assertIn("В чате приложения", text)
        for internal in ("4321", "*567#", "КЦ, СО", "с текстом"):
            self.assertNotIn(internal, text)

    def test_selects_an_answer_to_the_question_even_when_the_first_fact_mentions_the_subject(self):
        examples = [
            (11, "По какой причине не работает раздача?", "Раздача", "Включите раздачу данных.",
             "В международном роуминге раздача запрещена."),
            (10, "Где проверить покрытие сети?", "Покрытие сети", "Покрытие сети зависит от рельефа.",
             "Карту покрытия можно посмотреть в приложении."),
            (8, "Как перейти на свой тариф?", "Переход между тарифами", "Смена тарифа занимает сутки.",
             "Перейдите на тариф через кабинет абонента."),
            (8, "Могу ли я подключить безлимит?", "Безлимит", "Безлимит действует в домашнем регионе.",
             "Пакет закрыт для новых подключений."),
            (8, "Можно перейти на тариф с безлимитом?", "Безлимит", "Безлимит действует в домашнем регионе.",
             "Пакет закрыт для новых подключений."),
            (10, "Как посмотреть покрытие сети?", "Покрытие сети", "Покрытие сети зависит от рельефа.",
             "Карту покрытия можно посмотреть в приложении."),
        ]
        for intent, question, title, distraction, evidence in examples:
            with self.subTest(question=question):
                source = {"title": title, "text": distraction}
                self.assertEqual(kb_card([source], question, intent)["type"], "message")
                source["text"] += "\n" + evidence
                self.assertIn(evidence, kb_card([source], question, intent)["text"])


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
