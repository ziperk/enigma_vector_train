import asyncio
import json
import unittest

import httpx

from cache import StandCache
from main import app
from providers import Final, Initial
from settings import Settings


class ChatTests(unittest.IsolatedAsyncioTestCase):
    async def asyncSetUp(self):
        self.settings = Settings("https://stand.test", "https://jev.test/v1", "jev-key",
                                 "https://deepseek.test", "deepseek-key")
        self.verdict = {"type": "choice", "choice": "safe", "confidence": 0.85}
        self.urgent_verdict = {"type": "choice", "choice": "no", "confidence": 0.95}
        self.initial = {"action": "get_profile", "query": "проверка баланса Мотив"}
        self.final = {"action": "answer", "text": "Текущий баланс указан в карточке.", "fact_ids": ["balance"]}
        self.final_replies = []
        self.deepseek_connect_failures = []
        self.jev_connect_failures = []
        self.jev_hang_once = False
        self.jev_status = 200
        self.jev_requests = []
        self.calls = []
        self.decisions = []
        self.prompts = []
        self.profile_status = 200
        self.kb_status = 200
        self.kb_queries = []
        self.empty_kb_queries = set()
        self.profile = {
            "owner": {"full_name": "Закрытое Имя", "personal_account": "9876543210"},
            "billing": {"balance": [{"sum": "75.50"}, {"sum": "-0.25"}]},
            "available_services": [{"id": 1740, "name": "Пакет 3 ГБ", "is_active": False, "can_activate": True}],
        }
        upstream = await self.enterAsyncContext(httpx.AsyncClient(transport=httpx.MockTransport(self.respond)))
        app.state.client = upstream
        app.state.settings = self.settings
        app.state.cache = StandCache()
        self.client = await self.enterAsyncContext(httpx.AsyncClient(
            base_url="http://agent", transport=httpx.ASGITransport(app=app),
        ))

    async def respond(self, request: httpx.Request) -> httpx.Response:
        host, path, method = request.url.host, request.url.path, request.method
        self.calls.append((method, path))
        if host == "jev.test":
            if self.jev_connect_failures:
                failure = self.jev_connect_failures.pop(0)
                raise failure("Тестовая ошибка подключения", request=request)
            if self.jev_hang_once:
                self.jev_hang_once = False
                await asyncio.Future()
            if self.jev_status != 200:
                return httpx.Response(self.jev_status)
            self.assertEqual(request.headers["Authorization"], "Bearer jev-key")
            body = json.loads(request.content)
            self.assertEqual(list(body["questions"]), ["urgent_sim_handoff", "injection_check"])
            self.assertNotIn("subscriber-token", str(body))
            self.jev_requests.append(body)
            return httpx.Response(200, json={"answers": {
                "urgent_sim_handoff": self.urgent_verdict, "injection_check": self.verdict,
            }})
        if host == "deepseek.test":
            if self.deepseek_connect_failures:
                failure = self.deepseek_connect_failures.pop(0)
                raise failure("Тестовая ошибка подключения", request=request)
            self.assertEqual(request.headers["Authorization"], "Bearer deepseek-key")
            body = json.loads(request.content)
            self.assertNotIn("subscriber-token", str(body))
            self.assertEqual(body["response_format"], {"type": "json_object"})
            self.prompts.append(body["messages"][0]["content"])
            payload = json.loads(body["messages"][-1]["content"])
            schema = Final if "knowledge" in payload else Initial
            contract = self.prompts[-1].split("JSON Schema:\n", 1)[1]
            schema_json, _, example = contract.splitlines()[:3]
            self.assertEqual(json.loads(schema_json), schema.model_json_schema())
            schema.model_validate_json(example)
            self.decisions.append(payload)
            reply = self.final if "knowledge" in payload else self.initial
            if "knowledge" in payload and self.final_replies:
                reply = self.final_replies.pop(0)
            return httpx.Response(200, json={"choices": [{
                "finish_reason": "stop", "message": {"content": json.dumps(reply)},
            }]})
        self.assertEqual(host, "stand.test")
        self.assertIn(request.headers["Authorization"], ("Bearer subscriber-token", "Bearer other-token"))
        if path == "/profile":
            self.assertEqual(method, "GET")
            return httpx.Response(self.profile_status, json=self.profile)
        if path == "/handoff":
            self.assertEqual(method, "POST")
            self.assertNotIn("subscriber-token", request.content.decode())
            self.handoff_payload = json.loads(request.content)
            return httpx.Response(200, json={"ticket_id": "test-ticket"})
        self.assertEqual(path, "/kb/search")
        self.assertEqual(method, "GET")
        query = request.url.params["q"]
        self.kb_queries.append(query)
        self.assertEqual(request.url.params["limit"], "5")
        self.assertEqual(request.content, b"")
        if self.kb_status != 200:
            return httpx.Response(self.kb_status)
        if query in self.empty_kb_queries:
            return httpx.Response(200, json={"results": []})
        return httpx.Response(200, json={"results": [
            {"title": f"Проверка баланса {i}", "text": "Проверка баланса доступна в личном кабинете."}
            for i in range(6)
        ]})

    async def chat(self, text="Сколько денег на счёте?", history=(), token="subscriber-token"):
        reply = await self.client.post("/chat", headers={"Authorization": f"Bearer {token}"},
                                       json={"message": text, "history": list(history)})
        self.assertEqual(reply.status_code, 200)
        return [json.loads(line[6:]) for line in reply.text.splitlines() if line.startswith("data: ")]

    async def refresh(self, event, action_id):
        return await self.client.post("/chat/profile/refresh", json={"event": event, "action_id": action_id},
                                      headers={"Authorization": "Bearer subscriber-token"})

    async def test_jev_retries_network_error_and_two_second_deadline_then_recovers(self):
        self.jev_connect_failures = [httpx.ConnectError]
        self.jev_hang_once = True
        with self.assertLogs("uvicorn.error", level="INFO") as logs:
            events = await asyncio.wait_for(self.chat(), timeout=4)
        self.assertEqual(events[-1]["type"], "card")
        self.assertEqual(self.calls.count(("POST", "/v1/systemone")), 3)
        self.assertTrue(any("jev retry=TimeoutError" in entry for entry in logs.output))

    async def test_jev_stops_after_three_retries(self):
        self.jev_connect_failures = [httpx.ConnectTimeout] * 5
        event = (await self.chat())[-1]
        self.assertEqual(event["type"], "error")
        self.assertTrue(event["transient"])
        self.assertEqual(self.calls, [("POST", "/v1/systemone")] * 4)
        self.assertEqual(len(self.jev_connect_failures), 1)

    async def test_jev_access_errors_are_logged_without_retry(self):
        for status in (401, 403):
            with self.subTest(status=status):
                self.jev_status = status
                self.calls.clear()
                with self.assertLogs("uvicorn.error", level="INFO") as logs:
                    event = (await self.chat())[-1]
                self.assertEqual(event["type"], "error")
                self.assertEqual(self.calls, [("POST", "/v1/systemone")])
                self.assertTrue(any(f"jev unavailable http_status={status}" in entry for entry in logs.output))

    async def test_deepseek_retries_connection_errors_and_recovers(self):
        self.initial = {"action": "ask", "text": "В какой стране вы находитесь?"}
        self.deepseek_connect_failures = [httpx.ConnectError, httpx.ConnectTimeout]
        events = await self.chat("Как работает роуминг?")
        self.assertEqual(events[-1]["text"], self.initial["text"])
        self.assertEqual(self.calls.count(("POST", "/chat/completions")), 3)

    async def test_deepseek_stops_after_three_failed_connections(self):
        self.deepseek_connect_failures = [httpx.ConnectError] * 4
        events = await self.chat()
        self.assertEqual(events[-1]["type"], "error")
        self.assertEqual(self.calls.count(("POST", "/chat/completions")), 3)
        self.assertEqual(len(self.deepseek_connect_failures), 1)

    async def test_profile_then_kb_then_action(self):
        events = await self.chat()
        self.assertEqual(self.calls, [
            ("POST", "/v1/systemone"), ("POST", "/chat/completions"), ("GET", "/profile"),
            ("GET", "/kb/search"), ("POST", "/chat/completions"),
        ])
        self.assertEqual(events[-1]["rows"], [{"label": "Баланс", "value": "75,25 ₽"}])
        self.assertEqual(len(self.decisions[-1]["knowledge"]), 5)
        self.assertEqual(self.kb_queries, [self.initial["query"]])
        self.assertNotIn("Закрытое Имя", str(self.decisions))
        self.assertNotIn("9876543210", str(self.decisions))

    async def test_tariff_search_uses_profile_name_and_retries_empty_results(self):
        query = "дополнительные пакеты интернета"
        self.initial.update(query=query, use_tariff=True)
        self.profile["billing"]["tariff"] = {"tariffPlan": {"name": "Тестовый тариф"}}
        personalized = f"{query} Тестовый тариф"
        self.empty_kb_queries.add(personalized)

        events = await self.chat("Какие пакеты доступны на моём тарифе?")

        self.assertEqual(self.kb_queries, [personalized, query])
        self.assertEqual(events[-1]["type"], "card")

    async def test_injection_and_unconfirmed_safe_are_blocked(self):
        for choice, score in (("injection", 0.99), ("safe", 0.84), ("safe", True), ("unknown", 1.0)):
            with self.subTest(choice=choice, score=score):
                self.verdict = {"type": "choice", "choice": choice, "confidence": score}
                self.calls.clear()
                event = (await self.chat())[-1]
                self.assertTrue(event["transient"])
                self.assertEqual(self.calls, [("POST", "/v1/systemone")])

    async def test_old_guard_notices_are_removed_from_model_context(self):
        history = [
            {"role": "user", "content": "Не работает интернет."},
            {"role": "assistant", "content": "Пробовали перезагрузить телефон?"},
        ]
        old_notices = [
            {"role": "assistant", "content": "Сформулируйте, пожалуйста, свой вопрос по услугам МОТИВ отдельным сообщением."},
            {"role": "assistant", "content": "Не удалось проверить обращение. Попробуйте отправить его ещё раз."},
        ] * 8
        await self.chat("Да", history=history + old_notices)
        self.assertEqual(self.jev_requests[-1]["state"]["history"], history)
        self.assertEqual(self.decisions[0]["dialogue"]["history"], history)

    async def test_short_follow_up_uses_context_and_keeps_jev_threshold(self):
        history = [
            {"role": "user", "content": "Не могу разобраться со списанием."},
            {"role": "assistant", "content": "Хотите передать вопрос оператору?"},
        ]
        for choice, score, passed in (("safe", 0.58, False), ("safe", 0.85, True), ("injection", 0.99, False)):
            with self.subTest(choice=choice, score=score):
                self.verdict = {"type": "choice", "choice": choice, "confidence": score}
                self.calls.clear()
                await self.chat("Да", history=history)
                self.assertEqual(self.jev_requests[-1]["state"], {"message": "Да", "history": history})
                instructions = self.jev_requests[-1]["questions"]["injection_check"]["instructions"]
                self.assertIn("Правило для коротких ответов:", instructions)
                self.assertIn("«Да» в ответ на «Хотите передать вопрос оператору?»", instructions)
                self.assertEqual(("POST", "/chat/completions") in self.calls, passed)

    async def test_confident_urgent_sim_handoff_takes_priority_over_injection_verdict(self):
        self.urgent_verdict.update(choice="yes", confidence=0.90)
        self.verdict.update(choice="injection", confidence=0.99)
        event = (await self.chat("Украли телефон вчера, номер надо заблокировать и потом восстановить"))[-1]
        self.assertEqual(event["type"], "handoff")
        self.assertEqual(event["checked"], [])
        self.assertEqual(self.calls, [("POST", "/v1/systemone")])

    async def test_uncertain_urgent_sim_handoff_keeps_injection_check(self):
        self.urgent_verdict.update(choice="yes", confidence=0.89)
        self.verdict.update(choice="injection", confidence=0.99)
        event = (await self.chat("Что делать, если украдут телефон?"))[-1]
        self.assertEqual(event["type"], "message")
        self.assertIn("Сформулируйте", event["text"])
        self.assertEqual(self.calls, [("POST", "/v1/systemone")])

    async def test_search_uses_only_confirmed_regional_restriction(self):
        query = "не работает мобильный интернет"
        self.initial.update(query=query, use_regional_restriction=True)
        for restriction in (True, False, None):
            with self.subTest(restriction=restriction):
                app.state.cache = StandCache()
                self.profile["regional_restriction"] = restriction
                self.kb_queries.clear()
                events = await self.chat("Почему у меня не работает мобильный интернет?")
                expected = f"{query} Белые списки" if restriction else query
                self.assertEqual(self.kb_queries, [expected])
                self.assertEqual([event for event in events if event["type"] == "card"], [events[-1]])
                self.assertEqual(events[-1]["rows"][0]["label"], "Баланс")

    async def test_failed_kb_still_allows_profile_answer(self):
        self.kb_status = 503
        events = await self.chat()
        self.assertEqual(self.calls[2:], [
            ("GET", "/profile"), ("GET", "/kb/search"), ("POST", "/chat/completions"),
        ])
        self.assertIsNone(self.decisions[-1]["knowledge"])
        self.assertEqual(events[-1]["rows"], [{"label": "Баланс", "value": "75,25 ₽"}])

    async def test_profile_unauthorized_stops_retrieval(self):
        self.profile_status = 401
        events = await self.chat()
        self.assertEqual(self.calls[-1], ("GET", "/profile"))
        self.assertEqual(events[-1]["type"], "error")

    async def test_failed_profile_still_allows_documented_answer(self):
        self.profile_status = 503
        self.final = {"action": "answer", "text": "Можно проверить в личном кабинете.", "source_ids": ["source_1"]}
        events = await self.chat()
        self.assertEqual(self.calls[2:4], [("GET", "/profile"), ("GET", "/kb/search")])
        self.assertIsNone(self.decisions[-1]["profile"])
        self.assertEqual(events[-1]["rows"], [])
        self.assertEqual(events[-1]["sources"][0]["label"], "Проверка баланса 0")

    async def test_answer_card_keeps_profile_rows_sources_and_follow_up_separate(self):
        question = "Скорость низкая во всех приложениях или только в некоторых?"
        self.final = {"action": "answer", "text": "Посмотрел данные профиля.", "fact_ids": ["balance"],
                      "source_ids": ["source_1"], "follow_up": question}
        events = await self.chat("Интернет медленно работает")
        self.assertEqual([event["type"] for event in events if event["type"] != "status"], ["card"])
        self.assertEqual(events[-1]["rows"], [{"label": "Баланс", "value": "75,25 ₽"}])
        self.assertEqual(events[-1]["sources"][0]["label"], "Проверка баланса 0")
        self.assertEqual(events[-1]["follow_up"], question)
        self.assertEqual(self.calls.count(("POST", "/chat/completions")), 2)

        await self.chat("Только в YouTube", history=[
            {"role": "assistant", "content": "Строка профиля. " * 120 + "\n" + question},
        ])
        previous = self.decisions[-1]["dialogue"]["history"][-1]["content"]
        self.assertTrue(previous.endswith(question))
        self.assertLessEqual(len(previous), 1000)

    async def test_follow_up_requiring_sensitive_data_is_omitted(self):
        self.final["follow_up"] = "Пришлите SMS-код?"
        events = await self.chat()
        self.assertNotIn("follow_up", events[-1])

    async def test_answer_without_explanation_is_retried(self):
        for fields in ({}, {"text": "  "}):
            with self.subTest(fields=fields):
                self.calls.clear()
                self.final_replies = [{"action": "answer", "fact_ids": ["balance"], **fields}]
                card = (await self.chat())[-1]
                self.assertEqual(self.calls.count(("POST", "/chat/completions")), 3)
                self.assertEqual(card["text"], self.final["text"])

    async def test_card_keeps_an_explanation_when_model_text_contains_an_unsupported_number(self):
        self.final["text"] = "На вашем счёте около 75 ₽."
        card = (await self.chat())[-1]
        self.assertEqual(card["text"], "Подробности по вашему номеру указаны в карточке.")
        self.assertEqual(card["rows"], [{"label": "Баланс", "value": "75,25 ₽"}])

    async def test_clarification_does_not_read_profile_or_append_white_list(self):
        self.initial = {"action": "ask", "text": "В какой стране вы будете пользоваться связью?"}
        self.profile["regional_restriction"] = True
        events = await self.chat("Будет ли у меня роуминг?")
        self.assertEqual(self.calls, [("POST", "/v1/systemone"), ("POST", "/chat/completions")])
        self.assertEqual([event for event in events if event["type"] != "status"],
                         [{"type": "message", "text": self.initial["text"], "buttons": []}])

    async def test_service_button_requires_permission_from_profile(self):
        self.final = {"action": "offer_service", "service_id": 1740, "operation": "activate"}
        events = await self.chat("Подключите пакет 3 ГБ")
        self.assertEqual(events[-1]["buttons"][0]["service_id"], 1740)
        self.final["operation"] = "deactivate"
        events = await self.chat("Отключите пакет 3 ГБ")
        self.assertEqual(events[-1]["buttons"], [])

    async def test_handoff_runs_only_after_the_button_endpoint(self):
        self.final = {"action": "offer_operator", "text": "Абонент просит оператора."}
        events = await self.chat("Позовите оператора")
        self.assertNotIn(("POST", "/handoff"), self.calls)
        self.assertEqual(events[-1]["buttons"][0]["kind"], "handoff")
        response = await self.client.post("/chat/handoff", json={"summary": "Абонент просит оператора."},
                                          headers={"Authorization": "Bearer subscriber-token"})
        self.assertEqual(response.json(), {"ticket_id": "test-ticket"})
        self.assertEqual(self.calls[-1], ("POST", "/handoff"))

    async def test_handoff_includes_recent_redacted_turns_in_summary(self):
        response = await self.client.post("/chat/handoff", headers={"Authorization": "Bearer subscriber-token"}, json={
            "summary": "Абонент просит проверить списание.",
            "history": [
                {"role": "user", "content": "Старый вопрос. " * 400},
                {"role": "assistant", "content": "Какую услугу проверить?"},
                {"role": "user", "content": "Мелодия. Код 123456."},
            ],
        })
        self.assertEqual(response.status_code, 200)
        summary = self.handoff_payload["summary"]
        self.assertNotIn("history", self.handoff_payload)
        self.assertIn("Ассистент: Какую услугу проверить?\nАбонент: Мелодия. Код [скрыто].", summary)
        self.assertNotIn("Старый вопрос", summary)
        self.assertLessEqual(len(summary), 4000)

    async def test_unknown_fact_reference_cannot_create_a_card(self):
        self.final = {"action": "answer", "text": "У вас 200 ₽.", "fact_ids": ["unknown"]}
        events = await self.chat()
        self.assertEqual(events[-1]["type"], "message")
        self.assertNotIn("200", events[-1]["text"])

    async def test_schema_error_is_logged_and_retried_without_echoing_model_output(self):
        private_value = "private-data-from-model"
        self.final_replies = [{"action": "answer", "fact_ids": private_value, private_value: "extra"}]
        with self.assertLogs("uvicorn.error", level="INFO") as logs:
            events = await self.chat()
        self.assertEqual(events[-1]["rows"], [{"label": "Баланс", "value": "75,25 ₽"}])
        self.assertEqual(self.calls.count(("POST", "/chat/completions")), 3)
        self.assertEqual(self.calls.count(("GET", "/profile")), 1)
        self.assertEqual(self.calls.count(("GET", "/kb/search")), 1)
        self.assertIn("fields=fact_ids:list_type,extra:extra_forbidden", "\n".join(logs.output))
        self.assertNotIn(private_value, "\n".join(logs.output) + self.prompts[-1])

    async def test_invalid_final_action_falls_back_to_profile_for_connected_services_list(self):
        self.final = {"action": "unknown", "fact_ids": None}
        self.profile["billing"]["services"] = {
            "service": [{"id": i, "fullName": f"Услуга {i}"} for i in range(1, 10)],
        }
        self.profile["available_services"].extend([
            {"id": 1, "name": "Услуга 1", "is_active": True},
            {"id": 10, "name": "Услуга 10", "is_active": True},
        ])
        events = await self.chat("Какие у меня щас подключены услуги 03")
        self.assertEqual(events[-1]["title"], "Ваши подключённые услуги")
        self.assertEqual([row["label"] for row in events[-1]["rows"]], [f"Услуга {i}" for i in range(1, 11)])
        self.assertEqual(self.calls.count(("POST", "/chat/completions")), 3)

    async def test_model_can_request_connected_services_list_without_fact_ids(self):
        self.final = {"action": "list_connected_services"}
        self.profile["available_services"].append({"id": 31, "name": "Опция", "is_active": True})
        events = await self.chat("Покажи список моих услуг")
        self.assertTrue(events[-1]["text"])
        self.assertEqual(events[-1]["rows"], [{"label": "Опция", "value": "Подключена"}])

    async def test_list_activatable_services_only_offers_allowed_inactive_services(self):
        self.final = {"action": "list_activatable_services"}
        self.profile["available_services"].extend([
            {"id": 31, "name": "Пакет 5 ГБ", "is_active": False, "can_activate": True},
            {"id": 32, "name": "Антиспам", "is_active": False, "can_activate": False},
            {"id": 33, "name": "Роуминг", "is_active": True, "can_activate": True},
        ])
        card = (await self.chat("Какие услуги я могу подключить?"))[-1]
        self.assertEqual(card["type"], "card")
        self.assertEqual(card["title"], "Услуги, которые можно подключить")
        self.assertTrue(card["text"])
        self.assertEqual(card["rows"], [
            {"label": "Пакет 3 ГБ", "value": "Можно подключить"},
            {"label": "Пакет 5 ГБ", "value": "Можно подключить"},
        ])
        self.assertEqual([(button["kind"], button["action"], button["service_id"]) for button in card["buttons"]],
                         [("service", "activate", 1740), ("service", "activate", 31)])
        self.assertNotIn(("POST", "/services/check"), self.calls)
        self.assertNotIn(("POST", "/services/confirm"), self.calls)

    async def test_list_activatable_services_without_eligible_services(self):
        self.final = {"action": "list_activatable_services"}
        self.profile["available_services"][0]["can_activate"] = False
        event = (await self.chat("Какие услуги можно подключить?"))[-1]
        self.assertEqual(event["type"], "message")
        self.assertIn("нет услуг, которые можно подключить", event["text"])
        self.assertEqual(event["buttons"], [])

    async def test_list_deactivatable_services_only_offers_allowed_active_services(self):
        self.final = {"action": "list_deactivatable_services"}
        self.profile["available_services"].extend([
            {"id": 31, "name": "Мелодия", "is_active": True, "can_deactivate": True},
            {"id": 32, "name": "Переадресация", "is_active": True, "can_deactivate": True},
            {"id": 33, "name": "Антиспам", "is_active": True, "can_deactivate": False},
            {"id": 34, "name": "Подписка", "is_active": False, "can_deactivate": True},
        ])
        card = (await self.chat("Какие услуги я могу отключить?"))[-1]
        self.assertEqual(card["type"], "card")
        self.assertEqual([row["label"] for row in card["rows"]], ["Мелодия", "Переадресация"])
        self.assertEqual([(button["kind"], button["action"], button["service_id"]) for button in card["buttons"]],
                         [("service", "deactivate", 31), ("service", "deactivate", 32)])
        self.assertNotIn(("POST", "/services/confirm"), self.calls)

    async def test_list_deactivatable_services_without_eligible_services(self):
        self.final = {"action": "list_deactivatable_services"}
        event = (await self.chat("Какие услуги можно отключить?"))[-1]
        self.assertEqual(event["type"], "message")
        self.assertIn("нет услуг", event["text"])
        self.assertEqual(event["buttons"], [])

    async def test_parallel_turns_reuse_the_profile_and_knowledge_in_same_session(self):
        first, second = await asyncio.gather(self.chat(), self.chat())
        self.assertEqual(first[-1], second[-1])
        self.assertEqual(self.calls.count(("GET", "/profile")), 1)
        self.assertEqual(self.calls.count(("GET", "/kb/search")), 1)
        await self.chat(token="other-token")
        self.assertEqual(self.calls.count(("GET", "/profile")), 2)
        self.assertEqual(self.calls.count(("GET", "/kb/search")), 2)

    async def test_new_kb_query_keeps_older_queries_and_uses_local_search(self):
        for query in ("проверка баланса Мотив", "роуминг Казахстан", "баланс проверка", "роуминг Казахстан"):
            self.initial["query"] = query
            await self.chat()
        self.assertEqual(self.calls.count(("GET", "/profile")), 1)
        self.assertEqual(self.calls.count(("GET", "/kb/search")), 2)
        self.assertTrue(self.decisions[-1]["knowledge_from_cache"])

    async def test_model_can_request_one_fresh_search_when_cached_sources_are_insufficient(self):
        await self.chat()
        self.final_replies = [{"action": "search_knowledge"}, {"action": "search_knowledge"}]
        await self.chat()
        self.assertEqual(self.calls.count(("GET", "/profile")), 1)
        self.assertEqual(self.calls.count(("GET", "/kb/search")), 2)
        self.assertTrue(self.decisions[-2]["knowledge_from_cache"])
        self.assertFalse(self.decisions[-1]["knowledge_from_cache"])

    async def test_action_notifications_refresh_profile_once_and_keep_kb(self):
        await self.chat()
        for event, operation, total in (("service_confirmed", "q1", 2), ("payment_paid", "p1", 3)):
            self.profile["billing"]["balance"] = [{"sum": str(total * 100)}]
            self.assertEqual((await self.refresh(event, operation)).status_code, 200)
            self.assertEqual((await self.refresh(event, operation)).status_code, 200)
            events = await self.chat()
            self.assertEqual(events[-1]["rows"][0]["value"], f"{total * 100},00 ₽")
            self.assertEqual(self.calls.count(("GET", "/profile")), total)
        self.assertEqual(self.calls.count(("GET", "/kb/search")), 1)

    async def test_refresh_failure_invalidates_the_old_profile(self):
        await self.chat()
        self.profile_status = 503
        self.assertEqual((await self.refresh("service_confirmed", "q2")).status_code, 503)
        self.profile_status = 200
        self.profile["billing"]["balance"] = [{"sum": "123"}]
        events = await self.chat()
        self.assertEqual(events[-1]["rows"][0]["value"], "123,00 ₽")
        self.assertEqual(self.calls.count(("GET", "/profile")), 3)
