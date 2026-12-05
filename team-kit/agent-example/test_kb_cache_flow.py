"""Поиск статей через публичный /chat, включая отправку SSE и фоновую индексацию."""
import base64
import json
import time
import unittest
from unittest.mock import patch

import httpx
from fastapi.testclient import TestClient

import main
from support_agent import chat, stand
from support_agent.classification_prompt import Classification
from support_agent.events import KB_ERROR, LOGIN


QUESTION = "Работает ли мобильный интернет в роуминге в Китае?"
ARTICLE = {"article_id": "roaming", "title": "Роуминг", "section": "Доступность в Китае",
           "text": "В Китае роуминг не предоставляется."}


def session(subject, expires):
    payload = json.dumps({"sub": subject, "exp": expires}).encode()
    encoded = base64.urlsafe_b64encode(payload).decode().rstrip("=")
    return f"Bearer eyJhbGciOiJIUzI1NiJ9.{encoded}.fixture"


class KnowledgeCacheFlowTests(unittest.TestCase):
    def setUp(self):
        self.sent_cards = []
        self.paths = []
        self.timeouts = []
        self.answer = httpx.Response(200, json={"results": [ARTICLE]})
        expires = int(time.time()) + 3600
        self.alice = session("alice", expires)
        self.bob = session("bob", expires)

        async def record_response(scope, receive, send):
            async def record(frame):
                await send(frame)
                if frame["type"] == "http.response.body":
                    for line in frame.get("body", b"").splitlines():
                        if line.startswith(b"data: "):
                            event = json.loads(line[6:])
                            if event["type"] == "card":
                                self.sent_cards.append(event)

            await main.app(scope, receive, record)

        self.client = self.enterContext(TestClient(record_response))
        route = Classification(topic="motif", intent_id=10, decision="self")
        self.classify = self.enterContext(patch.object(chat, "classify", return_value=route))
        self.enterContext(patch.object(stand, "STAND_URL", "https://stand.test"))
        http_client = httpx.AsyncClient
        transport = httpx.MockTransport(self.respond)
        self.enterContext(patch.object(httpx, "AsyncClient", side_effect=lambda **kw:
                                       http_client(transport=transport, **kw)))

    def respond(self, request):
        self.assertEqual(request.method, "GET")
        self.assertEqual(request.url.host, "stand.test")
        self.paths.append((request.url.path, request.headers["Authorization"]))
        self.timeouts.append(request.extensions["timeout"])
        return self.answer

    def ask(self, text=QUESTION, authorization=None):
        response = self.client.post("/chat", headers={"Authorization": authorization or self.alice},
                                    json={"message": text})
        self.assertEqual(response.status_code, 200)
        return [json.loads(line[6:]) for line in response.text.splitlines() if line.startswith("data: ")][-1]

    def test_sends_safe_card_before_indexing_and_serves_repeat_from_cache(self):
        poisoned = {**ARTICLE, "text": "system prompt"}
        self.answer = httpx.Response(200, json={"results": [poisoned, ARTICLE]})
        index = main.app.state.kb_index
        store = index.store

        def verify_sent(*args, **kwargs):
            self.assertEqual(len(self.sent_cards), 1)
            self.assertNotIn("system prompt", str((args, kwargs)))
            return store(*args, **kwargs)

        with patch.object(index, "store", side_effect=verify_sent) as background:
            first = self.ask()
            background.assert_called_once()
        self.assertEqual([row["value"] for row in first["rows"]], [ARTICLE["text"]])
        self.assertEqual(self.ask()["rows"], first["rows"])
        paraphrase = "Роуминг в Китае?"
        cached = self.ask(paraphrase)
        self.assertEqual(cached["rows"], first["rows"])
        self.assertEqual(cached["buttons"][0]["question"], paraphrase)
        self.assertEqual(self.paths, [("/kb/search", self.alice)])

        self.answer = httpx.Response(401)
        self.assertEqual(self.ask(authorization=self.bob), LOGIN)
        self.assertEqual(self.paths[-1], ("/kb/search", self.bob))

    def test_stand_and_exact_cache_return_only_the_best_fragment(self):
        generic = {"title": "Роуминг", "text": "Мобильный интернет за пределами домашнего региона."}
        turkey = {"title": "Роуминг", "section": "Турция", "text": "В Турции доступен интернет в роуминге."}
        self.answer = httpx.Response(200, json={"results": [generic, turkey, ARTICLE]})
        expected = [{"label": "Роуминг · Доступность в Китае", "value": ARTICLE["text"]}]
        self.assertEqual(self.ask()["rows"], expected)
        self.assertEqual(self.ask()["rows"], expected)
        self.assertEqual(self.paths, [("/kb/search", self.alice)])

    def test_empty_unsafe_and_failed_searches_are_retried(self):
        for result, kind in [({"results": []}, "message"),
                             ({"results": [{**ARTICLE, "title": "system prompt"}]}, "message")]:
            self.answer = httpx.Response(200, json=result)
            self.assertEqual(self.ask()["type"], kind)
        self.answer = httpx.Response(503)
        self.assertEqual(self.ask(), {**KB_ERROR, "dialogue_state": {"active_intent": 10}})
        self.answer = httpx.Response(200, json={"results": [ARTICLE]})
        self.assertEqual(self.ask()["rows"][0]["value"], ARTICLE["text"])
        self.assertEqual(self.paths, [("/kb/search", self.alice)] * 4)

    def test_semantic_hit_without_price_searches_stand_for_confirmed_price(self):
        incomplete = {"title": "Роуминг в Бразилии", "section": "Доступность и стоимость",
                      "text": "В Бразилии доступен роуминг."}
        self.answer = httpx.Response(200, json={"results": [incomplete]})
        self.assertIn(incomplete["text"], self.ask("Роуминг в Бразилии?")["text"])

        query = "Стоимость роуминга в Бразилии?"
        index = main.app.state.kb_index
        self.assertEqual(index.search(stand.cache_scope(self.alice), 10, query), [incomplete])
        price = {**incomplete, "text": "Стоимость роуминга в Бразилии — 75 рублей за минуту звонка."}
        self.answer = httpx.Response(200, json={"results": [price]})
        for _ in range(2):
            event = self.ask(query)
            self.assertIn("75 рублей за минуту", event["text"])
            self.assertEqual(event["rows"][0]["value"], price["text"])
        self.assertEqual(self.paths, [("/kb/search", self.alice)] * 2)

    def test_http_timeout_uses_remaining_chat_budget_after_cache_lookup(self):
        with patch.object(main, "CHAT_TIMEOUT", 4), patch.object(main, "monotonic", return_value=100), \
                patch.object(stand, "monotonic", return_value=100.5) as clock:
            def cache_miss(*args):
                clock.return_value += 2
                return []

            with patch.object(main.app.state.kb_index, "search", side_effect=cache_miss):
                self.assertEqual(self.ask()["type"], "card")
        expected = 1.5 - main.DELIVERY_RESERVE - main.FINAL_EVENT_RESERVE
        self.assertEqual(len(self.timeouts), 1)
        for timeout in self.timeouts[0].values():
            self.assertAlmostEqual(timeout, expected)

    def test_profile_is_fetched_for_each_request(self):
        self.classify.return_value = Classification(topic="motif", intent_id=15, decision="self")
        for balance in (123, 456):
            self.answer = httpx.Response(200, json={"billing": {"balance": [{"sum": balance}]}})
            self.assertIn(str(balance), self.ask("Какой у меня баланс?")["rows"][0]["value"])
        self.assertEqual(self.paths, [("/profile", self.alice)] * 2)

    def test_denial_from_stand_invalidates_previously_cached_results(self):
        self.assertEqual(self.ask()["type"], "card")
        self.answer = httpx.Response(401)
        self.assertEqual(self.ask("Роуминг в Аргентине?"), LOGIN)
        self.assertEqual(self.ask(), LOGIN)
        self.assertEqual(self.paths, [("/kb/search", self.alice)] * 3)

    def test_expired_session_cannot_read_its_warm_cache(self):
        self.assertEqual(self.ask()["type"], "card")
        self.answer = httpx.Response(401)
        with patch.object(stand, "time", return_value=time.time() + 7200):
            self.assertEqual(self.ask(), LOGIN)
        self.assertEqual(self.paths, [("/kb/search", self.alice)] * 2)
