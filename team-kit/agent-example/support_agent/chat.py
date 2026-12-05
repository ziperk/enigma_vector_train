"""Обработка реплики и последовательность событий чата."""

import re
from collections.abc import AsyncIterator

import httpx
from starlette.background import BackgroundTasks

from classifier import ClassificationUnavailable, classify, model_context

from .classification_prompt import Classification, ContextualClassification
from .dialogue import CHARGE_TERMS_OFFER, TOPIC_QUESTIONS
from .events import RETRY_LATER, CLARIFY, LOGIN, avoid_repeat, clarification, message
from .input_guard import SubscriberMessage, redact_chat_text
from .kb_index import KnowledgeIndex
from .response_text import phrase_reply
from .routing import (
    ACTIVATION_CATALOGUE, DEACTIVATION_CATALOGUE, charge_period, direct_reply, known_boundary,
    refers_to_phone, requests_number_retirement,
)
from .stand import lookup, lookup_status
from .subscriber.operations import SHORT_CHARGE
from .subscriber.services import requests_promised_payment

CONFIRMS = re.compile(r"(?:да|давайте|конечно|расскажите|объясните|хочу(?: узнать)?)\s*[.!?]?", re.I)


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
                 kb_index: KnowledgeIndex, background: BackgroundTasks, *, deadline: float) -> AsyncIterator[dict]:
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
    previous = history[-1]["content"] if history and history[-1]["role"] == "assistant" else ""
    if not subscriber.text:
        yield ask_for_request(state)
        return
    if (not subscriber.filtered and state and state["active_intent"] == 12
            and previous.endswith(CHARGE_TERMS_OFFER) and CONFIRMS.fullmatch(subscriber.text)):
        yield {
            **message("Чтобы абонплата списалась, к дате списания на балансе должно хватать денег на тариф. "
                      "Размер абонплаты можно посмотреть в карточке тарифа, а текущий баланс — на главном экране."),
            "dialogue_state": {"active_intent": 12},
            "classification": Classification(topic="motif", intent_id=12, decision="self").model_dump(),
        }
        return
    async with httpx.AsyncClient(timeout=5) as client:
        try:
            route = await classify(client, context, deadline=deadline)
        except ClassificationUnavailable:
            route = None

        retiring_number = requests_number_retirement(subscriber.text, state)
        period = charge_period(subscriber.text, state, history) if not subscriber.filtered else None
        if retiring_number:
            route = Classification(topic="motif", intent_id=6, decision="handoff")
        elif period:
            route = Classification(topic="motif", intent_id=12, decision="self")
        elif not subscriber.filtered and state and state["active_intent"] == 4 and SHORT_CHARGE.fullmatch(subscriber.text):
            route = Classification(topic="motif", intent_id=4, decision="self")
        elif not subscriber.filtered and requests_promised_payment(subscriber.text):
            route = Classification(topic="motif", intent_id=14, decision="self")
        elif not subscriber.filtered and ACTIVATION_CATALOGUE.fullmatch(" ".join(subscriber.text.split())):
            route = Classification(topic="motif", intent_id=14, decision="clarify")
        elif not subscriber.filtered and DEACTIVATION_CATALOGUE.fullmatch(" ".join(subscriber.text.split())):
            route = Classification(topic="motif", intent_id=9, decision="clarify")
        if route is None:
            yield {**RETRY_LATER, "dialogue_state": state} if state else RETRY_LATER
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

        route = known_boundary(route, subscriber.text) if not subscriber.filtered else route
        event = direct_reply(route, subscriber.text, context["message"], state,
                             mentions_phone=refers_to_phone(request, history, has_charge_period=bool(period)),
                             retiring_number=retiring_number)
        if event is None:
            yield {"type": "status", "label": lookup_status(route.intent_id)}
            event = await lookup(client, route.intent_id, subscriber.text, context, authorization, deadline,
                                 kb_index=kb_index, background=background, last_charge=period == "last")
            if event["type"] == "error":
                yield event
                return
            if not subscriber.filtered and route.decision == "self":
                event = await phrase_reply(client, event, route.intent_id, context["message"], deadline=deadline)
        if subscriber.filtered:
            if event["type"] == "handoff" or (route.topic == "motif" and route.decision == "handoff"):
                yield ask_for_request(state or ({"active_intent": route.intent_id} if route.intent_id else None))
                return
            if event.get("buttons"):
                event = {**event, "buttons": [button for button in event["buttons"] if button["kind"] == "reply"]}
        event = avoid_repeat(event, previous, subscriber.text, route.intent_id)
        if route.topic == "motif" and route.intent_id and event["type"] in ("message", "card"):
            event = {"dialogue_state": {"active_intent": route.intent_id}, **event}
        yield {**event, "classification": route.model_dump()}
