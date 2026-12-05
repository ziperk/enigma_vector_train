"""Обработка реплики и последовательность событий чата."""

import re
from collections.abc import AsyncIterator
from time import monotonic

import httpx
from starlette.background import BackgroundTasks

from classifier import ClassificationUnavailable, classify, model_context

from .classification_prompt import Classification, ContextualClassification
from .dialogue import TOPIC_QUESTIONS
from .events import CLARIFY, LOGIN, clarification, message
from .input_guard import SubscriberMessage, redact_chat_text
from .kb_index import KnowledgeIndex
from .routing import direct_reply, refers_to_phone, requests_number_retirement
from .stand import lookup, lookup_status


def ask_for_request(state: dict | None) -> dict:
    if state:
        intent = state["active_intent"]
        event = clarification(state.get("pending_question") or TOPIC_QUESTIONS[intent], intent)
        route = Classification(topic="motif", intent_id=intent, decision="clarify")
    else:
        event = CLARIFY
        route = Classification(topic="unclear", intent_id=0, decision="clarify")
    return {**event, "classification": route.model_dump()}


async def handle(request: str, history: list[dict], authorization: str,
                 kb_index: KnowledgeIndex, background: BackgroundTasks) -> AsyncIterator[dict]:
    deadline = monotonic() + 6
    auth = re.fullmatch(r"(?i)Bearer +([A-Za-z0-9._~+/=-]+)", authorization)
    if not auth:
        yield LOGIN
        return

    parsed = SubscriberMessage.parse(request)
    subscriber = SubscriberMessage(redact_chat_text(parsed.text, auth[1]), parsed.filtered)
    request = redact_chat_text(request, auth[1])
    history = [{**turn, "content": redact_chat_text(turn["content"], auth[1])} for turn in history]
    yield {"type": "status", "label": "Определяю тему обращения…"}
    context = model_context(subscriber, history, auth[1])
    state = context.get("dialogue_state")
    if not subscriber.text:
        yield ask_for_request(state)
        return
    async with httpx.AsyncClient(timeout=5) as client:
        try:
            route = await classify(client, context, deadline=deadline)
        except ClassificationUnavailable:
            route = None

        retiring_number = requests_number_retirement(subscriber.text, state)
        if retiring_number:
            route = Classification(topic="motif", intent_id=6, decision="handoff")
        if route is None:
            if state:
                yield {**message("Не удалось разобрать последнее сообщение. Повторите его, пожалуйста."),
                       "dialogue_state": state}
            else:
                yield CLARIFY
            return

        if isinstance(route, ContextualClassification) and state and route.decision != "handoff":
            if route.dialogue_act == "close":
                yield {**message("Хорошо, закроем этот вопрос."),
                       "classification": Classification(topic="unclear", intent_id=0, decision="clarify").model_dump()}
                return
            if route.dialogue_act == "new_request":
                state = None
                context = {**context, "history": []}
            elif (route.dialogue_act == "unanswered" or route.topic != "motif"
                  or route.intent_id != state["active_intent"]):
                route = Classification(topic="motif", intent_id=state["active_intent"], decision="clarify")

        event = direct_reply(route, subscriber.text, context["message"], state,
                             mentions_phone=refers_to_phone(request, history), retiring_number=retiring_number)
        if event is None:
            yield {"type": "status", "label": lookup_status(route.intent_id)}
            event = await lookup(client, route.intent_id, subscriber.text, context, authorization, deadline,
                                 kb_index=kb_index, background=background)
            if event["type"] == "error":
                yield event
                return
        if subscriber.filtered:
            if event["type"] == "handoff" or (route.topic == "motif" and route.decision == "handoff"):
                yield ask_for_request(state or ({"active_intent": route.intent_id} if route.intent_id else None))
                return
            if event.get("buttons"):
                event = {**event, "buttons": [button for button in event["buttons"] if button["kind"] == "reply"]}
        if route.topic == "motif" and route.intent_id and event["type"] in ("message", "card"):
            event = {"dialogue_state": {"active_intent": route.intent_id}, **event}
        yield {**event, "classification": route.model_dump()}
