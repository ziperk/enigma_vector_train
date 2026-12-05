"""Тема и открытый вопрос последней реплики ассистента."""

from pydantic import BaseModel, ConfigDict, Field


BLOCK_REASON = "Почему нужна блокировка номера? Телефон потерян, украден или номер вам больше не нужен?"
BLOCK_OPTIONS = "Вы хотите временно заблокировать номер для безопасности или совсем отказаться от него?"
BLOCK_DETAILS = "Что ещё вы хотите уточнить о блокировке или разблокировке номера?"
OPERATOR_OFFER = "Передать вопрос оператору?"
NO_NUMBER = "Повторите вопрос без номера."
CALLS = "Если связи всё ещё нет, укажите, работают ли входящие и исходящие звонки."
KB_DETAILS = "Уточните тариф, страну или устройство, если это важно для вопроса."
ONE_SERVICE = "Уточните, какую одну услугу нужно изменить."
SERVICE_NAME = "Уточните точное название услуги или размер пакета."
CHARGE_TERMS_OFFER = "Хотите, помогу разобраться с условиями следующего списания?"

TOPIC_QUESTIONS = {
    1: "Интернет не работает совсем или открываются отдельные сайты?",
    2: "Что вы хотите узнать о своём тарифе?",
    3: "Что именно не работает: входящие звонки, исходящие или телефон совсем не видит сеть?",
    4: "Какое списание вы хотите проверить?",
    5: "Когда вы внесли платёж и на какую сумму?",
    6: BLOCK_REASON,
    7: "Где и когда вы замечаете низкую скорость интернета?",
    8: "Какие условия для вас важны при выборе тарифа?",
    9: "Какую услугу вы хотите отключить?",
    10: "Для какой страны вас интересуют условия роуминга?",
    11: "На каком устройстве вы хотите настроить интернет?",
    12: "Вы хотите узнать дату следующего списания абонентской платы?",
    13: "Какой остаток проверить — минуты, SMS или интернет?",
    14: "Какую услугу или какой пакет вы хотите подключить?",
    15: "Что именно вы хотите узнать о балансе счёта?",
}

# В ответ абоненту могут вернуться только вопросы, которые задаёт сам агент.
_OTHER_QUESTIONS = {
    3: (CALLS,), 6: (BLOCK_OPTIONS, BLOCK_DETAILS), 8: (KB_DETAILS,), 9: (ONE_SERVICE, SERVICE_NAME),
    10: (KB_DETAILS,), 11: (KB_DETAILS,), 14: (ONE_SERVICE, SERVICE_NAME),
}


class DialogueState(BaseModel):
    model_config = ConfigDict(extra="forbid", strict=True)
    active_intent: int = Field(ge=1, le=15)
    pending_question: str | None = Field(default=None, min_length=1, max_length=500)


def turn_state(turn: dict) -> dict:
    if turn["role"] != "assistant":
        return {}
    if state := turn.get("dialogue_state"):
        intent = state["active_intent"]
        question = state.get("pending_question")
        if question in (TOPIC_QUESTIONS[intent], NO_NUMBER, OPERATOR_OFFER) or question in _OTHER_QUESTIONS.get(intent, ()):
            return {"active_intent": intent, "pending_question": question}
        return {"active_intent": intent}
    # Уже открытый чат до обновления передавал только role и content.
    if turn["content"] == BLOCK_REASON:
        return {"active_intent": 6, "pending_question": BLOCK_REASON}
    return {}


def conversation_window(history: list[dict], user_limit: int) -> list[dict]:
    """История начинается с запроса абонента и включает все последующие ответы."""
    for index in range(len(history) - 1, -1, -1):
        if history[index]["role"] == "user":
            user_limit -= 1
            if user_limit == 0:
                return history[index:]
    return history
