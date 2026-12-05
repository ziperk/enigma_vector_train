import unittest

from support_agent.responses.events import ACTIVATION_LIST_TITLE, avoid_repeat
from support_agent.responses.text import CARD_FOLLOWUPS, prepare_card


class ResponsePlanTests(unittest.TestCase):
    def test_tariff_display_does_not_invent_a_cause(self):
        card = {"type": "card", "title": "Ваш тариф", "rows": [{"label": "Тариф", "value": "Свой тариф"}]}
        result = prepare_card(card, 2, "Почему мой тариф не отображается?")
        self.assertEqual(result["rows"], card["rows"])
        self.assertIn("тариф из профиля", result["follow_up"])
        self.assertIn("где именно тариф не отображается", result["follow_up"])

    def test_card_keeps_the_semantic_offer_and_authoritative_fact(self):
        card = {"type": "card", "rows": [{"label": "Баланс", "value": "123,45 ₽"}]}
        result = prepare_card(card, 15, "Сколько денег на счету?")
        self.assertEqual(result["follow_up"], CARD_FOLLOWUPS[15])
        self.assertIn("123,45 ₽", result["text"])
        self.assertEqual(result["rows"], card["rows"])
        self.assertNotIn("text", card)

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
