"""Правила ответа до обращения к профилю или базе знаний."""

import re

from .classification_prompt import Classification, last_user_message
from .dialogue import BLOCK_DETAILS, BLOCK_OPTIONS, BLOCK_REASON, CALLS, NO_NUMBER, OPERATOR_OFFER, TOPIC_QUESTIONS
from .events import CLARIFY, clarification, message, operator
from .input_guard import HIDDEN_PHONE, PHONE


PREVIOUS_NUMBER = re.compile(r"\b(?:этот|этого|этом|тот же|того же|по нему|на нём)\b", re.I)
REFUND = re.compile(
    r"^(?:пожалуйста[, ]+)?(?:верните|верни|прошу вернуть|хочу вернуть|"
    r"требую возврата|оформите возврат)\s+"
    r"(?:(?:мне|мои|ошибочный|списанные)\s+)*(?:деньги|денег|средств\w*|плат[её]ж\w*|списанное)\b",
    re.I,
)
END_SERVICE = re.compile(
    r"(?:я )?(?:(?:ухожу|хочу уйти|решил[а]? уйти) (?:от вас|из мотива|к другому оператору)"
    r"|(?:хочу |решил[а]? )(?:отказаться от (?:своего )?номера|расторгнуть договор(?: с вами)?)"
    r"|(?:перехожу|хочу перейти) к другому оператору"
    r"|(?:мне )?(?:мой |этот )?номер (?:мне )?(?:уже |больше )*не нужен)"
)
BLOCK_REQUEST = re.compile(r"(?:как |хочу |прошу )?(?:заблокируй(?:те)?|заблокировать|блокнуть) (?:мой |этот )?номер")
NUMBER_ANSWER = re.compile(r"(?:он )?(?:мне )?(?:уже |больше |совсем )*не нужен")


def requests_number_retirement(request: str, state: dict | None) -> bool:
    """Однозначное волеизъявление абонента; остальные формулировки оценивает модель."""
    text = " ".join(request.casefold().split()).strip(".! ")
    if text.endswith("?"):
        return False
    about_number = bool(state and state.get("pending_question") in (BLOCK_REASON, BLOCK_OPTIONS))
    # Учитываем только утверждения абонента целиком, чтобы отрицание,
    # условие или последующее «передумал» не оформляли обращение.
    clauses = re.split(r"\s*[,.;!?]+\s*", re.sub(r"^(?:здравствуйте|пожалуйста)\b[, ]*", "", text))
    retiring = False
    for clause in clauses:
        if BLOCK_REQUEST.fullmatch(clause):
            about_number = True
        elif END_SERVICE.fullmatch(clause) or (about_number and NUMBER_ANSWER.fullmatch(clause)):
            retiring = True
        else:
            return False
    return retiring


def offer_operator(question: str, intent: int) -> dict:
    buttons = [operator(question, intent, "Абонент запросил помощь оператора.", offer=True)]
    return clarification(OPERATOR_OFFER, intent, buttons) if intent else message(OPERATOR_OFFER, buttons)


def refers_to_phone(request: str, history: list[dict]) -> bool:
    previous = last_user_message(history) if PREVIOUS_NUMBER.search(request) else ""
    return any(HIDDEN_PHONE in text or PHONE.search(text) for text in (request, previous))


def direct_reply(route: Classification, request: str, question: str, state: dict | None = None, *,
                 mentions_phone: bool = False, retiring_number: bool = False) -> dict | None:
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
