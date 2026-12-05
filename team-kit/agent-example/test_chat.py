"""Проверка маршрутов временной блокировки и отказа от номера."""
import unittest
from unittest.mock import patch

from main import ChatIn, handle_jev


class ChatTests(unittest.IsolatedAsyncioTestCase):
    async def test_number_block_routes(self):
        cases = (
            ("Украли телефон, заблокируйте номер", "self", "message"),
            ("Нашла телефон, разблокируйте номер", "self", "message"),
            ("Как заблокировать номер? Он мне не нужен", "handoff", "handoff"),
        )
        for message, decision, event_type in cases:
            with self.subTest(message=message):
                route = {"topic": "motif", "intent_id": 6, "decision": decision}
                with patch("main.classify", return_value=route):
                    events = [event async for event in handle_jev(ChatIn(message=message))]
                self.assertEqual([event["type"] for event in events], ["status", event_type])
                if decision == "self":
                    self.assertIn("личный кабинет МОТИВ", events[-1]["text"])
                else:
                    self.assertEqual(events[-1]["question"], message)
