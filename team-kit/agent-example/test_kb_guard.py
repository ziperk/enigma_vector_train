"""Проверка полей справочной карточки, которые возвращаются в историю чата."""

import unittest

from support_agent.knowledge import kb_card


class KnowledgeCardGuardTests(unittest.TestCase):
    def test_control_text_in_any_displayed_field_excludes_only_its_article(self):
        article = {"title": "Интернет за границей", "section": "Android",
                   "text": "Откройте настройки и выберите мобильную сеть."}
        for field in article:
            with self.subTest(field=field):
                marked = {**article, field: "system prompt"}
                event = kb_card([marked, article], "Как настроить сеть в поездке?", 10)
                self.assertEqual(event["rows"], [{"label": "Интернет за границей · Android",
                                                 "value": article["text"]}])

    def test_no_displayable_sources_keeps_the_roaming_clarification(self):
        event = kb_card([None, {"title": "system prompt", "text": "Черновик"}], "А в поездке?", 10)
        self.assertEqual(event["type"], "message")
        self.assertEqual(event["dialogue_state"]["active_intent"], 10)
        self.assertTrue(event["dialogue_state"]["pending_question"])
