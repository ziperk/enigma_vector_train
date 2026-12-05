"""Текстовые ответы, уточнения и передача оператору до обращения к стенду."""

import re

from ..classification.prompts import Classification
from ..dialogue.state import BLOCK_DETAILS, BLOCK_OPTIONS, BLOCK_REASON, NO_NUMBER, OPERATOR_OFFER, TOPIC_QUESTIONS
from ..responses.events import CLARIFY, clarification, message, operator


REFUND = re.compile(
    r"^(?:пожалуйста[, ]+)?(?:верните|верни|прошу вернуть|хочу вернуть|"
    r"требую возврата|оформите возврат)\s+"
    r"(?:(?:мне|мои|ошибочный|списанные)\s+)*(?:деньги|денег|средств\w*|плат[её]ж\w*|списанное)\b",
    re.I,
)


def offer_operator(question: str, intent: int) -> dict:
    buttons = [operator(question, intent, "Абонент запросил помощь оператора.", offer=True)]
    return clarification(OPERATOR_OFFER, intent, buttons) if intent else message(OPERATOR_OFFER, buttons)


def direct_reply(route: Classification, request: str, question: str, state: dict | None = None, *,
                 mentions_phone: bool = False, retiring_number: bool = False) -> dict | None:
    """Вернуть готовое событие по правилам или передать ход оркестратору.

    Намерение проверяем по тексту обращения после фильтрации. В резюме
    оператора передаём обезличенный вопрос.
    """
    intent = route.intent_id
    if route.topic == "off_topic":
        return message("Я помогаю с услугами МОТИВ. Могу проверить счёт, услуги или помочь с настройками связи.")
    same_topic = state and state["active_intent"] == intent
    pending = state.get("pending_question") if same_topic else None
    if route.topic == "motif" and intent and route.decision == "clarify":
        if pending == OPERATOR_OFFER:
            return offer_operator(question, intent)
        if intent in (9, 14) and not mentions_phone:
            return None
        prompt = pending or TOPIC_QUESTIONS[intent]
        if pending == BLOCK_REASON:
            prompt = BLOCK_OPTIONS
        elif intent == 6 and same_topic and not pending:
            prompt = BLOCK_DETAILS
        return clarification(prompt, intent)
    if route.decision == "clarify" or (route.topic == "unclear" and route.decision != "handoff"):
        return CLARIFY

    if mentions_phone:
        prompt = NO_NUMBER
        text = f"Могу проверить только ваш счёт. {prompt}"
        return clarification(text, intent, pending_question=prompt) if intent else message(text)
    if intent in (4, 5) and REFUND.match(request):
        return operator(question, intent, "Абонент просит проверить возврат средств.")
    if route.decision == "handoff":
        if intent == 6 and retiring_number:
            return operator(question, intent, "Уточните причину отказа от номера и обсудите условия обслуживания.")
        return operator(question, intent, "Абоненту нужна помощь оператора.")

    return CLARIFY if intent == 0 else None


def explain_charge_terms() -> dict:
    return {
        **message("Чтобы абонплата списалась, к дате списания на балансе должно хватать денег на тариф. "
                  "Размер абонплаты можно посмотреть в карточке тарифа, а текущий баланс — на главном экране."),
        "dialogue_state": {"active_intent": 12},
    }


def conversation_reply(intent: int, state: dict | None) -> dict:
    text = ("Что вы хотите уточнить по предыдущему ответу?" if intent
            else "Здравствуйте! Чем помочь по услугам МОТИВ?")
    if intent == 5:
        text = "Вы хотите разобраться с пополнением или передать вопрос оператору?"
    event = {**message(text), "_conversation": True}
    if intent:
        event["dialogue_state"] = state or {"active_intent": intent}
    return event
