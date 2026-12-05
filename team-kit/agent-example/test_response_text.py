import asyncio
import json
import unittest
from time import monotonic
from unittest.mock import patch

import httpx

from support_agent.events import ACTIVATION_LIST_TITLE, avoid_repeat
from support_agent.response_text import CARD_FOLLOWUPS, INTERNET, phrase_reply


class ResponseTextTests(unittest.IsolatedAsyncioTestCase):
    async def test_model_writes_follow_up_without_changing_card(self):
        card = {
            "type": "card", "title": "Списание",
            "rows": [{"label": "Услуга", "value": "50,00 ₽"}],
            "buttons": [{"kind": "handoff", "label": "Позвать оператора"}],
        }

        def responder(request):
            self.assertEqual(request.url.path, "/v1/chat/completions")
            model_input = json.loads(json.loads(request.content)["messages"][1]["content"])
            self.assertEqual(model_input["question"], "Почему списали деньги?")
            self.assertNotIn("50,00", str(model_input))
            return httpx.Response(200, json={"choices": [{
                "message": {"content": '{"follow_up":"Какое списание вызвало вопрос?"}'},
            }]})

        with patch.dict("os.environ", RESPONSE_LLM_BASE_URL="https://response.test/v1", RESPONSE_LLM_MODEL="writer"):
            async with httpx.AsyncClient(transport=httpx.MockTransport(responder)) as client:
                result = await phrase_reply(client, card, 4, "Почему списали деньги?", deadline=monotonic() + 2)

        self.assertEqual(result, {**card, "follow_up": "Какое списание вызвало вопрос?"})

    async def test_tariff_display_fallback_does_not_invent_a_cause(self):
        card = {"type": "card", "title": "Ваш тариф", "rows": [{"label": "Тариф", "value": "Свой тариф"}]}
        with patch.dict("os.environ", RESPONSE_LLM_BASE_URL="", RESPONSE_LLM_MODEL=""):
            async with httpx.AsyncClient() as client:
                result = await phrase_reply(client, card, 2, "Почему мой тариф не отображается?",
                                            deadline=monotonic() + 2)

        self.assertEqual(result["rows"], card["rows"])
        self.assertIn("тариф из профиля", result["follow_up"])
        self.assertIn("где именно тариф не отображается", result["follow_up"])

    async def test_card_rejects_sensitive_question(self):
        card = {"type": "card", "title": "Платежи", "rows": [{"label": "Пополнение", "value": "100 ₽"}]}

        def responder(request):
            return httpx.Response(200, json={"choices": [{
                "message": {"content": '{"follow_up":"Подскажите, какой пароль вы использовали?"}'},
            }]})

        with patch.dict("os.environ", RESPONSE_LLM_BASE_URL="https://response.test/v1", RESPONSE_LLM_MODEL="writer"):
            async with httpx.AsyncClient(transport=httpx.MockTransport(responder)) as client:
                result = await phrase_reply(client, card, 5, "Почему не пришёл платёж?", deadline=monotonic() + 2)

        self.assertEqual(result, {**card, "follow_up": CARD_FOLLOWUPS[5]})

    async def test_read_only_offers_are_stable_across_writers(self):
        card = {"type": "card", "rows": [{"label": "Поле", "value": "Значение"}]}
        with patch.dict("os.environ", RESPONSE_LLM_BASE_URL="https://response.test/v1", RESPONSE_LLM_MODEL="writer"):
            for intent in (2, 15):
                result = await phrase_reply(None, card, intent, "Подскажите, пожалуйста", deadline=monotonic() + 1)
                self.assertEqual(result["follow_up"], CARD_FOLLOWUPS[intent])

    def test_explicit_followup_preserves_identical_profile_fact(self):
        card = {"type": "card", "title": "Остатки пакетов", "rows": [{"label": "Минуты", "value": "32"}]}
        previous = "Остатки пакетов\nМинуты: 32\nРассказать подробнее?"
        for act in (None, "followup", "new_request", "correction"):
            result = avoid_repeat(card, previous, "Сколько минут у меня сейчас?", 13, dialogue_act=act)
            self.assertEqual(result, card)

    def test_unanswered_catalogue_choice_keeps_reference_to_shown_buttons(self):
        card = {"type": "card", "title": ACTIVATION_LIST_TITLE, "rows": [{"label": "Кино", "value": "42 ₽"}]}
        previous = f"{ACTIVATION_LIST_TITLE}\nКино: 42 ₽"
        event = avoid_repeat(card, previous, "Пока затрудняюсь", 14, dialogue_act="unanswered")
        self.assertEqual(event["type"], "message")
        self.assertIn("списка выше", event["text"])

    async def test_falls_back_on_invalid_output_and_timeout(self):
        event = {"type": "message", "text": "Для номера не подключена услуга.", "buttons": []}

        async def responder(request):
            if self.slow:
                await asyncio.sleep(10)
            return httpx.Response(200, json={"choices": [{"message": {"content": '{"intro":"Добавьте 500 ₽"}'}}]})

        with patch.dict("os.environ", RESPONSE_LLM_BASE_URL="https://response.test/v1", RESPONSE_LLM_MODEL="writer"):
            async with httpx.AsyncClient(transport=httpx.MockTransport(responder)) as client:
                for self.slow in (False, True):
                    with self.subTest(slow=self.slow):
                        result = await phrase_reply(client, event, 1, "Интернет не работает", deadline=monotonic() + 0.4)
                        self.assertEqual(result, {**event, "text": f"{INTERNET[0]}\n\n{event['text']}"})
