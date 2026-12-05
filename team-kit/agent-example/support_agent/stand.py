"""Чтение профиля и поиск справки с токеном абонента в пределах дедлайна чата."""

import asyncio
import os
from decimal import Decimal, DecimalException
from time import monotonic

import httpx

from .classification_prompt import last_user_message
from .events import KB_ERROR, LOGIN, PROFILE_ERROR
from .knowledge import KB_TOPICS, kb_card
from .subscriber import PROFILE_INTENTS, profile_event


STAND_URL = os.getenv("STAND_URL", "http://localhost:8080").rstrip("/")


def lookup_status(intent: int) -> str:
    return "Ищу в базе знаний…" if intent in KB_TOPICS else PROFILE_INTENTS[intent]


def kb_query(intent: int, context: dict) -> str:
    question = context["message"]
    query = f"{KB_TOPICS[intent]} {question}"
    if len(question.split()) <= 4:
        previous = last_user_message(context["history"])
        if previous:
            query += f" {previous}"
    return query[:500]


async def lookup(
    client: httpx.AsyncClient, intent: int, request: str, context: dict,
    authorization: str, deadline: float,
) -> dict:
    headers = {"Authorization": authorization}
    question = context["message"]
    in_kb = intent in KB_TOPICS
    error = KB_ERROR if in_kb else PROFILE_ERROR
    try:
        path = "/kb/search" if in_kb else "/profile"
        params = {"q": kb_query(intent, context), "limit": 5} if in_kb else None
        response = await asyncio.wait_for(
            client.get(f"{STAND_URL}{path}", headers=headers, params=params), deadline - monotonic(),
        )
        response.raise_for_status()
        if in_kb:
            return kb_card(response.json()["results"], question, intent)
        return profile_event(intent, response.json(parse_float=Decimal), request, question)
    except httpx.HTTPStatusError as exc:
        return LOGIN if exc.response.status_code == 401 else error
    except (TimeoutError, httpx.HTTPError, httpx.InvalidURL, ValueError, KeyError,
            TypeError, AttributeError, DecimalException):
        return error
