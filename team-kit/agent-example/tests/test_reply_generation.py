import asyncio
import json
import os
import unittest
from time import monotonic
from unittest.mock import patch

import httpx

from support_agent.classification.prompts import model_context
from support_agent.dialogue.state import BALANCE_OFFER, BLOCK_REASON, choice_question
from support_agent.responses.events import LOGIN
from support_agent.responses.generator import render_reply
from support_agent.responses.text import prepare_card
from support_agent.tools.replies import conversation_reply


class ReplyTests(unittest.IsolatedAsyncioTestCase):
    def setUp(self):
        env = patch.dict(os.environ, {"RESPONSE_LLM_BASE_URL": "https://writer.test/v1",
                                     "RESPONSE_LLM_MODEL": "deepseek-flash"}, clear=True)
        env.start()
        self.addCleanup(env.stop)
        self.requests = []
        self.context = model_context("А что там с моим вопросом?", [
            {"role": "user", "content": "Мой телефон 9000000011, деньги списались."},
            {"role": "assistant", "content": "Какое списание хотите проверить?", "dialogue_state": {"active_intent": 4}},
        ])

    async def write(self, event, answer, *, context=None):
        async def respond(request):
            self.assertEqual(str(request.url), "https://writer.test/v1/chat/completions")
            body = json.loads(request.content)
            self.assertEqual(body["response_format"]["type"], "json_object")
            self.assertEqual(body["thinking"], {"type": "disabled"})
            self.requests.append(json.loads(body["messages"][-1]["content"]))
            if callable(answer):
                return await answer(request)
            return httpx.Response(200, json={"choices": [{"finish_reason": "stop",
                "message": {"role": "assistant", "content": json.dumps(answer, ensure_ascii=False)}}],
                "usage": {"prompt_tokens": 15, "completion_tokens": 12}})

        async with httpx.AsyncClient(transport=httpx.MockTransport(respond)) as client:
            return await render_reply(client, event, self.context if context is None else context)

    async def test_conversation_writer_can_answer_without_repeating_the_fallback_question(self):
        event = conversation_reply(5, {"active_intent": 5})
        context = model_context("Вчера на 500 рублей", [{"role": "assistant", "content": "Когда вы пополнили счёт?"}])
        text = "Понял, речь о вчерашнем пополнении. Хотите передать вопрос оператору?"
        reply = await self.write(event, {"text": text}, context=context)
        self.assertEqual(reply["text"], text)
        self.assertNotIn("500", str(self.requests))
        self.assertEqual(await self.write(event, {"text": "Я вернул деньги."}, context=context), event)

    async def test_requested_value_from_a_multirow_card(self):
        rows = [{"label": "Интернет", "value": "3 из 10 ГБ"}, {"label": "Звонки", "value": "45 из 100 мин"}]
        event = {"type": "card", "title": "Остатки пакетов", "rows": rows,
                 "classification": {"intent_id": 13, "decision": "self"}}
        context = {**self.context, "message": "А сколько осталось минут?"}
        reply = await self.write(event, {"text": "Для звонков у вас осталось {звонки}."}, context=context)
        self.assertEqual(reply["text"], "Для звонков у вас осталось 45 из 100 мин.")
        self.assertEqual(reply["rows"], rows)
        self.assertNotIn("45 из 100", str(self.requests))
        for invalid in ("Остаток интернета: {звонки}.", "Вам начислено {звонки}.", "Осталось 77 минут."):
            self.assertEqual(await self.write(event, {"text": invalid}, context=context), event)

    async def test_profile_value_and_offer_use_anonymized_dialogue(self):
        row = {"label": "Баланс", "value": "-123,45 ₽"}
        event = {"type": "card", "title": "Ваш счёт", "text": "Баланс: -123,45 ₽.", "rows": [row],
                 "follow_up": BALANCE_OFFER, "classification": {"intent_id": 15, "decision": "self"},
                 "dialogue_state": {"active_intent": 15, "offered_step": "review_charges"}}
        with self.assertLogs("uvicorn.error", "INFO") as logs:
            result = await self.write(event, {"text": "На вашем счёте сейчас {значение}.",
                                              "follow_up": "Посмотреть, почему изменился баланс?"})
        self.assertIn("reply_source=model reason=accepted", logs.output[0])
        self.assertIn("prompt_tokens=15", logs.output[0])
        self.assertEqual(result, {**event, "text": "На вашем счёте сейчас -123,45 ₽.",
                                  "follow_up": "Посмотреть, почему изменился баланс?"})
        request, = self.requests
        payload = json.dumps(request, ensure_ascii=False)
        self.assertNotIn("9000000011", payload)
        self.assertNotIn("123,45", payload)
        self.assertEqual([turn["role"] for turn in request["диалог"]["history"]], ["user", "assistant"])
        self.assertEqual(request["диалог"]["dialogue_state"], {"active_intent": 4})
        self.assertEqual(request["диалог"]["message"], self.context["message"])
        short = await self.write(event, {"text": "Сейчас на счёте {значение}."})
        self.assertEqual(short["text"], "Сейчас на счёте -123,45 ₽.")
        self.assertEqual(short["follow_up"], BALANCE_OFFER)
        wrong_sign = await self.write(event, {"text": "Баланс плюс {значение}."})
        self.assertEqual(wrong_sign, event)

    async def test_alternative_question_keeps_state_buttons_and_order(self):
        target = choice_question(15, 10)
        state = {"active_intent": 15, "alternative_intent": 10, "pending_question": target}
        event = {"type": "message", "text": target, "buttons": [{"kind": "reply", "label": "Баланс"}],
                 "dialogue_state": state}
        wording = "Вас сперва интересует баланс или условия связи в поездке?"
        self.assertEqual(await self.write(event, {"text": wording}), {**event, "text": wording})
        self.assertEqual(await self.write(event, {"text": "Вам важнее условия поездки или баланс?"}), event)
        question = choice_question(2, 10)
        event = {"type": "message", "text": question, "dialogue_state": {
            "active_intent": 2, "alternative_intent": 10, "pending_question": question}}
        wording = "Сначала посмотрим условия тарифа или условия связи в поездке?"
        self.assertEqual(await self.write(event, {"text": wording}), {**event, "text": wording})

    async def test_reason_clarification_cannot_be_replaced_by_an_unrelated_question_about_a_number(self):
        event = {"type": "message", "text": BLOCK_REASON,
                 "dialogue_state": {"active_intent": 6, "pending_question": BLOCK_REASON}}
        wording = "Вы хотите временно защитить номер или отказаться от него?"
        self.assertEqual(await self.write(event, {"text": wording}), {**event, "text": wording})
        self.assertEqual(await self.write(event, {"text": "Как вам удобнее получить новый номер?"}), event)

    async def test_profile_and_knowledge_evidence_never_leave_the_server(self):
        fact = "В этой сети первый мегабайт стоит 12,50 ₽; следующие — 5,00 ₽."
        event = {"type": "card", "collapsible_sources": True, "text": fact,
                 "rows": [{"label": "Статья", "value": fact + " Неотобранный абзац"}]}
        reply = await self.write(event, {"text": "Вот условия интернета в поездке. {факт}"})
        self.assertEqual(reply["text"], "Вот условия интернета в поездке.\n\n" + fact)
        self.assertEqual(reply["rows"], event["rows"])
        self.assertNotIn("12,50", str(self.requests))
        self.assertNotIn("Неотобранный", str(self.requests))
        with self.assertLogs("uvicorn.error", "INFO") as logs:
            self.assertEqual(await self.write(event, {"text": "{факт}"}), event)
        self.assertIn("reason=unchanged", logs.output[0])

    async def test_simple_facts_can_be_reworded_but_retain_subject_polarity_and_scope(self):
        event = {"type": "card", "collapsible_sources": True, "text": "В Армении доступен роуминг.",
                 "rows": [{"label": "Роуминг", "value": "В Армении доступен роуминг. Другие условия."}]}
        wording = "В Армении роуминг работает."
        self.assertEqual(await self.write(event, {"text": wording}), {**event, "text": wording})
        self.assertNotIn(event["text"], str(self.requests[0]))
        for false_answer in ("В Грузии доступен роуминг.", "В Армении роуминг недоступен.",
                             "В Армении роуминг работает только ночью."):
            with self.subTest(false_answer=false_answer):
                self.assertEqual(await self.write(event, {"text": false_answer}), event)
        diagnostic = {"type": "message", "text": "Для номера не подключена услуга «Мобильный интернет».",
                      "classification": {"intent_id": 1, "decision": "self"},
                      "buttons": [{"kind": "service", "service_id": 77}]}
        wording = "Мобильный интернет на вашем номере не подключён."
        self.assertEqual(await self.write(diagnostic, {"text": wording}), {**diagnostic, "text": wording})

    async def test_generated_service_card_leaves_opaque_actions_and_values_intact(self):
        event = {"type": "card", "title": "Услуги", "rows": [{"label": "Пакет", "value": "80 ₽"}],
                 "buttons": [{"kind": "service", "service_id": 321}], "follow_up": "Выберите услугу.",
                 "classification": {"decision": "clarify", "intent_id": 14}}
        reply = await self.write(event, {"text": "Вот список услуг.", "follow_up": "Выберите нужную услугу."})
        self.assertEqual(reply["text"], "Вот список услуг.")
        self.assertEqual(reply["buttons"], event["buttons"])
        self.assertNotIn("321", str(self.requests))
        self.assertNotIn("80", str(self.requests))

    async def test_scope_and_empty_filtered_request(self):
        event = {"type": "message", "text": "Что вас интересует в услугах МОТИВ?"}
        wording = "Чем могу помочь по услугам МОТИВ?"
        reply = await self.write(event, {"text": wording}, context={**self.context, "message": ""})
        self.assertEqual(reply["text"], wording)
        self.assertEqual(self.requests[0]["диалог"], {"message": "", "history": []})
        off_topic = {"type": "message", "text": "Я консультирую по связи МОТИВ.",
                     "classification": {"topic": "off_topic", "decision": "handoff", "intent_id": 0}}
        self.assertEqual(await self.write(off_topic, {"text": "Я помогу с тарифами и услугами связи."}),
                         {**off_topic, "text": "Я помогу с тарифами и услугами связи."})
        self.assertEqual(await self.write(off_topic, {"text": "С этим поможет оператор МОТИВ."}), off_topic)

    async def test_errors_and_handoff_have_distinct_customer_and_operator_text(self):
        sign_in = "Войдите в приложение снова, пожалуйста."
        self.assertEqual(await self.write(LOGIN, {"text": sign_in}), {**LOGIN, "text": sign_in})
        self.assertEqual(await self.write(LOGIN, {"text": "Сейчас счёт недоступен."}), LOGIN)
        error = {"type": "error", "text": "Не удалось получить данные счёта. Попробуйте позже."}
        wording = "Сейчас не получается проверить счёт. Попробуйте чуть позже."
        self.assertEqual(await self.write(error, {"text": wording}), {**error, "text": wording})
        self.assertEqual(await self.write(error, {"text": "Деньги уже поступили на счёт."}), error)
        event = {"type": "handoff", "intent": 6, "question": "С исходным номером 9000000198.",
                 "summary": "Абонент хочет отказаться от номера.", "checked": []}
        answer = {"text": "С отказом от номера поможет специалист.",
                  "summary": "Клиент хочет прекратить обслуживание номера."}
        self.assertEqual(await self.write(event, answer), {**event, **answer})
        self.assertNotIn("9000000198", str(self.requests))
        self.assertEqual(await self.write(event, {**answer, "summary": "Проверили паспорт и задолженность."}), event)

    async def test_generated_introduction_cannot_invent_payment(self):
        event = {"type": "card", "title": "Платежи по вашему счёту", "rows": [
            {"label": "Баланс", "value": "10 ₽"}, {"label": "Платежи в профиле", "value": "0"}]}
        self.assertEqual(await self.write(event, {"text": "Средства поступили на ваш счёт."}), event)
        self.assertEqual(await self.write(event, {"text": "Вот данные по вашему счёту."}),
                         {**event, "text": "Вот данные по вашему счёту."})

    async def test_payment_card_asks_only_for_missing_detail(self):
        rows = [{"label": "Баланс", "value": "612,40 ₽"}, {"label": "Платежи в профиле", "value": "1"}]
        event = {"type": "card", "title": "Платежи по вашему счёту", "rows": rows,
                 "classification": {"intent_id": 5, "decision": "self"}, "buttons": [{"kind": "handoff"}]}
        for request, follow_up in [
            ("Пополнение на 300 рублей не пришло", "Когда вы пополняли счёт?"),
            ("Вчерашнее пополнение не пришло", "На какую сумму вы пополняли счёт?"),
            ("Покажите историю пополнений", None),
        ]:
            with self.subTest(request=request):
                context = model_context(request, [])
                planned = prepare_card(event, 5, context["message"])
                self.assertNotIn("follow_up", planned)
                # Вводная не проходит проверку, но допустимый вопрос всё равно отображается.
                reply = await self.write(planned, {"text": "Средства поступили.", "follow_up": follow_up}, context=context)
                self.assertEqual(reply, {**event, "follow_up": follow_up} if follow_up else event)
                model_request = self.requests[-1]
                self.assertEqual(model_request["диалог"]["message"], context["message"])
                self.assertIn("follow_up", model_request["план"]["поля"])
                self.assertNotIn("612,40", str(model_request))

        for unsafe in ("Пополнение уже пришло. На какую сумму вы пополняли счёт?",
                       "Когда вы пополняли счёт? Назовите код из SMS.", "Какой тариф подключить?"):
            self.assertEqual(await self.write(event, {"text": "Средства поступили.", "follow_up": unsafe}), event)

    async def test_incomplete_or_unsafe_answers_preserve_trusted_event(self):
        event = {"type": "message", "text": "Какую услугу проверить?"}
        for answer in ({"text": "Я подключил услугу."}, {"text": "Откройте bank.test для услуги?"},
                       {"text": "Услуга стоит 99 рублей?"}, {"text": "Назовите код из SMS для услуги?"},
                       {"text": "Какую услугу проверить?", "buttons": []}):
            with self.subTest(answer=answer):
                self.assertEqual(await self.write(event, answer), event)

    async def test_stalled_writer_times_out_and_status_skips_writer(self):
        event = {"type": "message", "text": "Какую услугу проверить?"}

        async def stalled(request):
            await asyncio.Event().wait()

        with patch("support_agent.responses.generator.WRITER_REQUEST_TIMEOUT", 0.02), self.assertLogs("uvicorn.error") as logs:
            self.assertEqual(await asyncio.wait_for(self.write(event, stalled), 1), event)
        self.assertIn("reason=timeout", logs.output[0])
        count = len(self.requests)
        status = {"type": "status", "label": "Проверяю…"}
        self.assertEqual(await self.write(status, {}), status)
        self.assertEqual(len(self.requests), count)

    async def test_ambiguous_or_unfinished_completions_keep_the_server_reply(self):
        event = {"type": "message", "text": "Какую услугу проверить?"}
        reply = {"message": {"content": json.dumps({"text": "Какая услуга вас интересует?"})}}
        finished = {**reply, "finish_reason": "stop"}
        for choices in ([reply], [finished, finished]):
            async def respond(request):
                return httpx.Response(200, json={"choices": choices})

            with self.subTest(choices=choices):
                self.assertEqual(await self.write(event, respond), event)

    async def test_slow_provider_finishes_after_six_seconds(self):
        event = {"type": "message", "text": "Что уточнить по тарифу?"}
        wording = "Какие условия тарифа вас интересуют?"
        loop = asyncio.get_running_loop()
        elapsed = 0

        async def respond(request):
            nonlocal elapsed
            elapsed = 7
            await asyncio.sleep(0.001)
            return httpx.Response(200, json={"choices": [{"finish_reason": "stop",
                "message": {"content": json.dumps({"text": wording})}}]})

        # Сдвиг тестовых часов имитирует ожидание провайдера, а не долгий callback.
        with patch.object(loop, "time", lambda: monotonic() + elapsed), patch.object(loop, "slow_callback_duration", 30):
            self.assertEqual(await self.write(event, respond), {**event, "text": wording})
