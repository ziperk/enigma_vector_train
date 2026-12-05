"""События и кнопки протокола чата."""

LOGIN = {"type": "error", "text": "Войдите в приложение заново."}
CLARIFY = {"type": "message", "text": "Что вы хотите узнать об услугах МОТИВ?"}
RETRY_LATER = {
    "type": "message", "text": "Сейчас не удаётся обработать запрос. Попробуйте отправить его ещё раз чуть позже.",
}
PROFILE_ERROR = {"type": "error", "text": "Не удалось получить данные счёта. Попробуйте позже."}
KB_ERROR = {"type": "error", "text": "База знаний сейчас недоступна."}


def message(text, buttons=()):
    return {"type": "message", "text": text, "buttons": list(buttons)}


def clarification(text, intent, buttons=(), *, pending_question=None):
    return {
        **message(text, buttons),
        "dialogue_state": {"active_intent": intent, "pending_question": pending_question or text},
    }


def operator(question, intent, summary, checked=(), *, offer=False):
    details = {"summary": summary, "question": question, "checked": list(checked), "intent": intent}
    if offer:
        return {"kind": "handoff", "label": "Позвать оператора", **details}
    return {"type": "handoff", **details}
