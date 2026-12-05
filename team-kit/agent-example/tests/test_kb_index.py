"""Проверки повторного поиска по локальным векторам базы знаний."""

import unittest
from unittest.mock import patch

from support_agent.knowledge.index import KnowledgeIndex


class KnowledgeIndexTests(unittest.TestCase):
    def setUp(self):
        self.index = KnowledgeIndex()
        self.china = {"article_id": "a", "title": "Роуминг", "section": "Проверка перед поездкой",
                      "text": "В Китае роуминг не предоставляется."}
        self.turkey = {"article_id": "b", "title": "Роуминг", "section": "Турция",
                       "text": "В Турции доступен мобильный интернет."}
        self.query = "Расскажите о связи за границей"
        self.index.store("session-a", 10, self.query, [self.turkey, self.china])

    def test_exact_repeats_keep_source_order_and_cannot_mutate_index(self):
        hit = self.index.search("session-a", 10, self.query.upper())
        self.assertEqual(hit, [self.turkey, self.china])
        hit[0]["text"] = "Изменено"
        self.assertEqual(self.index.search("session-a", 10, self.query)[0], self.turkey)

    def test_search_retrieves_relevant_fragment_for_new_question(self):
        self.assertEqual(self.index.search("session-a", 10, "Какие условия роуминга в Китае?"), [self.china])
        self.assertEqual(self.index.search("session-a", 10, "Инет в Турции"), [self.turkey])
        for question in ("Роуминг в Египте", "Стоимость роуминга в Китае", "Роуминг вне Китая",
                         "Роуминг не в Китае", "Роуминг в Китае или Турции", "Интернет в роуминге"):
            with self.subTest(question=question):
                self.assertEqual(self.index.search("session-a", 10, question), [])

    def test_keys_isolate_sessions_topics_and_redacted_questions(self):
        for question in (self.query, "Роуминг в Китае"):
            self.assertEqual(self.index.search("session-b", 10, question), [])
            self.assertEqual(self.index.search("session-a", 8, question), [])
        self.index.store("session-a", 10, "Тариф [скрыто]", [self.turkey])
        self.assertEqual(self.index.search("session-a", 10, "Тариф [скрыто]"), [])

    def test_eviction_and_expiration_apply_even_to_exact_queries(self):
        index = KnowledgeIndex(capacity=1, ttl=20)
        with patch("support_agent.knowledge.index.monotonic", return_value=100):
            index.store("old", 10, self.query, [self.china])
            index.store("new", 10, self.query, [self.turkey])
            self.assertEqual(index.search("old", 10, self.query), [])
        with patch("support_agent.knowledge.index.monotonic", return_value=119):
            self.assertEqual(index.search("new", 10, self.query), [self.turkey])
        with patch("support_agent.knowledge.index.monotonic", return_value=120):
            self.assertEqual(index.search("new", 10, self.query), [])

    def test_invalidate_removes_only_the_revoked_session(self):
        self.index.store("session-b", 10, self.query, [self.turkey])
        self.index.invalidate("session-a")
        for question in (self.query, "Роуминг в Китае"):
            self.assertEqual(self.index.search("session-a", 10, question), [])
        self.assertEqual(self.index.search("session-b", 10, self.query), [self.turkey])
