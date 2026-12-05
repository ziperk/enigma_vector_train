"""Обработка реплики и последовательность событий чата."""

from collections.abc import AsyncIterator
from contextlib import aclosing

import httpx
from starlette.background import BackgroundTasks

from ..classification.classifier import ClassificationUnavailable, classify
from ..classification.prompts import Classification, model_context
from ..input_guard import SubscriberMessage, bearer_token, redact_chat_text
from ..knowledge.articles import explicit_places
from ..knowledge.index import KnowledgeIndex
from ..responses.events import RETRY_LATER, CLARIFY, LOGIN, avoid_repeat, clarification
from ..responses.generator import render_reply
from ..responses.text import prepare_card
from ..stand import lookup, lookup_status
from ..subscriber.internet import INTERNET_INTENTS
from ..subscriber.operations import LAST_PAYMENT_REQUEST, SHORT_CHARGE
from ..subscriber.services import requests_promised_payment, service_status_name
from .diagnosis import OPERATOR_REQUEST, STILL_BROKEN, diagnosis_handoff, previous_diagnosis, seal_diagnosis
from .planning import choose_topic, resolve_turn, selected_read_topic
from .routing import (
    ACTIVATION_CATALOGUE, CONNECTED_SERVICES_REQUEST, DEACTIVATION_CATALOGUE, TOP_UP_REQUEST,
    charge_period, direct_reply, known_boundary, refers_to_phone, requests_number_retirement,
)
from .state import CONNECTED_SERVICES_INTENT, READ_OFFERS, TOPIC_NAMES, TOPIC_QUESTIONS, TOP_UP_INTENT


def ask_for_request(state: dict | None) -> dict:
    if state and state.get("alternative_intent"):
        plan = choose_topic(state["active_intent"], state["alternative_intent"])
        return {**plan.reply, "classification": plan.route.model_dump()}
    if state:
        intent = state["active_intent"]
        event = clarification(state.get("pending_question") or TOPIC_QUESTIONS[intent], intent)
        route = Classification.motif(intent, "clarify")
    else:
        event = CLARIFY
        route = Classification(topic="unclear", intent_id=0, decision="clarify")
    return {**event, "classification": route.model_dump()}


async def handle(request: str, history: list[dict], authorization: str,
                 kb_index: KnowledgeIndex, background: BackgroundTasks, *, model_client: httpx.AsyncClient) -> AsyncIterator[dict]:
    token = bearer_token(authorization)
    if not token:
        yield LOGIN
        return

    yield {"type": "status", "label": "Определяю тему обращения…"}
    parsed = SubscriberMessage.parse(request)
    subscriber = SubscriberMessage(redact_chat_text(parsed.text, token), parsed.filtered)
    request = redact_chat_text(request, token)
    history = [{**turn, "content": redact_chat_text(turn["content"], token)} for turn in history]
    context = model_context(subscriber, history, token)
    events = plan_turn(subscriber, request, history, context, authorization, kb_index, background,
                       model_client=model_client)
    async with aclosing(events):
        async for event in events:
            if event["type"] == "status":
                yield event
                continue
            yield await render_reply(model_client, event, context)
            return


