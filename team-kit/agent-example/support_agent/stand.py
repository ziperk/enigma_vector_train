"""Чтение профиля и поиск справки с токеном абонента."""

import asyncio
import base64
import hashlib
import json
import logging
import math
import os
from decimal import Decimal, DecimalException
from time import monotonic, time

import httpx
from starlette.background import BackgroundTasks

from .input_guard import HIDDEN, bearer_token
from .knowledge.articles import KB_TOPICS, kb_card, requested_places, validated_articles
from .knowledge.index import KnowledgeIndex
from .responses.events import KB_ERROR, LOGIN, PROFILE_ERROR
from .subscriber import PROFILE_INTENTS, profile_event


STAND_URL = os.getenv("STAND_URL", "http://localhost:8080").rstrip("/")
STAND_TIMEOUT = 15.0
logger = logging.getLogger("uvicorn.error")


async def transfer_to_operator(payload: dict, authorization: str) -> tuple[int, dict]:
    try:
        async with httpx.AsyncClient(timeout=None) as client, asyncio.timeout(STAND_TIMEOUT):
            response = await client.post(f"{STAND_URL}/handoff", headers={"Authorization": authorization}, json=payload)
        data = response.json()
    except (TimeoutError, httpx.HTTPError, httpx.InvalidURL, ValueError):
        return 502, {"message": "Стенд не подтвердил передачу обращения."}
    if response.is_redirect or not isinstance(data, dict) or (response.is_success and not data.get("ticket_id")):
        return 502, {"message": "Стенд не подтвердил передачу обращения."}
    return response.status_code, data


def lookup_status(intent: int) -> str:
    return "Ищу в базе знаний…" if intent in KB_TOPICS else PROFILE_INTENTS[intent]


def kb_search_turns(context: dict, intent: int, reference_turn: int, scope_turn: int) -> tuple[tuple[int, str], ...]:
    """Модель выбирает недостающее условие из обезличенных реплик самого абонента."""
    question = context["message"]
    prior = [turn["content"] for turn in context["history"] if turn["role"] == "user"]
    turns = [(0, question)]
    if 0 < reference_turn <= len(prior) and prior[-reference_turn] != question:
        turns.append((reference_turn, prior[-reference_turn]))
    if 0 < scope_turn <= len(prior) and scope_turn != reference_turn:
        if intent != 10 or not any(requested_places([], text) for _, text in turns):
            turns.append((scope_turn, prior[-scope_turn]))
    return tuple(turns)


def cache_scope(authorization: str) -> str | None:
    # Только стенд проверяет подпись. exp ограничивает использование уже подтверждённой выдачи.
    token = bearer_token(authorization)
    if not token:
        return None
    try:
        _, payload, _ = token.split(".")
        claims = json.loads(base64.urlsafe_b64decode(payload + "=" * (-len(payload) % 4)))
        expires = claims["exp"]
        if type(expires) not in (int, float) or not math.isfinite(expires) or expires <= time():
            return None
    except (ValueError, KeyError, TypeError, RecursionError, OverflowError):
        return None
    return hashlib.sha256(f"{STAND_URL}\0{token}".encode()).hexdigest()


def index_after_response(index: KnowledgeIndex, scope: str, intent: int, query: str, articles: list[dict],
                         generation: int) -> None:
    try:
        index.store(scope, intent, query, articles, generation=generation)
    except Exception as exc:
        logger.warning("kb index failed error_type=%s", type(exc).__name__)


async def _lookup_knowledge(client: httpx.AsyncClient, intent: int, context: dict, authorization: str,
                            kb_index: KnowledgeIndex | None, background: BackgroundTasks | None,
                            reference_turn: int, scope_turn: int) -> dict:
    started = monotonic()
    question = context["message"]
    turns = kb_search_turns(context, intent, reference_turn, scope_turn)
    query = " ".join(text for _, text in turns)
    scope = cache_scope(authorization) if kb_index is not None and len(query) <= 500 and HIDDEN not in query else None
    if scope is not None:
        generation = kb_index.generation
        try:
            cached = await asyncio.to_thread(kb_index.search, scope, intent, query)
        except Exception as exc:
            logger.warning("kb cache search failed error_type=%s", type(exc).__name__)
            cached = []
        if cached:
            event = kb_card(cached, question, intent, query=query, turns=turns)
            if event["type"] == "card":
                logger.info("kb source=cache intent=%d ms=%.1f", intent, (monotonic() - started) * 1000)
                return event

    response = await client.get(f"{STAND_URL}/kb/search", headers={"Authorization": authorization},
                                params={"q": f"{KB_TOPICS[intent]} {query}"[:500], "limit": 5})
    response.raise_for_status()
    body = response.json()
    articles = body["results"] if isinstance(body, dict) else body
    if not isinstance(articles, list):
        raise ValueError("Ожидался список результатов поиска")
    sources = validated_articles(articles)
    if sources and scope is not None and background is not None:
        background.add_task(index_after_response, kb_index, scope, intent, query, sources, generation)
    logger.info("kb source=stand intent=%d ms=%.1f", intent, (monotonic() - started) * 1000)
    return kb_card(sources, question, intent, query=query, turns=turns)


async def lookup(
    client: httpx.AsyncClient, intent: int, request: str, context: dict,
    authorization: str, *, kb_index: KnowledgeIndex | None = None,
    background: BackgroundTasks | None = None, last_charge: bool = False, reference_turn: int = 0, scope_turn: int = 0,
) -> dict:
    in_kb = intent in KB_TOPICS
    error = KB_ERROR if in_kb else PROFILE_ERROR
    path = "/kb/search" if in_kb else "/profile"
    started = monotonic()
    try:
        async with asyncio.timeout(STAND_TIMEOUT):
            if in_kb:
                return await _lookup_knowledge(client, intent, context, authorization, kb_index, background,
                                               reference_turn, scope_turn)
            response = await client.get(f"{STAND_URL}/profile", headers={"Authorization": authorization})
            response.raise_for_status()
            return profile_event(intent, response.json(parse_float=Decimal), request, context["message"],
                                 last_charge=last_charge)
    except httpx.HTTPStatusError as exc:
        logger.warning("stand path=%s http_status=%s", path, exc.response.status_code)
        if exc.response.status_code in (401, 403) and kb_index is not None:
            denied_scope = cache_scope(authorization)
            if denied_scope is not None:
                kb_index.invalidate(denied_scope)
        return LOGIN if exc.response.status_code == 401 else error
    except (TimeoutError, httpx.TimeoutException):
        logger.warning("stand path=%s timeout elapsed_ms=%.0f", path, (monotonic() - started) * 1000)
        if in_kb:
            return {"type": "message", "text": "Поиск по базе знаний занял слишком много времени. Повторите вопрос, пожалуйста."}
        return error
    except (httpx.HTTPError, httpx.InvalidURL, ValueError, KeyError, TypeError, AttributeError, DecimalException) as exc:
        logger.warning("stand path=%s error_type=%s", path, type(exc).__name__)
        return error
