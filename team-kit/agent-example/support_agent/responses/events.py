"""События и кнопки протокола чата."""

LOGIN = {"type": "error", "text": "Войдите в приложение заново."}
CLARIFY = {"type": "message", "text": "Что вы хотите узнать об услугах МОТИВ?"}
RETRY_LATER = {
    "type": "message", "text": "Сейчас не удаётся обработать запрос. Попробуйте отправить его ещё раз чуть позже.",
}
PROFILE_ERROR = {"type": "error", "text": "Не удалось получить данные счёта. Попробуйте позже."}
KB_ERROR = {"type": "error", "text": "База знаний сейчас недоступна."}
ACTIVATION_LIST_TITLE = "Доступно к подключению"
DEACTIVATION_LIST_TITLE = "Подключённые услуги"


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


_REPEAT_QUESTIONS = {
    2: "Что уточнить по тарифу: стоимость, включённые пакеты или отображение в приложении?",
    4: "Уточните, что проверить в детализации: звонок, SMS или плату по тарифу.",
    5: "Подскажите, когда вы пополнили счёт и какой суммы не хватает в истории платежей.",
    6: "Уточните, хотите временно защитить номер или отказаться от него?",
    12: "Вам нужна дата последнего списания, дата следующего или условия оплаты тарифа?",
    13: "Что проверить подробнее: остаток интернета, минут или сообщений?",
    15: "Хотите проверить изменение баланса или найти конкретное списание?",
}


def avoid_repeat(event: dict, previous: str, request: str, intent: int, *, dialogue_act: str | None = None) -> dict:
    """Сравниваем с последним показанным ответом, отделяя карточку от её вступления."""
    if (not previous or event["type"] not in {"card", "message"}
            or dialogue_act in {"new_request", "correction", "accept_offer"}
            or event.get("dialogue_state", {}).get("pending_question")):
        return event
    text = " ".join(request.casefold().split())
    if any(phrase in text for phrase in ("ещё раз", "еще раз", "повтори", "снова", "покажи повторно")):
        return event
    if event["type"] == "card":
        body = "\n".join([event["title"], *(f"{row['label']}: {row['value']}" for row in event["rows"])])
        # История может содержать вступление, заголовок, строки карточки и следующий вопрос.
        duplicate = f"\n{body}\n" in f"\n{previous}\n"
    else:
        duplicate = " ".join(previous.split()) == " ".join(event["text"].split())
    if not duplicate:
        return event
    if intent == 12 and event["type"] == "card" and text.strip(" .!?") == "по тарифу":
        if any(row["label"] == "Последнее списание" for row in event["rows"]):
            return {**event, "text": "Показанная дата относится к последнему списанию абонентской платы по вашему тарифу."}
    # Совпадение актуальных данных с прошлым ответом само по себе не повод скрывать их.
    if dialogue_act != "unanswered":
        return event
    if event["type"] == "card" and event["title"] == ACTIVATION_LIST_TITLE:
        return message("Выберите услугу из списка выше. По кнопке откроются условия подключения.")
    if event["type"] == "card" and event["title"] == DEACTIVATION_LIST_TITLE:
        return message("Выберите кнопку «Отключить» для нужной услуги в списке выше. Затем можно указать причину и подтвердить отключение.")
    question = _REPEAT_QUESTIONS.get(intent, "Какую деталь нужно уточнить по этому вопросу?")
    if event["type"] == "message" and question == previous:
        question = "Подскажите, какого результата вы хотите, чтобы я мог проверить нужные данные."
    return message(question)
