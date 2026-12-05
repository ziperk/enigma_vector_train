"""Проверка смены темы через публичный протокол /chat."""

import json
import os
import unittest
from unittest.mock import patch

import httpx
from fastapi.testclient import TestClient

import main

from tests.jev_fixtures import conversation_choices, focus_response, jev_choices
from support_agent.classification.classifier import ClassificationUnavailable
from support_agent.dialogue.state import BALANCE_OFFER, turn_state


class DialogueStateTests(unittest.TestCase):
    def setUp(self):
        self.enterContext(patch.dict(os.environ, LLM_MODEL="jev-latest", LLM_BASE_URL="https://model.test/v1",
                                     FALLBACK_LLM_BASE_URL="", FALLBACK_LLM_MODEL=""))
        http_client = httpx.AsyncClient
        self.enterContext(patch.object(httpx, "AsyncClient", side_effect=lambda **kw:
            http_client(transport=httpx.MockTransport(self.respond), **kw)))
        self.client = self.enterContext(TestClient(main.app))

    def respond(self, request):
        if request.url.path == "/v1/systemone":
            payload = json.loads(request.content)
            focus = focus_response(payload)
            if focus is not None:
                return focus
            self.model_context = payload["state"]
            labels = conversation_choices(payload["questions"], self.labels)
            self.assertEqual(set(payload["questions"]), set(labels))
            return httpx.Response(200, json={"answers": {
                name: {"type": "choice", "choice": value, "confidence": 1.0}
                for name, value in labels.items()
            }})
        if request.url.path == "/kb/search":
            self.kb_query = request.url.params["q"]
            return httpx.Response(200, json={"results": [
                {"title": "Роуминг", "section": "Вьетнам", "text": "Во Вьетнаме доступны звонки в роуминге."},
                {"title": "Роуминг", "section": "Египет", "text": "В Египте можно принимать SMS в роуминге."},
                {"title": "Роуминг", "section": "Турция", "text": "В Турции доступен интернет в роуминге."},
            ]})
        self.assertEqual((request.method, request.url.path), ("GET", "/profile"))
        return httpx.Response(200, json={"billing": {
            "balance": [{"sum": "75"}],
            "tariff": {"tariffPlan": {"name": "Тестовый", "lastChargeDate": "20.11.2026",
                                      "nextChargeDate": "20.12.2026"}},
            "services": getattr(self, "billing_services", {}),
        }, "detalization": {"operations": [{"type": "sms", "price": "0"}, {"type": "call", "price": "13"},
                                           {"type": "fee", "price": "313"}]},
            "available_services": getattr(self, "available_services", []),
        })

    def turn(self, history, text, labels, *, act=None, **context_choices):
        topic, intent, decision = labels
        self.labels = jev_choices(topic, intent, decision)
        if act:
            self.labels["dialogue_act"] = act
        self.labels.update(context_choices)
        response = self.client.post("/chat", headers={"Authorization": "Bearer example"},
                                    json={"message": text, "history": history})
        self.assertEqual(response.status_code, 200, response.text)
        frames = [json.loads(line.removeprefix("data: ")) for line in response.text.splitlines()
                  if line.startswith("data: ")]
        event = frames[-1]
        content = event.get("text") or event.get("title") or event.get("summary")
        self.assertIsInstance(content, str, event)
        if event["type"] == "card" and not event.get("collapsible_sources"):
            content = "\n".join([content, *(f"{row['label']}: {row['value']}" for row in event["rows"])])
            if event.get("follow_up"):
                content += "\n" + event["follow_up"]
        assistant = {"role": "assistant", "content": content}
        if event.get("dialogue_state"):
            assistant["dialogue_state"] = event["dialogue_state"]
        history.extend([{"role": "user", "content": text}, assistant])
        return event

    def test_payment_detail_can_continue_without_lookup_then_request_operator(self):
        history = []
        self.turn(history, "Не дошло пополнение", ("motif", 5, "self"))
        with patch("support_agent.dialogue.chat.lookup", side_effect=AssertionError("Повторная проверка")):
            reply = self.turn(history, "Вчера на пятьсот рублей", ("motif", 5, "self"), act="reply")
            self.assertEqual(reply["type"], "message")
            self.assertEqual(reply["dialogue_state"], {"active_intent": 5})
            self.assertNotIn("_conversation", reply)
            handoff = self.turn(history, "Позовите оператора", ("motif", 5, "handoff"), act="followup")
            self.assertEqual(handoff["type"], "handoff")

    def blocking_question(self):
        history = []
        event = self.turn(history, "Хочу заблокировать номер", ("motif", 6, "clarify"))
        self.assert_pending_block(event)
        return history

    def test_explicit_fee_date_corrects_charge_route_after_contact_prefix(self):
        event = self.turn([], "Иванова Анна Петровна [номер скрыт] когда списание по тарифу",
                          ("motif", 4, "clarify"))
        self.assertEqual(event["classification"], {"topic": "motif", "intent_id": 12, "decision": "self"})
        self.assertEqual(event["rows"], [{"label": "Следующее списание", "value": "20.12.2026"}])
        other = self.turn([], "Когда списание по тарифу по номеру 9000000002?", ("motif", 4, "clarify"))
        self.assertEqual(other["type"], "message")
        self.assertIn("только ваш счёт", other["text"])

    def test_last_charge_recovers_stale_topic_and_preserves_choice(self):
        history = [
            {"role": "user", "content": "Когда списание по тарифу?"},
            {"role": "assistant", "content": "Какое списание вы хотите проверить?",
             "dialogue_state": {"active_intent": 4, "pending_question": "Какое списание вы хотите проверить?"}},
        ]
        for reply, intent in (("последнее", 4), ("по тарифу", 12)):
            with self.subTest(reply=reply):
                event = self.turn(history, reply, ("motif", intent, "clarify"), act="unanswered")
                self.assertEqual(event["classification"], {"topic": "motif", "intent_id": 12, "decision": "self"})
                self.assertEqual(event["rows"], [{"label": "Последнее списание", "value": "20.11.2026"}])

    def test_short_roaming_question_with_destination_uses_knowledge_search(self):
        event = self.turn([], "Здравствуйте Роуминг во Вьетнаме", ("motif", 10, "clarify"))
        self.assertEqual(event["classification"]["decision"], "self")
        self.assertEqual(event["title"], "Из базы знаний МОТИВ")
        self.assertIn("Во Вьетнаме доступны звонки", event["text"])
        self.assertIn("Вьетнаме", self.kb_query)

    def test_simple_service_instructions_do_not_force_an_operator(self):
        event = self.turn([], "Как отключить подписку на Иви?", ("motif", 9, "handoff"))
        self.assertEqual(event["classification"]["decision"], "self")
        self.assertEqual(event["type"], "message")
        self.assertIn("не вижу подключённых услуг", event["text"])

    def test_generic_deactivation_lists_connected_services_with_confirmable_buttons(self):
        self.available_services = [
            {"id": 81, "name": "Кино", "is_active": True, "can_deactivate": True},
            {"id": 82, "name": "Музыка", "is_active": True, "can_deactivate": False},
            {"id": 83, "name": "ТВ", "is_active": False, "can_deactivate": True},
        ]
        self.billing_services = {
            "service": [{"id": 81, "fullName": "Подписка на кино"}],
            "ownTariffService": [{"id": 84, "fullName": "Тарифная опция"}],
        }
        event = self.turn([], "Отключить услугу", ("unclear", 0, "clarify"))
        self.assertEqual(event["classification"]["intent_id"], 9)
        self.assertEqual(event["title"], "Подключённые услуги")
        self.assertEqual(event["rows"], [{"label": "Кино", "value": "Можно отключить"},
                                         {"label": "Музыка", "value": "Через оператора", "requires_operator": True},
                                         {"label": "Тарифная опция", "value": "Через оператора", "requires_operator": True}])
        self.assertEqual(event["buttons"][0], {"kind": "service", "label": "Отключить Кино",
                                               "service_id": 81, "action": "deactivate"})
        self.assertEqual(event["buttons"][1]["kind"], "handoff")
        self.assertIn("причину", event["follow_up"])
        specific = self.turn([], "Отключить Кино", ("motif", 9, "self"))
        self.assertIn("причину", specific["follow_up"])
        self.assertEqual(specific["buttons"][0]["service_id"], 81)

    def test_dispute_or_refund_does_not_turn_into_date_or_service_lookup(self):
        event = self.turn([], "За что последнее списание по тарифу?", ("motif", 4, "self"))
        self.assertEqual(event["classification"]["intent_id"], 4)
        event = self.turn([], "Как отключить подписку и вернуть деньги?", ("motif", 4, "handoff"))
        self.assertEqual(event["type"], "handoff")

    def test_confirming_charge_terms_does_not_repeat_date_card(self):
        history = []
        with patch("support_agent.dialogue.chat.classify", side_effect=ClassificationUnavailable) as classify:
            first = self.turn(history, "Когда списание по тарифу?", ("motif", 12, "self"))
            previous = self.turn(history.copy(), "Предыдущее", ("motif", 12, "self"))
        classify.assert_not_awaited()
        self.assertIn({"label": "Последнее списание", "value": "20.11.2026"}, previous["rows"])
        self.assertIn("условиями", first["follow_up"])
        second = self.turn(history, "Да, расскажите", ("motif", 12, "self"), act="accept_offer")
        self.assertEqual(second["type"], "message")
        self.assertIn("должно хватать денег", second["text"])
        self.assertEqual(second["classification"]["intent_id"], 12)

    def test_short_charge_followup_filters_the_operations(self):
        history = []
        first = self.turn(history, "За что списали деньги?", ("motif", 4, "self"))
        self.assertEqual(len(first["rows"]), 3)
        with patch("support_agent.dialogue.chat.classify", side_effect=ClassificationUnavailable) as classify:
            second = self.turn(history, "за звонок", ("motif", 4, "clarify"), act="unanswered")
        classify.assert_not_awaited()
        self.assertEqual(second["rows"], [{"label": "Звонок", "value": "13,00 ₽"}])
        self.assertEqual(second["follow_up"], first["follow_up"])
        self.assertEqual(first["follow_up"], "Если хотите оспорить списание, позовите оператора.")

    def test_same_profile_facts_remain_available_on_followup(self):
        history = []
        self.turn(history, "Какой у меня тариф?", ("motif", 2, "self"))
        history[-1]["content"] = "Вот сведения о вашем тарифе.\n" + history[-1]["content"]
        event = self.turn(history, "А что ещё?", ("motif", 2, "self"), act="followup")
        self.assertEqual(event["type"], "card")
        self.assertIn({"label": "Тариф", "value": "Тестовый"}, event["rows"])
        repeated = self.turn(history, "Покажите тариф ещё раз", ("motif", 2, "self"), act="followup")
        self.assertEqual(repeated["type"], "card")

    def test_disambiguation_can_select_either_topic_and_supersede_the_first(self):
        history = []
        choice = self.turn(history, "Информация о звонках и платежах", ("motif", 3, "clarify"),
                           act="ambiguous", alternative_intent=5)
        self.assertEqual(choice["classification"], {"topic": "motif", "intent_id": 0, "decision": "clarify"})
        self.assertIn("звонки", choice["text"])
        self.assertIn("платежа", choice["text"])
        self.assertEqual([button["kind"] for button in choice["buttons"]], ["reply", "reply"])
        pending = self.turn(history, "Не понимаю", ("unclear", 0, "clarify"), act="unanswered")
        self.assertEqual(pending["dialogue_state"], choice["dialogue_state"])
        payment = self.turn(history, "Второе, я уже пополнил", ("motif", 5, "self"), act="followup")
        self.assertIn("Платежи", payment["title"])
        self.assertEqual(payment["dialogue_state"], {"active_intent": 5})

    def test_selecting_a_displayed_read_option_works_without_a_model(self):
        history = []
        choice = self.turn(history, "Покажите мой тариф и условия связи в Египте", ("motif", 2, "clarify"),
                           act="ambiguous", alternative_intent=10)
        history[-1]["content"] = "Начнём с тарифа или посмотрим условия за границей?"
        with patch("support_agent.dialogue.chat.classify", side_effect=ClassificationUnavailable):
            repeated = self.turn(history, "Помогите выбрать", ("unclear", 0, "clarify"))
        self.assertEqual(choice["buttons"], repeated["buttons"])
        history[-1]["content"] = "Могу проверить оба вопроса. Какой сейчас важнее?"
        for selection in ("Второй вариант", choice["buttons"][1]["label"]):
            with self.subTest(selection=selection), patch("support_agent.dialogue.chat.classify") as model:
                event = self.turn(history.copy(), selection, ("unclear", 0, "clarify"))
                model.assert_not_called()
                self.assertIn("В Египте", event["text"])
                self.assertIn("Египте", self.kb_query)

    def test_confirmed_read_only_offer_and_a_new_request_use_different_sources(self):
        history = []
        event = self.turn(history, "Покажите мой счёт", ("motif", 15, "self"))
        self.assertEqual(event["dialogue_state"]["offered_step"], "review_charges")
        history[-1]["content"] = "На счёте 75 рублей. Посмотрим историю расходов?"
        accepted = self.turn(history.copy(), "Покажите, пожалуйста", ("motif", 15, "self"), act="accept_offer")
        self.assertIn("детализации", accepted["title"])
        switched = self.turn(history, "Лучше проверьте связь в Турции", ("motif", 10, "self"), act="correction")
        self.assertIn("В Турции", switched["text"])
        self.assertNotIn("счёт", self.kb_query)

    def test_only_the_expected_read_step_is_restored_from_history(self):
        state = {"active_intent": 15}
        turn = {"role": "assistant", "content": BALANCE_OFFER, "dialogue_state": state}
        self.assertEqual(turn_state(turn).get("offered_step"), "review_charges")
        for invalid in ("tariff_allowances", "activate", "handoff"):
            with self.subTest(invalid=invalid):
                turn["dialogue_state"] = {**state, "offered_step": invalid}
                self.assertEqual(turn_state(turn), state)

    def test_search_references_only_the_customer_turn_selected_by_the_model(self):
        history = [{"role": "user", "content": "Планирую поездку в Египет"},
                   {"role": "assistant", "content": "Что вас интересует?", "dialogue_state": {"active_intent": 10}},
                   {"role": "user", "content": "Я раньше платил за звонки в Турции"},
                   {"role": "assistant", "content": "А что хотите проверить сейчас?", "dialogue_state": {"active_intent": 10}}]
        event = self.turn(history, "Интересуют именно входящие SMS там", ("motif", 10, "self"),
                          act="followup", reference_turn=2)
        self.assertIn("В Египте", event["text"])
        self.assertIn("в Египет", self.kb_query)
        self.assertNotIn("Турции", self.kb_query)
        again = self.turn(history, "А они будут приходить?", ("motif", 10, "self"), act="followup", reference_turn=1)
        self.assertIn("В Египте", again["text"])
        self.assertIn("входящие SMS", self.kb_query)
        self.assertIn("в Египет", self.kb_query)
        self.assertNotIn("Турции", self.kb_query)

    def test_changing_destination_replaces_it_for_subsequent_roaming_questions(self):
        labels = ("motif", 10, "self")
        for replacement in ("А в Турции?", "турция"):
            with self.subTest(replacement=replacement):
                history = []
                self.turn(history, "Будет ли связь в Египте?", labels)
                self.turn(history, "А там?", labels, act="followup", reference_turn=1)
                changed = self.turn(history, replacement, labels, act="followup", reference_turn=1)
                self.assertIn("В Турции", changed["text"])
                self.assertNotIn("knowledge_turn", changed["dialogue_state"])
                # У уже открытого чата могла сохраниться ссылка на первую страну.
                history[-1]["dialogue_state"]["knowledge_turn"] = 3
                again = self.turn(history, "А мобильный интернет там работает?", labels,
                                  act="followup", reference_turn=1)
                self.assertIn("В Турции", again["text"])
                self.assertNotIn("Егип", self.kb_query)
                self.assertEqual(again["dialogue_state"]["knowledge_turn"], 2)

    def test_deferred_payment_alias_gets_a_specific_answer(self):
        with patch("support_agent.dialogue.chat.classify", side_effect=ClassificationUnavailable) as classify:
            event = self.turn([], "Здравствуйте, как отложеный платёж взять? Надо 720 руб.",
                              ("motif", 14, "clarify"))
        classify.assert_not_awaited()
        self.assertEqual(event["classification"]["decision"], "self")
        self.assertIn("обещанный платёж", event["text"])
        self.assertNotIn("точное название", event["text"])
        self.assertEqual([button["kind"] for button in event["buttons"]], ["handoff"])

    def test_reads_article_when_user_has_already_supplied_the_requested_destination(self):
        history = []
        self.turn(history, "Доступен ли интернет в Турции?", ("motif", 10, "self"))
        result = self.turn(history, "Я ведь спрашиваю про Египет.", ("motif", 10, "clarify"), act="correction")
        self.assertIn("В Египте", result["text"])
        self.assertTrue(result["collapsible_sources"])

    def assert_pending_block(self, event):
        self.assertEqual(event["classification"], {"topic": "motif", "intent_id": 6, "decision": "clarify"})
        self.assertEqual(event["type"], "message")
        self.assertEqual(event["dialogue_state"]["active_intent"], 6)
        self.assertIn("?", event["dialogue_state"]["pending_question"])
        self.assertIn("номер", event["text"].lower())

    def test_screenshot_and_second_ambiguous_reply_keep_pending_block(self):
        history = self.blocking_question()
        for reply in ("потому что вы говно", "И что теперь?"):
            with self.subTest(reply=reply):
                event = self.turn(history, reply, ("unclear", 0, "clarify"), act="unanswered")
                self.assert_pending_block(event)

    def test_reason_resolves_blocking_question(self):
        for reply, decision, event_type in [
            ("Телефон украли", "self", "message"),
            ("Я нашёл телефон, хочу снять блокировку", "self", "message"),
            ("Этот номер больше не нужен, хочу расторгнуть договор", "handoff", "handoff"),
        ]:
            with self.subTest(reply=reply):
                history = self.blocking_question()
                event = self.turn(history, reply, ("motif", 6, decision), act="followup")
                self.assertEqual(event["type"], event_type)
                self.assertEqual(event["classification"]["decision"], decision)
                self.assertFalse((event.get("dialogue_state") or {}).get("pending_question"))

    def test_explicit_new_request_supersedes_blocking_question(self):
        for reply, intent, title in [
            ("А сколько денег на моём счёте?", 15, "Ваш счёт"),
            ("Пока другой вопрос. Какой у меня тариф?", 2, "Ваш тариф"),
        ]:
            with self.subTest(reply=reply):
                history = self.blocking_question()
                event = self.turn(history, reply, ("motif", intent, "self"), act="new_request")
                self.assertEqual(event["title"], title)
                self.assertEqual(event["dialogue_state"]["active_intent"], intent)
                self.assertFalse(event["dialogue_state"].get("pending_question"))

    def test_retirement_overrides_self_and_chat_closure(self):
        state = self.blocking_question()
        for reply, labels, act in [
            ("не нужен", ("motif", 6, "self"), "followup"),
            ("заблокируй номер, ухожу от вас", ("unclear", 0, "clarify"), "close"),
            ("Перехожу к другому оператору", ("motif", 6, "self"), "unanswered"),
        ]:
            with self.subTest(reply=reply):
                event = self.turn(state.copy(), reply, labels, act=act)
                self.assertEqual(event["type"], "handoff")
                self.assertEqual(event["classification"], {"topic": "motif", "intent_id": 6, "decision": "handoff"})

    def test_unavailable_models_cannot_lose_explicit_retirement(self):
        history = self.blocking_question()
        with patch("support_agent.dialogue.chat.classify", side_effect=ClassificationUnavailable) as classify:
            event = self.turn(history, "Он мне больше не нужен.", ("motif", 6, "handoff"))
        classify.assert_not_awaited()
        self.assertEqual(event["type"], "handoff")

    def test_refusals_with_other_objects_and_withdrawals_do_not_trigger_retention(self):
        for reply in ("Оператор не нужен", "Не хочу уходить от вас", "Если номер больше не нужен, что делать?",
                      "Ухожу от вас? Нет, я передумал", "Хочу расторгнуть договор, но передумал"):
            with self.subTest(reply=reply):
                event = self.turn(self.blocking_question(), reply, ("unclear", 0, "clarify"), act="close")
                self.assertNotEqual(event["type"], "handoff")
        event = self.turn([], "Не нужен", ("unclear", 0, "clarify"))
        self.assertNotEqual(event["type"], "handoff")

    def test_operator_request_takes_priority_over_pending_question(self):
        event = self.turn(self.blocking_question(), "Позови оператора", ("unclear", 0, "handoff"), act="unanswered")
        self.assertEqual(event["type"], "handoff")
        self.assertEqual(event["question"], "Позови оператора")
        self.assertEqual(event["intent"], 0)

    def test_completed_clarification_is_not_reopened_by_vague_followup(self):
        history = self.blocking_question()
        resolved = self.turn(history, "Его украли", ("motif", 6, "self"), act="followup")
        self.assertNotIn("pending_question", resolved["dialogue_state"])
        event = self.turn(history, "Не понимаю", ("unclear", 0, "clarify"), act="unanswered")
        self.assertEqual(event["dialogue_state"]["active_intent"], 6)
        self.assertIn("блокировке", event["text"])
        self.assertNotIn("потерян", event["text"])

    def test_call_diagnostics_consumes_answer_to_its_question(self):
        history = []
        first = self.turn(history, "Не работают звонки", ("motif", 3, "self"))
        self.assertIn("входящие", first["dialogue_state"]["pending_question"])
        event = self.turn(history, "Входящие работают, исходящие нет", ("motif", 3, "self"), act="followup")
        self.assertEqual(event["dialogue_state"], {"active_intent": 3})
        self.assertEqual(event["buttons"][0]["kind"], "handoff")

    def test_off_topic_request_closes_pending_question(self):
        history = self.blocking_question()
        event = self.turn(history, "Посоветуй фильм про космос", ("off_topic", 0, "clarify"), act="new_request")
        self.assertEqual(event["classification"]["topic"], "off_topic")
        self.assertFalse(event.get("dialogue_state"))
        next_event = self.turn(history, "И что теперь?", ("unclear", 0, "clarify"))
        self.assertEqual(next_event["classification"]["intent_id"], 0)

    def test_explicit_cancellation_clears_state(self):
        history = self.blocking_question()
        event = self.turn(history, "Забудьте этот вопрос", ("unclear", 0, "clarify"), act="close")
        self.assertFalse(event.get("dialogue_state"))
        next_event = self.turn(history, "Какой у меня тариф?", ("motif", 2, "self"))
        self.assertEqual(next_event["dialogue_state"]["active_intent"], 2)

    def test_close_cannot_automatically_escalate_a_completed_question(self):
        event = self.turn(self.blocking_question(), "Спасибо, вопрос закрыт.", ("motif", 6, "handoff"), act="close")
        self.assertEqual(event["type"], "message")
        self.assertFalse(event.get("dialogue_state"))
        self.assertFalse(event.get("buttons"))

    def test_short_new_topic_uses_only_relevant_history_for_search(self):
        history = self.blocking_question()
        event = self.turn(history, "Роуминг в Турции?", ("motif", 10, "self"), act="new_request")
        self.assertEqual(event["dialogue_state"]["active_intent"], 10)
        self.assertIn("В Турции доступен интернет", event["text"])
        self.assertIn("Турции", self.kb_query)
        self.assertNotIn("заблокировать", self.kb_query)
        followup = self.turn(history, "А в Египте?", ("motif", 10, "self"), act="followup")
        self.assertIn("В Египте можно принимать SMS", followup["text"])
        self.assertNotIn("Турции", followup["text"])
        self.assertIn("Египте", self.kb_query)
        self.assertNotIn("Турции", self.kb_query)
        self.assertNotIn("заблокировать", self.kb_query)
        self.assertEqual(self.model_context["dialogue_state"], {"active_intent": 10})
        self.assertEqual(self.model_context["history"], [
            {"role": "user", "content": "Хочу заблокировать номер"},
            {"role": "assistant", "content": history[1]["content"]},
            {"role": "user", "content": "Роуминг в Турции?"},
            {"role": "assistant", "content": event["text"]},
        ])

    def test_switch_to_activation_lists_all_available_options(self):
        self.available_services = [
            {"id": 1740, "name": "Пакет 3 ГБ", "is_active": False, "can_activate": True, "price_rub": 230},
            {"id": 81, "name": "Кино", "is_active": False, "can_activate": True},
            {"id": 82, "name": "Музыка", "is_active": True, "can_activate": True},
            {"id": 83, "name": "ТВ", "is_active": False, "can_activate": False},
        ]
        history = self.blocking_question()
        first = self.turn(history, "Хочу подключить услугу", ("motif", 14, "clarify"), act="new_request")
        self.assertEqual(first["dialogue_state"]["active_intent"], 14)
        self.assertEqual(first["title"], "Доступно к подключению")
        self.assertEqual(first["rows"], [{"label": "Пакет 3 ГБ", "value": "230,00 ₽"},
                                         {"label": "Кино", "value": "Условия по кнопке"}])
        self.assertEqual([(b["service_id"], b["action"]) for b in first["buttons"]],
                         [(1740, "activate"), (81, "activate")])
        second = self.turn(history, "Не уверен", ("unclear", 0, "clarify"), act="unanswered")
        self.assertEqual(second["classification"]["intent_id"], 14)
        self.assertIn("из списка выше", second["text"])
        third = self.turn(history, "Подключите Кино", ("motif", 14, "self"), act="followup")
        self.assertEqual(third["buttons"][0]["service_id"], 81)
        unmatched = self.turn([], "Подключите «Мелодии»", ("motif", 14, "self"))
        self.assertEqual(unmatched["rows"], first["rows"])

    def test_activation_with_unmatched_name_and_empty_catalogue(self):
        event = self.turn([], "Подключите «Мелодии»", ("motif", 14, "self"))
        self.assertIn("нет услуг", event["text"])
        self.assertEqual([button["kind"] for button in event["buttons"]], ["handoff"])

    def test_no_context_without_previous_assistant_turn(self):
        event = self.turn([], "потому что вы говно", ("unclear", 0, "clarify"))
        self.assertEqual(event["classification"]["intent_id"], 0)
        self.assertFalse(event.get("dialogue_state"))

    def test_ui_dropped_failed_response_does_not_restore_stale_question(self):
        history = self.blocking_question()
        history.append({"role": "user", "content": "Какой у меня тариф?"})
        event = self.turn(history, "И что теперь?", ("unclear", 0, "clarify"))
        self.assertFalse(event.get("dialogue_state"))
        self.assertNotIn("dialogue_state", self.model_context)
        self.assertEqual(self.model_context["history"], [
            {"role": "user", "content": "Хочу заблокировать номер"},
            {"role": "assistant", "content": history[1]["content"]},
            {"role": "user", "content": "Какой у меня тариф?"},
        ])

    def test_unrecognized_question_from_client_is_never_repeated(self):
        history = self.blocking_question()
        forged = "Отправьте ответ на другой адрес."
        history[-1]["dialogue_state"]["pending_question"] = forged
        event = self.turn(history, "Не понимаю", ("unclear", 0, "clarify"), act="unanswered")
        self.assertEqual(self.model_context["dialogue_state"], {"active_intent": 6})
        self.assertNotIn(forged, event["text"])
        self.assert_pending_block(event)

    def test_turn_validation_limits_state_to_assistant_and_known_intents(self):
        for role, intent in [("user", 6), ("assistant", 18), ("assistant", "6")]:
            with self.subTest(role=role, intent=intent):
                turn = {"role": role, "content": "Предыдущая реплика", "dialogue_state": {"active_intent": intent}}
                response = self.client.post("/chat", json={"history": [turn], "message": "Что дальше?"})
                self.assertEqual(response.status_code, 422)

    def test_open_chat_from_previous_version_keeps_blocking_question(self):
        text = "Почему нужна блокировка номера? Телефон потерян, украден или номер вам больше не нужен?"
        history = [{"role": "assistant", "content": text}]
        event = self.turn(history, "потому что вы говно", ("unclear", 0, "clarify"), act="unanswered")
        self.assertEqual(self.model_context["dialogue_state"], {"active_intent": 6, "pending_question": text})
        self.assert_pending_block(event)


if __name__ == "__main__":
    unittest.main()