async def plan_turn(subscriber: SubscriberMessage, request: str, history: list[dict], context: dict,
                    authorization: str, kb_index: KnowledgeIndex, background: BackgroundTasks, *,
                    model_client: httpx.AsyncClient) -> AsyncIterator[dict]:
    """Определяет факты, вопросы и разрешённые действия для финального ответа."""
    state = context.get("dialogue_state")
    previous = history[-1]["content"] if history and history[-1]["role"] == "assistant" else ""
    if not subscriber.text:
        yield ask_for_request(state)
        return
    text = " ".join(subscriber.text.split())
    token = bearer_token(authorization)
    diagnosis = previous_diagnosis(history, token) if token and not subscriber.filtered else None
    if diagnosis:
        answer = text.strip(" .!?")
        still_broken = bool(STILL_BROKEN.fullmatch(answer))
        if still_broken or OPERATOR_REQUEST.fullmatch(answer):
            route = Classification.motif(diagnosis["intent"], "handoff")
            yield {**diagnosis_handoff(diagnosis, still_broken=still_broken), "classification": route.model_dump()}
            return
    status_service = selection = route = None
    if not subscriber.filtered:
        status_service = service_status_name(text)
        selection = selected_read_topic(text, context)
        if selection:
            route = selection
        elif text == LAST_PAYMENT_REQUEST:
            route = Classification.motif(5)
        elif TOP_UP_REQUEST.fullmatch(text):
            route = Classification.motif(TOP_UP_INTENT)
        elif CONNECTED_SERVICES_REQUEST.fullmatch(text) or status_service:
            route = Classification.motif(CONNECTED_SERVICES_INTENT)
        elif ACTIVATION_CATALOGUE.fullmatch(text):
            route = Classification.motif(14, "clarify")
        elif DEACTIVATION_CATALOGUE.fullmatch(text):
            route = Classification.motif(9, "clarify")
    if route is None:
        try:
            route = await classify(model_client, context)
        except ClassificationUnavailable:
            route = None

    retiring_number = requests_number_retirement(subscriber.text, state)
    period = charge_period(subscriber.text, state, history) if not subscriber.filtered else None
    if retiring_number:
        route = Classification.motif(6, "handoff")
    elif period:
        route = Classification.motif(12)
    elif not subscriber.filtered and state and state["active_intent"] == 4 and SHORT_CHARGE.fullmatch(subscriber.text):
        route = Classification.motif(4)
    elif not subscriber.filtered and not status_service and requests_promised_payment(subscriber.text):
        route = Classification.motif(14)
    if route is None:
        if state and state.get("alternative_intent"):
            yield ask_for_request(state)
        else:
            yield {**RETRY_LATER, "dialogue_state": state} if state else RETRY_LATER
        return

    dialogue_act = getattr(route, "dialogue_act", None)
    plan = resolve_turn(route, state)
    if plan.reply is not None:
        yield {**plan.reply, "classification": plan.route.model_dump()}
        return
    route, state = plan.route, plan.state
    reference = plan.reference_turn
    # Ссылка на последний вопрос иногда требует и его собственного контекста:
    # предмет поездки мог быть назван раньше, а вид связи — только что.
    scope_turn = state.get("knowledge_turn", 0) if state and reference == 1 else 0
    # Вопрос для этого маршрута запрашивает страну. Если абонент уже её
    # указал, проверяем применимость статьи тем же способом, что и при поиске.
    if (route.topic == "motif" and route.intent_id == 10 and route.decision == "clarify"
            and not subscriber.filtered and (not state or state.get("pending_question") in (None, TOPIC_QUESTIONS[10]))
            and explicit_places(context["message"])):
        route = Classification.motif(10)
    route = known_boundary(route, subscriber.text) if not subscriber.filtered else route
    event = direct_reply(route, subscriber.text, context["message"], state,
                         mentions_phone=refers_to_phone(request, history, has_charge_period=bool(period)),
                         retiring_number=retiring_number)
    if event is None:
        yield {"type": "status", "label": lookup_status(route.intent_id)}
        lookup_context = {**context, "message": TOPIC_NAMES[route.intent_id]} if selection else context
        async with httpx.AsyncClient(timeout=None) as subscriber_client:
            event = await lookup(subscriber_client, route.intent_id, subscriber.text, lookup_context, authorization,
                                 kb_index=kb_index, background=background, last_charge=period == "last",
                                 reference_turn=reference, scope_turn=scope_turn)
        if event["type"] == "error":
            yield event if event == LOGIN else {**event, "dialogue_state": {"active_intent": route.intent_id}}
            return
        if route.decision == "self" and not subscriber.filtered:
            event = prepare_card(event, route.intent_id, context["message"])
            if token and route.intent_id in INTERNET_INTENTS:
                button = next(button for button in event["buttons"] if button["kind"] == "handoff")
                event["diagnosis_ref"] = seal_diagnosis(button, token)
    elif event["type"] == "handoff" and diagnosis and route.intent_id == diagnosis["intent"]:
        event = diagnosis_handoff(diagnosis)
    if subscriber.filtered:
        if event["type"] == "handoff" or (route.topic == "motif" and route.decision == "handoff"):
            yield ask_for_request(state or ({"active_intent": route.intent_id} if route.intent_id else None))
            return
        if event.get("buttons"):
            event = {**event, "buttons": [button for button in event["buttons"] if button["kind"] == "reply"]}
    event = avoid_repeat(event, previous, subscriber.text, route.intent_id, dialogue_act=dialogue_act)
    if route.topic == "motif" and route.intent_id and event["type"] in ("message", "card"):
        event = {"dialogue_state": {"active_intent": route.intent_id}, **event}
        offer = READ_OFFERS.get(route.intent_id)
        if offer and event.get("follow_up") == offer[0]:
            event["dialogue_state"] = {**event["dialogue_state"], "offered_step": offer[1]}
    yield {**event, "classification": route.model_dump()}
