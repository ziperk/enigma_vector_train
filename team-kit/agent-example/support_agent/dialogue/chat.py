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
from ..stand import lookup
from ..subscriber.internet import INTERNET_INTENTS
from ..tools.catalog import TOOLS, ToolInput
from ..tools.replies import conversation_reply, direct_reply, offer_operator
from .diagnosis import OPERATOR_REQUEST, STILL_BROKEN, diagnosis_handoff, previous_diagnosis, seal_diagnosis
from .orchestration import CLARIFY_ACTION, CONTINUE_ACTION, OPERATOR_ACTION, Action, ActionResult, orchestrate
from .planning import choose_topic, resolve_turn
from .routing import known_boundary, match_explicit_route, refers_to_phone
from .state import READ_OFFERS, TOPIC_NAMES, TOPIC_QUESTIONS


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
            reply = await render_reply(model_client, event, context)
            yield {key: value for key, value in reply.items() if key != "_conversation"}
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
    token = bearer_token(authorization)
    diagnosis = previous_diagnosis(history, token) if token and not subscriber.filtered else None
    if diagnosis:
        answer = " ".join(subscriber.text.split()).strip(" .!?")
        still_broken = bool(STILL_BROKEN.fullmatch(answer))
        if still_broken or OPERATOR_REQUEST.fullmatch(answer):
            route = Classification.motif(diagnosis["intent"], "handoff")
            yield {**diagnosis_handoff(diagnosis, still_broken=still_broken), "classification": route.model_dump()}
            return
    matched = match_explicit_route(subscriber, context, history)
    if matched:
        route = matched.route
    else:
        try:
            route = await classify(model_client, context)
        except ClassificationUnavailable:
            if state and state.get("alternative_intent"):
                yield ask_for_request(state)
            else:
                yield {**RETRY_LATER, "dialogue_state": state} if state else RETRY_LATER
            return

    period = matched.charge_period if matched else None
    dialogue_act = getattr(route, "dialogue_act", None)
    plan = resolve_turn(route, state)
    continue_only = bool(plan.reply and plan.reply.get("_conversation"))
    if plan.reply is not None and not continue_only:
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
    question = context["message"]
    mentions_phone = refers_to_phone(request, history, has_charge_period=bool(period))
    event = plan.reply if continue_only else direct_reply(
        route, subscriber.text, question, state, mentions_phone=mentions_phone,
        retiring_number=bool(matched and matched.retiring_number),
    )
    if event is None or continue_only:
        lookup_context = context
        if matched and matched.selected_topic:
            lookup_context = {**context, "message": TOPIC_NAMES[route.intent_id]}
        base_route = route
        pending = state.get("pending_question") if state and state["active_intent"] == route.intent_id else None
        can_continue = route.intent_id == 5 and context.get("dialogue_state", {}).get("active_intent") == 5

        async def execute(action: Action, name: str) -> ActionResult:
            if name == CONTINUE_ACTION:
                return base_route, plan.reply or conversation_reply(base_route.intent_id, state)
            if name == OPERATOR_ACTION:
                return base_route, offer_operator(question, base_route.intent_id)
            if name == CLARIFY_ACTION:
                intent = base_route.intent_id
                return Classification.motif(intent, "clarify"), clarification(pending or TOPIC_QUESTIONS[intent], intent)
            intent = action.tool_intent
            selected = base_route if intent == base_route.intent_id else Classification.motif(intent)
            tool = TOOLS[intent]
            if tool.source == "local":
                return selected, tool.render({}, ToolInput(subscriber.text, question, intent, pending))
            async with httpx.AsyncClient(timeout=None) as subscriber_client:
                result = await lookup(subscriber_client, intent, subscriber.text, lookup_context, authorization,
                                      kb_index=kb_index, background=background, last_charge=period == "last",
                                      reference_turn=reference, scope_turn=scope_turn)
            if result["type"] != "error" and selected.decision == "self" and not subscriber.filtered:
                result = prepare_card(result, intent, question)
                if token and intent in INTERNET_INTENTS:
                    button = next(button for button in result["buttons"] if button["kind"] == "handoff")
                    result["diagnosis_ref"] = seal_diagnosis(button, token)
            return selected, result

        events = orchestrate(model_client, context, base_route, execute,
                             continue_only=continue_only, can_continue=can_continue,
                             fixed=bool(matched or subscriber.filtered or mentions_phone))
        async with aclosing(events):
            async for update in events:
                if isinstance(update, dict):
                    yield update
                else:
                    route, event = update

        if event.get("_conversation"):
            yield {**event, "classification": route.model_dump()}
            return
        if event["type"] == "error":
            yield event if event == LOGIN else {**event, "dialogue_state": {"active_intent": route.intent_id}}
            return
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
