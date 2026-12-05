"""Проверяем протокол чата без ключа Jev и доступа к биллингу."""
import asyncio
import json
import os
import unittest
from time import monotonic
from unittest.mock import patch

import httpx
from fastapi.testclient import TestClient

import main
from support_agent import stand
from support_agent.responses.events import RETRY_LATER, CLARIFY, LOGIN, PROFILE_ERROR
from support_agent.responses.generator import render_reply
from support_agent.subscriber.operations import LAST_PAYMENT_REQUEST

from tests.jev_fixtures import focus_response, jev_choices


class ChatTests(unittest.TestCase):
    def setUp(self):
        # Эти тесты проверяют маршрут и повторы классификации отдельно от формулировки.
        self.writer = self.enterContext(patch("support_agent.dialogue.chat.render_reply",
                                              side_effect=lambda client, event, context: event))
        self.calls = []
        self.provider_failures = {}
        self.timeout = False
        self.confidences = {}
        self.enterContext(patch.dict(os.environ, FALLBACK_LLM_BASE_URL="", FALLBACK_LLM_MODEL="",
                                     JEV_MIN_CONFIDENCE=""))
        os.environ.pop("CHAT_HISTORY_MAX_USER_MESSAGES", None)
        os.environ.pop("CHAT_HISTORY_MAX_TURNS", None)
        self.route = ("motif", 15, "self")
        self.profile = httpx.Response(200, json={
            "billing": {"balance": [{"sum": "100.01"}, {"sum": -0.1}]}
        })
        self.kb = {"results": [
            {"title": "Смена тарифа", "text": "Выберите новый тариф в личном кабинете."},
            {"title": "Настройка режима модема", "text": "Включите режим модема в настройках телефона."},
            {"title": "Роуминг в Египте", "text": "В Египте доступны звонки в роуминге."},
            {"title": "Роуминг в Турции", "text": "В Турции доступен мобильный интернет в роуминге."},
        ]}
        self.enterContext(patch.dict(os.environ, LLM_BASE_URL="https://model.test/v1",
                                     LLM_MODEL="jev-latest", LLM_API_KEY="model-key"))
        self.enterContext(patch.object(stand, "STAND_URL", "https://stand.test"))
        client = httpx.AsyncClient
        self.enterContext(patch.object(httpx, "AsyncClient", side_effect=lambda **kw:
            client(transport=httpx.MockTransport(lambda req: self.respond_with_failures(req)), **kw)))
        self.app = self.enterContext(TestClient(main.app))

    def respond_with_failures(self, request):
        if request.url.path == "/v1/systemone":
            focus = focus_response(json.loads(request.content))
            if focus is not None:
                self.assertNotIn("subscriber-token", request.content.decode())
                return focus
        response = self.respond(request)
        failures = self.provider_failures.get(request.url.path)
        if not failures:
            return response
        failure = failures.pop(0)
        if isinstance(failure, httpx.TransportError):
            raise failure
        return httpx.Response(failure)

    def respond(self, request):
        self.calls.append(request.url.path)
        if request.url.host == "stand.test":
            self.assertEqual(request.headers["Authorization"], "Bearer subscriber-token")
            self.assertEqual(request.method, "GET")
            if request.url.path == "/kb/search":
                self.kb_query = request.url.params["q"]
                self.assertIn("Мотив", self.kb_query)
                self.assertNotIn("subscriber-token", self.kb_query)
                return httpx.Response(200, json=self.kb)
            return self.profile
        payload = json.loads(request.content)
        self.assertNotIn("subscriber-token", str(payload))
        self.assertNotIn("456789", str(payload))
        self.assertNotIn("9000000002", str(payload))
        if request.url.path == "/v1/chat/completions":
            self.assertEqual([turn["role"] for turn in payload["messages"]], ["system", "user"])
            context = json.loads(payload["messages"][-1]["content"])
            if request.url.host == "fallback.test":
                self.assertEqual(request.headers["Authorization"], "Bearer backup-key")
                self.assertEqual(context, self.context)
                labels = self.backup
            else:
                self.assertEqual(request.headers["Authorization"], "Bearer model-key")
                self.context = context
                topic, intent, decision = self.route
                labels = {"topic": topic, "intent_id": intent, "decision": decision}
            return httpx.Response(200, json={"choices": [{"message": {"content": json.dumps({"dialogue_act": "new_request", **labels})}}]})
        self.assertEqual(request.headers["Authorization"], "Bearer model-key")
        self.context = payload["state"]
        if self.timeout:
            raise httpx.ReadTimeout("timeout")
        topic, intent, decision = self.route
        fields = jev_choices(topic, intent, decision, questions=payload["questions"])
        self.assertEqual(set(payload["questions"]), set(fields))
        return httpx.Response(200, json={"answers": {
            field: {"type": "choice", "choice": value, "confidence": self.confidences.get(field)}
            for field, value in fields.items()
        }})

    def read_events(self, message, *, history=None, authorization="Bearer subscriber-token"):
        if history is None:
            history = [{"role": "user", "content": "код 456789 subscriber-token"}]
        headers = {"Authorization": authorization} if authorization is not None else {}
        response = self.app.post("/chat", headers=headers, json={"message": message, "history": history})
        self.assertEqual(response.status_code, 200)
        self.assertEqual(response.headers["content-type"].split(";")[0], "text/event-stream")
        self.assertTrue(response.text.endswith("\n\n"))
        frames = response.text[:-2].split("\n\n")
        for frame in frames:
            self.assertTrue(frame.startswith("data: "))
        return [json.loads(frame.removeprefix("data: ")) for frame in frames]

    def ask(self, message):
        before = self.writer.await_count
        events = self.read_events(message)
        self.assertEqual(events[0]["type"], "status")
        self.assertEqual(self.writer.await_count, before + 1)
        return events[-1]

    def enable_backup(self):
        self.enterContext(patch.dict(os.environ, FALLBACK_LLM_BASE_URL="https://fallback.test/v1",
                                     FALLBACK_LLM_MODEL="backup", FALLBACK_LLM_API_KEY="backup-key"))
        self.backup = {"topic": "motif", "intent_id": 15, "decision": "self"}

    def test_timeout_uses_backup(self):
        self.enable_backup()
        self.timeout = True
        self.assertEqual(self.ask("Баланс")["title"], "Ваш счёт")
        self.assertEqual(self.calls, ["/v1/systemone", "/v1/chat/completions", "/profile"])

    def test_slow_models_still_reach_internet_diagnostics(self):
        self.enable_backup()
        self.route = ("motif", 1, "self")
        self.backup["intent_id"] = 1
        self.profile = httpx.Response(200, json={
            "billing": {"balance": [{"sum": 100}]},
            "available_services": [
                {"id": 1244, "name": "Мобильный интернет", "is_active": False, "can_activate": True},
            ],
        })
        for winner in ("jev", "backup"):
            backup_started = asyncio.Event()
            cancelled = []

            async def delayed(request):
                response = self.respond(request)
                if request.url.path == "/profile":
                    return response
                provider = "jev" if request.url.path == "/v1/systemone" else "backup"
                if provider == "backup":
                    backup_started.set()
                if provider == winner:
                    await backup_started.wait()
                    return response
                try:
                    await asyncio.sleep(10)
                finally:
                    cancelled.append(provider)
                return response

            self.calls.clear()
            with self.subTest(winner=winner), patch.object(self, "respond_with_failures", delayed), \
                    patch("support_agent.classification.classifier.FALLBACK_DELAY", 0.02):
                events = self.read_events("У меня не работает мобильный интернет", history=[])
                self.assertEqual(self.calls, ["/v1/systemone", "/v1/chat/completions", "/profile"])
                self.assertEqual(cancelled, ["backup" if winner == "jev" else "jev"])
                self.assertEqual(events[-1]["classification"], {"topic": "motif", "intent_id": 1, "decision": "self"})
                self.assertEqual(events[-1]["buttons"][0]["service_id"], 1244)

    def test_slow_profile_still_delivers_one_checked_balance(self):
        async def delayed(request):
            if request.url.path == "/profile":
                await asyncio.sleep(6.1)
            return self.respond(request)

        with patch.object(self, "respond_with_failures", delayed):
            start = monotonic()
            events = self.read_events("Сколько у меня денег?")
        self.assertGreaterEqual(monotonic() - start, 6)
        self.assertEqual([event["type"] for event in events], ["status", "status", "card"])
        self.assertEqual(events[-1]["rows"], [{"label": "Баланс", "value": "99,91 ₽"}])
        self.writer.assert_awaited_once()

    def test_primary_recovers_on_third_retry(self):
        self.enable_backup()
        self.provider_failures["/v1/systemone"] = [503, 429, 502]
        with patch("support_agent.classification.classifier.CHAT_RETRY_DELAY", 0):
            self.assertEqual(self.ask("Баланс")["title"], "Ваш счёт")
        self.assertEqual(self.calls, ["/v1/systemone"] * 4 + ["/profile"])

    def test_fallback_retries_after_primary_exhausts_retries(self):
        self.enable_backup()
        self.provider_failures["/v1/systemone"] = [503] * 5
        self.provider_failures["/v1/chat/completions"] = [httpx.ConnectError("unavailable")]
        with patch("support_agent.classification.classifier.CHAT_RETRY_DELAY", 0):
            self.assertEqual(self.ask("Баланс")["title"], "Ваш счёт")
        self.assertEqual(self.calls, ["/v1/systemone"] * 4 + ["/v1/chat/completions"] * 2 + ["/profile"])

    def test_fallback_exhausts_retries_after_primary_auth_error(self):
        self.enable_backup()
        self.provider_failures["/v1/systemone"] = [401]
        self.provider_failures["/v1/chat/completions"] = [503] * 5
        with patch("support_agent.classification.classifier.CHAT_RETRY_DELAY", 0):
            self.assertEqual(self.ask("Баланс"), RETRY_LATER)
        self.assertEqual(self.calls, ["/v1/systemone"] + ["/v1/chat/completions"] * 4)

    def test_contextual_gpt_connection_errors_share_one_retry_limit(self):
        path = "/v1/chat/completions"
        self.provider_failures[path] = [httpx.ConnectTimeout("connect"), *[httpx.ConnectError("unavailable")] * 5]
        history = [{"role": "assistant", "content": "Какой остаток проверить?", "dialogue_state": {"active_intent": 13}}]
        with patch.dict(os.environ, LLM_MODEL="gpt-5.4-mini"), patch("support_agent.classification.classifier.CHAT_RETRY_DELAY", 0):
            event = self.read_events("Минуты", history=history)[-1]
        self.assertEqual(self.calls, [path] * 4)
        self.assertEqual(event["dialogue_state"], {"active_intent": 13})

    def test_confidence_uses_backup_below_threshold(self):
        self.enable_backup()
        for field in ("topic", "intent_id", "decision"):
            for confidence, uses_backup in [(0.74, True), (0.75, False)]:
                with self.subTest(field=field, confidence=confidence):
                    self.calls.clear()
                    self.confidences = {field: confidence}
                    self.assertEqual(self.ask("Баланс")["title"], "Ваш счёт")
                    expected = ["/v1/systemone"]
                    if uses_backup:
                        expected.append("/v1/chat/completions")
                    self.assertEqual(self.calls, [*expected, "/profile"])

    def test_irrelevant_confidence_does_not_use_backup(self):
        self.enable_backup()
        self.route = ("off_topic", 0, "handoff")
        self.confidences = {"topic": 0.9, "intent_id": 0.1, "decision": 0.1}
        self.assertEqual(self.ask("Посоветуй фильм")["type"], "message")
        self.assertEqual(self.calls, ["/v1/systemone"])

    def test_uncertain_specific_goal_uses_backup_even_when_jev_would_clarify(self):
        self.enable_backup()
        self.confidences = {"intent_id": 0.3, "decision": 1.0, "topic": 1.0}
        for intent in (0, 6):
            with self.subTest(intent=intent):
                self.calls.clear()
                self.route = ("motif", intent, "clarify")
                self.assertEqual(self.ask("Баланс")["title"], "Ваш счёт")
                self.assertEqual(self.calls, ["/v1/systemone", "/v1/chat/completions", "/profile"])

    def test_invalid_labels_from_both_models(self):
        self.enable_backup()
        self.route = ("motif", 99, "self")
        self.backup["intent_id"] = "15"
        self.assertEqual(self.ask("Баланс"), RETRY_LATER)
        self.assertEqual(self.calls, ["/v1/systemone", "/v1/chat/completions"])

    def test_valid_routes_skip_backup(self):
        self.enable_backup()
        for topic, decision, event_type in [
            ("off_topic", "handoff", "message"),
            ("unclear", "clarify", "message"),
            ("motif", "clarify", "message"),
            ("motif", "handoff", "handoff"),
            ("unclear", "handoff", "handoff"),
        ]:
            with self.subTest(topic=topic, decision=decision):
                self.calls.clear()
                self.route = (topic, 0, decision)
                self.assertEqual(self.ask("Позови оператора")["type"], event_type)
                self.assertEqual(self.calls, ["/v1/systemone"])

    def test_backup_service_permissions(self):
        self.enable_backup()
        self.timeout = True
        self.backup["intent_id"] = 14
        for allowed in (True, False):
            self.calls.clear()
            self.profile = httpx.Response(200, json={"available_services": [
                {"id": 1740, "name": "3 ГБ", "is_active": False, "can_activate": allowed}
            ]})
            button = self.ask("Подключи 3 ГБ")["buttons"][0]
            self.assertEqual(button["kind"], "service" if allowed else "handoff")
            self.assertEqual(self.calls, ["/v1/systemone", "/v1/chat/completions", "/profile"])

    def test_balance(self):
        self.enable_backup()
        events = self.read_events("Сколько денег на счёте?")
        self.assertEqual(events[:-1], [
            {"type": "status", "label": "Определяю тему обращения…"},
            {"type": "status", "label": "Проверяю баланс…"},
        ])
        card = events[-1]
        self.assertEqual(self.calls, ["/v1/systemone", "/profile"])
        self.assertEqual(card["type"], "card")
        self.assertEqual(card["rows"][0]["value"], "99,91 ₽")

    def test_connected_services_and_packages_are_read_only(self):
        self.profile = httpx.Response(200, json={
            "available_services": [
                {"id": 1, "name": "АнтиАОН", "is_active": True, "can_deactivate": True},
                {"id": 2, "name": "Новая подписка", "is_active": False, "can_activate": True},
            ],
            "billing": {
                "services": {
                    "service": [{"id": 1, "fullName": "АнтиАОН"}, {"id": 3, "fullName": "Голосовая почта"}],
                    "ownTariffService": [{"id": 4, "fullName": "Переадресация"}],
                },
                "resourcePack": [{"unit_name": "Гб", "volume": "5", "nominal": "10"}],
            },
        })
        card = self.read_events("хочу получить список подключенных пакетов и услуг", history=[])[-1]
        self.assertEqual(self.calls, ["/profile"])
        self.assertEqual(card["title"], "Подключённые пакеты и услуги")
        self.assertEqual(card["classification"], {"topic": "motif", "intent_id": 16, "decision": "self"})
        self.assertEqual(card["dialogue_state"], {"active_intent": 16})
        self.assertEqual(card["rows"], [
            {"label": "АнтиАОН", "value": "Подключено"},
            {"label": "Голосовая почта", "value": "Подключено"},
            {"label": "Переадресация", "value": "Подключено"},
            {"label": "Интернет", "value": "5 из 10 ГБ"},
        ])
        self.assertFalse(card.get("buttons"))

    def test_status_of_a_named_service(self):
        self.profile = httpx.Response(200, json={
            "available_services": [
                {"id": 1, "name": "Роуминг", "is_active": True, "can_deactivate": True},
                {"id": 2, "name": "АнтиАОН", "is_active": False, "can_activate": True},
            ],
            "billing": {"services": {"ownTariffService": [{"id": 3, "fullName": "Голосовая почта"}]}},
        })
        for request, name, value in (
            ("Подключён ли у меня роуминг?", "Роуминг", "Подключено"),
            ("У меня АнтиАОН подключён?", "АнтиАОН", "Не подключено"),
            ("Проверь, подключена ли у меня услуга «Голосовая почта»?", "Голосовая почта", "Подключено"),
        ):
            with self.subTest(request=request):
                self.calls.clear()
                event = self.read_events(request, history=[])[-1]
                self.assertEqual(self.calls, ["/profile"])
                self.assertEqual(event["classification"]["intent_id"], 16)
                self.assertEqual(event["rows"], [{"label": name, "value": value}])
                self.assertFalse(event.get("buttons"))

    def test_unknown_named_service_does_not_match_a_shorter_name(self):
        self.profile = httpx.Response(200, json={"available_services": [
            {"id": 1, "name": "Роуминг", "is_active": True},
        ]})
        for request in ("Подключён ли роуминг Бизнес?", "Подключён ли обещанный платёж?"):
            with self.subTest(request=request):
                self.calls.clear()
                event = self.read_events(request, history=[])[-1]
                self.assertEqual(self.calls, ["/profile"])
                self.assertEqual(event["classification"]["intent_id"], 16)
                self.assertIn("Не удалось подтвердить статус", event["text"])
                self.assertFalse(event.get("buttons"))

    def test_classifier_can_route_a_service_presence_question(self):
        self.route = ("motif", 16, "self")
        self.profile = httpx.Response(200, json={"available_services": [
            {"id": 1, "name": "Роуминг", "is_active": True},
            {"id": 2, "name": "АнтиАОН", "is_active": True},
        ]})
        event = self.read_events("Есть ли у меня роуминг?", history=[])[-1]
        self.assertEqual(self.calls, ["/v1/systemone", "/profile"])
        self.assertEqual(event["rows"], [{"label": "Роуминг", "value": "Подключено"}])

    def test_connected_services_from_models_and_empty_profile(self):
        self.enable_backup()
        self.route = ("motif", 16, "self")
        self.backup["intent_id"] = 16
        self.profile = httpx.Response(200, json={"available_services": [
            {"id": 2, "name": "Новая подписка", "is_active": False, "can_activate": True},
        ]})
        for failed_primary in (False, True):
            with self.subTest(failed_primary=failed_primary):
                self.calls.clear()
                self.timeout = failed_primary
                history = [{"role": "assistant", "content": "Подключённые услуги", "dialogue_state": {"active_intent": 16}}]
                event = self.read_events("Что сейчас активно на моём номере?", history=history)[-1]
                self.assertEqual(event["classification"]["intent_id"], 16)
                self.assertEqual(event["type"], "message")
                self.assertFalse(event.get("buttons"))
                expected = ["/v1/systemone", "/v1/chat/completions", "/profile"] if failed_primary else ["/v1/systemone", "/profile"]
                self.assertEqual(self.calls, expected)

    def test_top_up_opens_the_payment_form(self):
        for request, amount in (
            ("Пополнение баланса", None),
            ("Пополни счёт на 500,50 ₽", 500.50),
            ("Пополнить баланс на 20000 рублей", None),
        ):
            with self.subTest(request=request):
                event = self.read_events(request, history=[])[-1]
                self.assertEqual(event["classification"], {"topic": "motif", "intent_id": 17, "decision": "self"})
                self.assertEqual(event["dialogue_state"], {"active_intent": 17})
                self.assertEqual(len(event["buttons"]), 1)
                self.assertEqual(event["buttons"][0]["kind"], "topup")
                self.assertEqual(event["buttons"][0].get("amount"), amount)
        self.assertEqual(self.calls, [])

    def test_top_up_can_be_classified_by_both_models(self):
        self.enable_backup()
        self.route = ("motif", 17, "self")
        self.backup["intent_id"] = 17
        for failed_primary in (False, True):
            with self.subTest(failed_primary=failed_primary):
                self.calls.clear()
                self.timeout = failed_primary
                history = [{"role": "assistant", "content": "Пополнение баланса", "dialogue_state": {"active_intent": 17}}]
                event = self.read_events("Хочу положить деньги на свой номер", history=history)[-1]
                self.assertEqual(event["classification"]["intent_id"], 17)
                self.assertEqual(event["buttons"], [{"kind": "topup", "label": "Пополнить баланс"}])
                expected = ["/v1/systemone", "/v1/chat/completions"] if failed_primary else ["/v1/systemone"]
                self.assertEqual(self.calls, expected)

    def test_tariff(self):
        self.route = ("motif", 2, "self")
        self.profile = httpx.Response(200, json={
            "billing": {"tariff": {"tariffPlan": {
                "name": "Тестовый тариф", "nextChargeDate": "10.12.2026",
            }}},
            "roaming": {"tariff": {"constructor": {"abon": "313"}}},
        })
        card = self.ask("Какой у меня тариф?")
        self.assertEqual(self.calls, ["/v1/systemone", "/profile"])
        self.assertEqual(card["title"], "Ваш тариф")
        self.assertEqual(card["rows"], [
            {"label": "Тариф", "value": "Тестовый тариф"},
            {"label": "Следующее списание", "value": "10.12.2026"},
            {"label": "Абонплата", "value": "313,00 ₽"},
        ])

    def test_resource_packs(self):
        self.route = ("motif", 13, "self")
        self.profile = httpx.Response(200, json={"billing": {"resourcePack": [
            {"unit_name": "Гб", "volume": 0, "nominal": 10},
            {"unit_name": "Мин", "volume": "52", "nominal": "100"},
            {"unit_name": "SMS", "volume": 5},
        ]}})
        card = self.ask("Сколько гигабайт осталось?")
        self.assertEqual(self.calls, ["/v1/systemone", "/profile"])
        self.assertEqual(card["title"], "Остатки пакетов")
        self.assertEqual(card["rows"], [
            {"label": "Интернет", "value": "0 из 10 ГБ"},
            {"label": "Звонки", "value": "52 из 100 мин"},
            {"label": "Сообщения", "value": "5 SMS"},
        ])

    def test_empty_resource_packs(self):
        self.route = ("motif", 13, "self")
        self.profile = httpx.Response(200, json={"billing": {"resourcePack": []}})
        event = self.ask("Какие у меня остатки пакетов?")
        self.assertEqual(event["type"], "message")
        self.assertIn("нет данных", event["text"])

    def test_auth_required_before_classification(self):
        for authorization in (None, "Basic user", "Bearer"):
            with self.subTest(authorization=authorization):
                self.assertEqual(self.read_events("Баланс", authorization=authorization), [LOGIN])
                self.assertEqual(self.calls, [])
                self.writer.assert_not_awaited()

    def test_check_payment_after_checkout_reads_authorized_profile(self):
        event = self.ask(LAST_PAYMENT_REQUEST)
        self.assertEqual(self.calls, ["/profile"])
        self.assertEqual(event["classification"]["intent_id"], 5)
        self.assertEqual(event["rows"][0], {"label": "Баланс", "value": "99,91 ₽"})
        self.writer.assert_awaited_once()

    def test_handoff_forwards_a_redacted_post_to_the_stand(self):
        requests = []

        def respond(request):
            requests.append(request)
            self.assertEqual((request.method, str(request.url)), ("POST", "https://stand.test/handoff"))
            self.assertEqual(request.headers["Authorization"], "Bearer subscriber-token")
            self.assertNotIn("Origin", request.headers)
            self.assertEqual(json.loads(request.content), {
                "summary": "Абонент просит оператора.",
                "question": "Телефон [номер скрыт], код [скрыто]",
                "checked": ["Почта [скрыто]"],
                "intent": "0",
            })
            return httpx.Response(200, json={"status": "queued", "ticket_id": "HD-00033"})

        body = {"summary": "Абонент просит оператора.", "question": "Телефон +7 (900) 000-00-02, код 456789",
                "checked": ["Почта test@example.org"], "intent": "0"}
        with patch.object(self, "respond", side_effect=respond):
            response = self.app.post("/chat/handoff", json=body)
            self.assertEqual(response.status_code, 401)
            self.assertEqual(requests, [])
            response = self.app.post("/chat/handoff", json=body, headers={
                "Authorization": "Bearer subscriber-token", "Origin": "http://localhost:3000",
            })
        self.assertEqual(response.status_code, 200)
        self.assertEqual(response.json(), {"status": "queued", "ticket_id": "HD-00033"})
        self.assertEqual(len(requests), 1)

    def test_followup_about_number_from_history(self):
        for phone in ("+7 (900) 000-00-02", "[номер скрыт]"):
            with self.subTest(phone=phone), patch.dict(os.environ, CHAT_HISTORY_MAX_USER_MESSAGES="1"):
                self.calls.clear()
                history = [{"role": "user", "content": f"Проверьте номер {phone}"}]
                history.extend([{"role": "assistant", "content": "Что вы хотите проверить?"}] * 9)
                event = self.read_events("Какой по нему баланс?", history=history)[-1]
                self.assertIn("только ваш счёт", event["text"])
                self.assertEqual(self.calls, ["/v1/systemone"])

    def test_kb_search_uses_redacted_followup_context(self):
        self.route = ("motif", 10, "self")
        self.enable_backup()
        self.backup["intent_id"] = 10
        history = [
            {"role": "user", "content": "Как проверить баланс?"},
            {"role": "user", "content": " Египет, номер 9000000002, код 456789 "},
            {"role": "assistant", "content": " Для какой страны? Bearer subscriber-token "},
        ]
        for model, timeout, endpoints in [
            ("jev-latest", False, ["/v1/systemone"]),
            ("chat-model", False, ["/v1/chat/completions"]),
            ("jev-latest", True, ["/v1/systemone", "/v1/chat/completions"]),
        ]:
            with self.subTest(model=model, timeout=timeout), patch.dict(
                os.environ, LLM_MODEL=model, CHAT_HISTORY_MAX_USER_MESSAGES="1",
            ):
                self.timeout = timeout
                self.calls.clear()
                events = self.read_events("  А в Турции?  ", history=history)
                self.assertEqual(events[-1]["type"], "card")
                self.assertIn("В Турции доступен мобильный интернет", events[-1]["text"])
                self.assertNotIn("Египте", events[-1]["text"])
                self.assertEqual(self.calls, [*endpoints, "/kb/search"])
                self.assertEqual(self.context, {
                    "message": "А в Турции?",
                    "history": [
                        {"role": "user", "content": "Египет, номер [скрыто], код [скрыто]"},
                        {"role": "assistant", "content": "Для какой страны? [скрыто]"},
                    ],
                })
                self.assertIn("А в Турции?", self.kb_query)
                for excluded in ("Египет", "9000000002", "456789", "subscriber-token", "Для какой страны?", "баланс"):
                    self.assertNotIn(excluded, self.kb_query)

    def test_both_providers_get_twenty_previous_customer_messages_and_their_replies(self):
        self.enable_backup()
        self.timeout = True
        self.backup["dialogue_act"] = "followup"
        history = []
        expected = []
        for letter in "abcdefghijklmnopqrstu":
            turns = [
                {"role": "user", "content": f"Вопрос клиента {letter}"},
                {"role": "assistant", "content": f"Ответ агента {letter}"},
                {"role": "assistant", "content": f"Дополнение {letter}"},
            ]
            if letter != "a":
                expected.extend(turn.copy() for turn in turns)
            turns[-1]["dialogue_state"] = {"active_intent": 6 if letter < "m" else 15}
            history.extend(turns)

        self.read_events("Какой у меня баланс?", history=history)

        self.assertEqual(self.calls, ["/v1/systemone", "/v1/chat/completions", "/profile"])
        self.assertEqual(self.context, {
            "message": "Какой у меня баланс?",
            "dialogue_state": {"active_intent": 15},
            "history": expected,
        })

    def test_history_user_message_limit_and_turn_length(self):
        history = [{"role": "user", "content": f"Реплика {c}"} for c in "abcdefghijklmnopqrstu"]
        history[-1]["content"] = "Начало " + "я" * 1000 + " конец"
        for setting, count in [("0", 1), ("3", 3), ("51", 20), ("ошибка", 20)]:
            with self.subTest(setting=setting), patch.dict(os.environ, CHAT_HISTORY_MAX_USER_MESSAGES=setting):
                self.read_events("Баланс", history=history)
                self.assertEqual(self.context["history"], [
                    {"role": "user", "content": turn["content"][:1000]} for turn in history[-count:]
                ])

    def test_both_providers_get_only_safe_text_from_a_stateful_reply(self):
        self.enable_backup()
        self.timeout = True
        self.backup["dialogue_act"] = "followup"
        history = [
            {"role": "user", "content": "Проверьте мой счёт"},
            {"role": "assistant", "dialogue_state": {"active_intent": 15},
             "content": "Ваш счёт\nПочта: test@example.org\nТелефон: 9000000002\n"
                        "Квитанция: https://example.test/receipt/demo\ntopic=sample"},
        ]
        self.read_events("А сейчас?", history=history)
        self.assertEqual(self.calls, ["/v1/systemone", "/v1/chat/completions", "/profile"])
        reply = self.context["history"][-1]
        self.assertEqual(reply["role"], "assistant")
        for fragment in ("Ваш счёт", "Почта", "Телефон", "[скрыто]"):
            self.assertIn(fragment, reply["content"])
        for fragment in ("test@example.org", "9000000002", "https://", "receipt/demo", "topic=", "sample"):
            self.assertNotIn(fragment, reply["content"])

    def test_routes_without_profile(self):
        for message, route, expected in [
            ("Здравствуйте", ("unclear", 0, "clarify"), "Что вы хотите"),
            ("Посоветуй фильм", ("off_topic", 0, "handoff"), "Я помогаю"),
            ("Баланс", ("motif", 99, "self"), RETRY_LATER["text"]),
            ("Баланс 9000000002", ("motif", 15, "self"), "только ваш"),
            ("Тариф 9000000002", ("motif", 2, "self"), "только ваш"),
            ("Остатки 9000000002", ("motif", 13, "self"), "только ваш"),
        ]:
            with self.subTest(message=message):
                self.calls.clear()
                self.route = route
                event = self.ask(message)
                self.assertEqual(event["type"], "message")
                self.assertIn(expected, event["text"])
                self.assertEqual(self.calls, ["/v1/systemone"])

    def test_chat_delivers_generated_text_after_routing(self):
        history = [{"role": "user", "content": "Ранее я спрашивал про связь. Код 456789."},
                   {"role": "assistant", "content": "Уточните ваш вопрос о связи."}]
        previous_handler = self.respond_with_failures
        self.profile = httpx.Response(503)
        requests = []

        def respond(request):
            if request.url.host != "writer.test":
                return previous_handler(request)
            self.assertEqual(request.headers["Authorization"], "Bearer writer-key")
            model_input = json.loads(json.loads(request.content)["messages"][-1]["content"])
            conversation = model_input["диалог"]
            self.assertEqual([turn["role"] for turn in conversation["history"]], ["user", "assistant"])
            self.assertIn("Ранее я спрашивал про связь", conversation["history"][0]["content"])
            self.assertEqual(conversation["history"][1]["content"], history[1]["content"])
            self.assertNotIn("456789", str(model_input))
            self.assertNotIn("subscriber-token", str(model_input))
            requests.append(conversation["message"])
            return httpx.Response(200, json={"choices": [{"finish_reason": "stop",
                "message": {"role": "assistant", "content": json.dumps(answer, ensure_ascii=False)}}]})

        with patch("support_agent.dialogue.chat.render_reply", render_reply), patch.object(self, "respond_with_failures", respond), \
                patch.dict(os.environ, RESPONSE_LLM_BASE_URL="https://writer.test/v1",
                           RESPONSE_LLM_MODEL="writer", RESPONSE_LLM_API_KEY="writer-key"):
            for question, route, kind, answer in [
                ("Посоветуй фильм", ("off_topic", 0, "handoff"), "message",
                 {"text": "Я могу помочь вам с вопросами о связи МОТИВ."}),
                ("Здравствуйте", ("unclear", 0, "clarify"), "message",
                 {"text": "Какая услуга МОТИВ вас интересует?"}),
                ("Какой у меня баланс?", ("motif", 15, "self"), "error",
                 {"text": "Сейчас данные счёта недоступны. Попробуйте позже."}),
                ("Позовите оператора", ("motif", 6, "handoff"), "handoff",
                 {"text": "Этот вопрос поможет решить специалист.", "summary": "Абонент просит помощи специалиста."}),
            ]:
                with self.subTest(question=question):
                    self.route = route
                    requests.clear()
                    events = self.read_events(question, history=history)
                    self.assertEqual(requests, [question])
                    self.assertTrue(all(event["type"] == "status" for event in events[:-1]))
                    self.assertEqual(events[-1]["type"], kind)
                    self.assertEqual(events[-1]["text"], answer["text"])

    def test_profile_errors(self):
        for response, expected in [
            (httpx.Response(401), LOGIN),
            (httpx.Response(200, json={"billing": {"balance": []}}),
             {**PROFILE_ERROR, "dialogue_state": {"active_intent": 15}}),
        ]:
            self.profile = response
            self.assertEqual(self.ask("Баланс"), expected)

    def test_remaining_intents(self):
        self.profile = httpx.Response(200, json={
            "billing": {
                "balance": [{"sum": "100.00"}],
                "tariff": {"tariffPlan": {"nextChargeDate": "10.12.2026"}},
                "payment": [{"date": "05.12.2026", "sum": 300}],
            },
            "detalization": {"operations": [{"type": "fee", "price": 60, "service_id": 81}]},
            "regional_restriction": True,
            "available_services": [
                {"id": 81, "name": "Кино", "is_active": True, "can_deactivate": True},
                {"id": 1740, "name": "Пакет 3 ГБ", "is_active": False, "can_activate": True},
            ],
        })
        for intent, question, expected, endpoint in [
            (0, "Здравствуйте", CLARIFY, None),
            (1, "Не работает интернет", {"type": "message"}, "/profile"),
            (3, "Нет связи", {"type": "message"}, None),
            (4, "Почему списали деньги?", {"title": "Операции из детализации"}, "/profile"),
            (5, "Почему платёж не зачислился?", {"title": "Платежи по вашему счёту"}, "/profile"),
            (6, "Почему номер заблокирован?", {"type": "message"}, None),
            (7, "Интернет медленный", {"type": "message"}, "/profile"),
            (8, "Как сменить тариф?", {"text": "Выберите новый тариф в личном кабинете."}, "/kb/search"),
            (9, "Отключите Кино", {"title": "Изменение услуги"}, "/profile"),
            (10, "Какие условия роуминга в Египте?", {"text": "В Египте доступны звонки в роуминге."}, "/kb/search"),
            (11, "Как настроить режим модема?", {"text": "Включите режим модема в настройках телефона."}, "/kb/search"),
            (12, "Когда следующая абонплата?", {"title": "Абонплата"}, "/profile"),
            (14, "Добавьте 3 гигабайта", {"title": "Изменение услуги"}, "/profile"),
        ]:
            with self.subTest(intent=intent):
                self.calls.clear()
                self.route = ("motif", intent, "self") if intent else ("unclear", 0, "clarify")
                event = self.ask(question)
                self.assertEqual({key: event[key] for key in expected}, expected)
                classifier_calls = [] if intent == 12 else ["/v1/systemone"]
                self.assertEqual(self.calls, classifier_calls + ([endpoint] if endpoint else []))
                if intent in (9, 14):
                    button = event["buttons"][0]
                    self.assertEqual(button["kind"], "service")
                    self.assertEqual(button["service_id"], 81 if intent == 9 else 1740)
                    self.assertEqual(button["action"], "deactivate" if intent == 9 else "activate")

    def test_charge_card_groups_undated_rows_and_keeps_dated_operations(self):
        self.route = ("motif", 4, "self")
        fee = {"type": "fee", "price": "313"}
        self.profile = httpx.Response(200, json={"detalization": {"operations": [
            fee, {"type": "call", "price": "13"}, fee,
            {**fee, "date": "20.10.2026"}, {**fee, "date": "20.11.2026"},
        ]}})
        self.assertEqual(self.ask("За что списали деньги?")["rows"], [
            {"label": "Плата за услугу или тариф (×2, без дат)", "value": "313,00 ₽"},
            {"label": "Звонок", "value": "13,00 ₽"},
            {"label": "Плата за услугу или тариф · 20.10.2026", "value": "313,00 ₽"},
            {"label": "Плата за услугу или тариф · 20.11.2026", "value": "313,00 ₽"},
        ])

    def test_return_and_service_permissions(self):
        self.route = ("motif", 4, "self")
        self.assertEqual(self.ask("Верните деньги за подписку")["type"], "handoff")
        self.assertEqual(self.calls, ["/v1/systemone"])
        self.route = ("motif", 14, "self")
        self.profile = httpx.Response(200, json={"available_services": [
            {"id": 1740, "name": "Пакет 3 ГБ", "is_active": False, "can_activate": False},
        ]})
        self.assertEqual([b["kind"] for b in self.ask("Добавьте 3 ГБ")["buttons"]], ["handoff"])

    def test_diagnosis_priority(self):
        self.route = ("motif", 1, "self")
        profile = {
            "billing": {
                "balance": [{"sum": "-5"}],
                "resourcePack": [{"unit_name": "Гб", "volume": 0}],
                "services": {"service": [{"id": 2208}]},
            },
            "regional_restriction": True,
            "roaming": {"status_id": 3, "tariff": {"constructor": {"abon": "100"}}},
        }
        for text, amount in [
            ("региональные", None), ("охлаждения", None),
            ("Абонплата", 105.01), ("исчерпан", None), ("отрицательный", 15),
            ("не подключена", None), ("ограничивает", None), ("APN", None),
        ]:
            with self.subTest(expected=text):
                self.profile = httpx.Response(200, json=profile)
                event = self.ask("Почему не работает интернет?")
                self.assertIn(text, event["text"])
                self.assertEqual(event["buttons"][-1]["kind"], "handoff")
                if amount is not None:
                    self.assertEqual(event["buttons"][0]["amount"], amount)
                if text == "региональные":
                    self.assertEqual(event["buttons"][-1]["checked"], ["Региональные ограничения"])
                    profile["regional_restriction"] = False
                elif text == "охлаждения":
                    profile["billing"]["services"]["service"].clear()
                elif text == "Абонплата":
                    profile["roaming"]["status_id"] = 1
                elif text == "исчерпан":
                    profile["billing"]["resourcePack"][0]["volume"] = 1
                elif text == "отрицательный":
                    profile["billing"]["balance"][0]["sum"] = "10"
                elif text == "не подключена":
                    profile["billing"]["services"]["service"] = [{"id": 1244}, {"id": 2027}]
                elif text == "ограничивает":
                    profile["billing"]["services"]["service"].pop()

    def test_operator_receives_the_diagnosis_and_original_question(self):
        self.route = ("motif", 1, "self")
        self.profile = httpx.Response(200, json={"billing": {"balance": [{"sum": "30"}],
            "services": {"service": [{"id": 1244}]}}, "regional_restriction": False})
        question = "Почему не работает интернет?"
        diagnosed = self.ask(question)
        button = diagnosed["buttons"][-1]
        self.assertEqual(button["kind"], "handoff")
        self.assertEqual(button["summary"], "По данным профиля ограничений не найдено.")
        self.assertEqual(button["checked"], ["Региональные ограничения", "Период охлаждения SIM",
            "Остаток интернет-пакетов", "Баланс", "Услуга «Мобильный интернет»", "Услуга «Доступный интернет»"])
        history = [{"role": "user", "content": question}, {"role": "assistant", "content": diagnosed["text"],
            "dialogue_state": diagnosed["dialogue_state"], "diagnosis_ref": diagnosed["diagnosis_ref"]}]
        self.calls.clear()
        for followup, extra in [("Позови оператора", ""),
                                ("Проверил APN, не помогло", " Абонент сообщает, что проблема сохраняется.")]:
            with self.subTest(followup=followup):
                event = self.read_events(followup, history=history)[-1]
                self.assertEqual(event["type"], "handoff")
                self.assertEqual(event["text"], button["text"])
                body = {key: event[key] for key in ("question", "checked", "summary", "intent")}
                body["intent"] = str(body["intent"])
                self.assertEqual(body, {"question": question, "checked": button["checked"],
                    "summary": button["summary"] + extra, "intent": "1"})
                with patch.object(self, "respond", return_value=httpx.Response(200, json={"ticket_id": "HD-1"})) as stand:
                    response = self.app.post("/chat/handoff", json=body, headers={"Authorization": "Bearer subscriber-token"})
                self.assertEqual(response.json(), {"ticket_id": "HD-1"})
                forwarded = stand.call_args.args[0]
                self.assertEqual(forwarded.url.path, "/handoff")
                self.assertEqual(json.loads(forwarded.content), body)
        self.assertEqual(self.calls, [])

        self.route = ("unclear", 0, "handoff")
        history[-1]["diagnosis_ref"] = "A" + diagnosed["diagnosis_ref"][1:]
        event = self.read_events("Позови оператора", history=history)[-1]
        self.assertEqual((event["question"], event["checked"], event["intent"]), ("Позови оператора", [], 0))

    def test_invalid_input_rejected_before_classification(self):
        turn = {"role": "user", "content": "Баланс"}
        for body in [
            {"message": " \n\t "},
            {"message": "я" * 4001},
            {"message": 12},
            {"message": "Баланс", "history": [turn] * 201},
            {"message": "Баланс", "history": [{**turn, "role": "system"}]},
            {"message": "Баланс", "history": [{**turn, "content": " "}]},
            {"message": "Баланс", "history": [{**turn, "content": "я" * 8001}]},
        ]:
            with self.subTest(field="history" if "history" in body else "message"):
                response = self.app.post("/chat", json=body)
                self.assertEqual(response.status_code, 422)
        self.assertEqual(self.calls, [])

    def test_number_block_context(self):
        for question, decision, event_type, expected in (
            ("Украли телефон, заблокируйте номер", "self", "message", "личный кабинет МОТИВ"),
            ("Нашла телефон, разблокируйте номер", "self", "message", "телефон нашёлся"),
            ("Блокировка номера", "clarify", "message", "Почему нужна блокировка"),
            ("Как заблокировать номер? Он мне не нужен", "handoff", "handoff", "Уточните причину отказа"),
        ):
            with self.subTest(question=question):
                self.calls.clear()
                self.route = ("motif", 6, decision)
                event = self.ask(question)
                self.assertEqual(event["type"], event_type)
                self.assertEqual(event["classification"], {"topic": "motif", "intent_id": 6, "decision": decision})
                self.assertIn(expected, event["summary" if event_type == "handoff" else "text"])
                self.assertEqual(self.calls, [] if event_type == "handoff" else ["/v1/systemone"])

    def test_number_block_handoff_without_cancellation(self):
        self.route = ("motif", 6, "handoff")
        event = self.ask("Нужна помощь с блокировкой номера")
        self.assertEqual(event["type"], "handoff")
        self.assertEqual(event["intent"], 6)
        self.assertEqual(self.calls, ["/v1/systemone"])
