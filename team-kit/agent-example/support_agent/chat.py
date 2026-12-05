"""Обработка реплики и последовательность событий чата."""

import re
from collections.abc import AsyncIterator
from time import monotonic

import httpx

from classifier import ClassificationUnavailable, classify, model_context

from .events import CLARIFY, LOGIN
from .routing import direct_reply
from .stand import lookup, lookup_status


async def handle(request: str, history: list[dict[str, str]], authorization: str) -> AsyncIterator[dict]:
    deadline = monotonic() + 6
    auth = re.fullmatch(r"(?i)Bearer +([A-Za-z0-9._~+/=-]+)", authorization)
    if not auth:
        yield LOGIN
        return

    yield {"type": "status", "label": "Определяю тему обращения…"}
    context = model_context(request, history, auth[1])
    async with httpx.AsyncClient(timeout=5) as client:
        try:
            route = await classify(client, context, deadline=deadline)
        except ClassificationUnavailable:
            yield CLARIFY
            return

        event = direct_reply(route, request, history, context["message"])
        if event is None:
            yield {"type": "status", "label": lookup_status(route.intent_id)}
            event = await lookup(client, route.intent_id, request, context, authorization, deadline)
            if event["type"] == "error":
                yield event
                return
        yield {**event, "classification": route.model_dump()}
