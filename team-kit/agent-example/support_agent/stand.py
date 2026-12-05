"""Чтение профиля и поиск справки с токеном абонента."""

import asyncio
import base64
import hashlib
import json
import logging
import math
import re
import os
from decimal import Decimal, DecimalException
from time import monotonic, time

import httpx
from starlette.background import BackgroundTasks

from .classification_prompt import last_user_message
from .events import KB_ERROR, LOGIN, PROFILE_ERROR
from .kb_index import KnowledgeIndex
from .knowledge import KB_TOPICS, kb_card, validated_articles
from .subscriber import PROFILE_INTENTS, profile_event


STAND_URL = os.getenv("STAND_URL", "http://localhost:8080").rstrip("/")
logger = logging.getLogger("uvicorn.error")


async def transfer_to_operator(payload: dict, authorization: str) -> tuple[int, dict]:
    try:
        async with httpx.AsyncClient(timeout=5) as client:
            response = await asyncio.wait_for(
                client.post(f"{STAND_URL}/handoff", headers={"Authorization": authorization}, json=payload),
                timeout=5,
            )
        data = response.json()
    except (TimeoutError, httpx.HTTPError, httpx.InvalidURL, ValueError):
        return 502, {"message": "Стенд не подтвердил передачу обращения."}
    if response.is_redirect or not isinstance(data, dict) or (response.is_success and not data.get("ticket_id")):
        return 502, {"message": "Стенд не подтвердил передачу обращения."}
    return response.status_code, data


def lookup_status(intent: int) -> str:
    return "Ищу в базе знаний…" if intent in KB_TOPICS else PROFILE_INTENTS[intent]


def kb_search_text(context: dict, intent: int) -> str:
    question = context["message"]
    if intent == 10 and re.fullmatch(r"(?:а (?:если )?)?(?:во?|на) [а-яё-]+(?: [а-яё-]+){0,2}[?.!]?", question, re.I):
        return question
    if len(question.split()) <= 4:
        previous = last_user_message(context["history"])
        if previous and previous.casefold() != question.casefold():
            return f"{question} {previous}"
    return question


def cache_scope(authorization: str) -> str | None:
    # Только стенд проверяет подпись. exp ограничивает использование уже подтверждённой выдачи.
    try:
        scheme, token = authorization.split()
        if scheme.casefold() != "bearer":
            return None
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


async def lookup(
    client: httpx.AsyncClient, intent: int, request: str, context: dict,
    authorization: str, deadline: float, *, kb_index: KnowledgeIndex | None = None,
    background: BackgroundTasks | None = None, last_charge: bool = False,
) -> dict:
    headers = {"Authorization": authorization}
    question = context["message"]
    in_kb = intent in KB_TOPICS
    error = KB_ERROR if in_kb else PROFILE_ERROR
    path = "/kb/search" if in_kb else "/profile"
    started = monotonic()
    try:
        if started >= deadline:
            raise TimeoutError
        async with asyncio.timeout(deadline - started):
            params = None
            if in_kb:
                scope = cache_scope(authorization) if kb_index is not None else None
                generation = kb_index.generation if scope is not None else 0
                query = kb_search_text(context, intent)
                if len(query) > 500 or "[скрыто]" in query:
                    scope = None
                if scope is not None:
                    try:
                        cached = await asyncio.to_thread(kb_index.search, scope, intent, query)
                    except Exception as exc:
                        logger.warning("kb cache search failed error_type=%s", type(exc).__name__)
                        cached = []
                    if cached:
                        event = kb_card(cached, question, intent, query=query)
                        if event["type"] == "card":
                            logger.info("kb source=cache intent=%d ms=%.1f", intent, (monotonic() - started) * 1000)
                            return event
                params = {"q": f"{KB_TOPICS[intent]} {query}"[:500], "limit": 5}
            remaining = deadline - monotonic()
            if remaining <= 0:
                raise TimeoutError
            response = await client.get(f"{STAND_URL}{path}", headers=headers, params=params, timeout=remaining)
        response.raise_for_status()
        if in_kb:
            body = response.json()
            articles = body["results"] if isinstance(body, dict) else body
            if not isinstance(articles, list):
                raise ValueError("Ожидался список результатов поиска")
            sources = validated_articles(articles)
            if sources and scope is not None and background is not None:
                background.add_task(index_after_response, kb_index, scope, intent, query, sources, generation)
            logger.info("kb source=stand intent=%d ms=%.1f", intent, (monotonic() - started) * 1000)
            return kb_card(sources, question, intent, query=query)
        return profile_event(intent, response.json(parse_float=Decimal), request, question, last_charge=last_charge)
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
