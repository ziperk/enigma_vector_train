"""Правила ответа до обращения к профилю или базе знаний."""

import re

from .classification_prompt import Classification, last_user_message
from .dialogue import BLOCK_DETAILS, BLOCK_OPTIONS, BLOCK_REASON, CALLS, NO_NUMBER, OPERATOR_OFFER, TOPIC_QUESTIONS
from .events import CLARIFY, clarification, message, operator


PHONE = re.compile(r"(?<!\d)(?:[78][\s().-]*)?9(?:[\s().-]*\d){9}(?!\d)")
PREVIOUS_NUMBER = re.compile(r"\b(?:этот|этого|этом|тот же|того же|по нему|на нём)\b", re.I)
REFUND = re.compile(
    r"^(?:пожалуйста[, ]+)?(?:верните|верни|прошу вернуть|хочу вернуть|"
    r"требую возврата|оформите возврат)\s+"
    r"(?:(?:мне|мои|ошибочный|списанные)\s+)*(?:деньги|денег|средств\w*|плат[её]ж\w*|списанное)\b",
    re.I,
)
CANCEL_NUMBER = re.compile(
    r"\b(?:не\s+нуж(?:ен|на|но|ны)|отказаться\s+от\s+номера|расторгнуть\s+договор)\b",
    re.I,
)


def offer_operator(question: str, intent: int) -> dict:
    buttons = [operator(question, intent, "Абонент запросил помощь оператора.", offer=True)]
    return clarification(OPERATOR_OFFER, intent, buttons) if intent else message(OPERATOR_OFFER, buttons)


def refers_to_phone(request: str, history: list[dict]) -> bool:
    return bool(PHONE.search(request) or (PREVIOUS_NUMBER.search(request) and PHONE.search(last_user_message(history))))


def direct_reply(route: Classification, request: str, question: str, state: dict | None = None, *,
                 mentions_phone: bool = False) -> dict | None:
    """Вернуть готовое событие или передать сценарий обработчику стенда.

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
        prompt = pending or TOPIC_QUESTIONS[intent]
        if pending == BLOCK_REASON:
            prompt = BLOCK_OPTIONS
        elif intent == 6 and same_topic and not pending:
            prompt = BLOCK_DETAILS
        return clarification(prompt, intent)
    if route.topic == "unclear" or route.decision == "clarify":
        return CLARIFY

    if mentions_phone:
        prompt = NO_NUMBER
        text = f"Могу проверить только ваш счёт. {prompt}"
        return clarification(text, intent, pending_question=prompt) if intent else message(text)
    if intent in (4, 5) and REFUND.match(request):
        return operator(question, intent, "Абонент просит проверить возврат средств.")
    if route.decision == "handoff":
        if intent == 6 and CANCEL_NUMBER.search(request):
            return operator(question, intent, "Уточните причину отказа от номера и обсудите условия обслуживания.")
        return offer_operator(question, intent)

    if intent == 0:
        return CLARIFY
    if intent == 3:
        if pending == CALLS:
            return message(
                "Если проблема со звонками сохраняется, оператор может проверить связь по вашему номеру.",
                [operator(question, intent, "Абонент уточнил, какие звонки не работают.", offer=True)],
            )
        prompt = CALLS
        return clarification(
            f"Включите и выключите авиарежим, затем проверьте, видит ли телефон SIM. {prompt}",
            intent,
            [operator(question, intent, "Абонент сообщает, что нет связи.", offer=True)],
            pending_question=prompt,
        )
    if intent == 6:
        return message(
            "При потере или краже телефона временно заблокируйте номер через "
            "[личный кабинет МОТИВ](https://info.motivtelecom.ru/). "
            "Если телефон нашёлся, запросите снятие временной блокировки "
            "через официальный канал МОТИВ и подтвердите, что номер принадлежит вам."
        )
    return None
