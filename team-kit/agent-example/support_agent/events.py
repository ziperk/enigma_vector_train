"""События и кнопки протокола чата."""

LOGIN = {"type": "error", "text": "Войдите в приложение заново."}
CLARIFY = {"type": "message", "text": "Что вы хотите узнать об услугах МОТИВ?"}
PROFILE_ERROR = {"type": "error", "text": "Не удалось получить данные счёта. Попробуйте позже."}
KB_ERROR = {"type": "error", "text": "База знаний сейчас недоступна."}


def message(text, buttons=()):
    return {"type": "message", "text": text, "buttons": list(buttons)}


def operator(question, intent, summary, checked=(), *, offer=False):
    details = {"summary": summary, "question": question, "checked": list(checked), "intent": intent}
    if offer:
        return {"kind": "handoff", "label": "Позвать оператора", **details}
    return {"type": "handoff", **details}
