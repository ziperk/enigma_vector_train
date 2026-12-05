"""Кэш профиля и фрагментов справки в пределах сессии абонента."""

import asyncio
import base64
import hashlib
import json
import logging
import re
from collections import OrderedDict
from contextlib import asynccontextmanager
from dataclasses import dataclass, field
from time import time

import httpx

from stand import KB_LIMIT, LoginRequired, Profile, get_profile, search_knowledge


logger = logging.getLogger("uvicorn.error")
WORDS = re.compile(r"[^\W_]+")
ENDING = re.compile(r"(иями|ями|ами|ого|его|ому|ему|ыми|ими|ой|ый|ий|ая|яя|ое|ее|ов|ев|ы|и|а|я|е|у|ю|й)$")
STOP = set("а и в во на для про с со из по к от у об о это я вы мне меня мой как какой какая какие "
           "что где за ли подскажите пожалуйста узнать хочу можно условия мотив".split())
EXACT_ONLY = re.compile(r"\d|\b(?:не|нет|без|кроме|только|или|вместо|исключая)\b")


def terms(text: str) -> frozenset[str]:
    return frozenset(ENDING.sub("", word) if len(word) >= 5 else word
                     for word in WORDS.findall(text.casefold().replace("ё", "е")) if word not in STOP)


def fragments(*groups: dict, limit: int = KB_LIMIT) -> dict:
    rows = list(dict.fromkeys((row["label"], row["value"]) for group in groups for row in group.values()))
    return {f"source_{i}": {"label": label, "value": value}
            for i, (label, value) in enumerate(rows[:limit], 1)}


def expired(token: str) -> bool:
    # Срок в JWT ограничивает использование снимка. Токен проверяет сам стенд.
    parts = token.split(".")
    if len(parts) != 3:
        return False
    try:
        payload = parts[1] + "=" * (-len(parts[1]) % 4)
        expires = json.loads(base64.urlsafe_b64decode(payload))["exp"]
        return type(expires) in (int, float) and expires <= time()
    except (ValueError, KeyError, TypeError, RecursionError):
        return False


@dataclass
class KnowledgeBatch:
    rows: dict
    query_terms: frozenset[str]
    fragment_terms: list[frozenset[str]]


@dataclass
class Session:
    lock: asyncio.Lock = field(default_factory=asyncio.Lock)
    users: int = 0
    profile: Profile | None = None
    knowledge: OrderedDict[str, KnowledgeBatch] = field(default_factory=OrderedDict)
    updates: OrderedDict[bytes, None] = field(default_factory=OrderedDict)

    def cached_sources(self, query: str) -> dict | None:
        if entry := self.knowledge.get(query):
            self.knowledge.move_to_end(query)
            return fragments(entry.rows)
        if EXACT_ONLY.search(query):
            return None
        query_terms = terms(query)
        if len(query_terms) < 2:
            return None
        matches = {}
        for key, entry in reversed(self.knowledge.items()):
            if EXACT_ONLY.search(key) or query_terms != entry.query_terms:
                continue
            for row, row_terms in zip(entry.rows.values(), entry.fragment_terms):
                if query_terms <= row_terms:
                    matches[(row["label"], row["value"])] = row
        return fragments(matches) if matches else None

    def store_sources(self, query: str, rows: dict) -> None:
        previous = self.knowledge.get(query)
        rows = fragments(rows, previous.rows if previous else {}, limit=20)
        self.knowledge[query] = KnowledgeBatch(
            rows, terms(query), [terms(row["label"] + " " + row["value"]) for row in rows.values()],
        )
        self.knowledge.move_to_end(query)
        if len(self.knowledge) > 48:
            self.knowledge.popitem(last=False)


class StandCache:
    def __init__(self) -> None:
        self.sessions: OrderedDict[bytes, Session] = OrderedDict()

    @asynccontextmanager
    async def session(self, stand_url: str, token: str):
        scope = hashlib.sha256(f"{stand_url}\0{token}".encode()).digest()
        if expired(token):
            self.sessions.pop(scope, None)
            raise LoginRequired
        entry = self.sessions.setdefault(scope, Session())
        self.sessions.move_to_end(scope)
        entry.users += 1
        try:
            async with entry.lock:
                try:
                    if expired(token):
                        raise LoginRequired
                    yield entry
                except LoginRequired:
                    entry.profile = None
                    entry.knowledge.clear()
                    entry.updates.clear()
                    raise
        finally:
            entry.users -= 1
            if len(self.sessions) > 64:
                for key in list(self.sessions):
                    if not self.sessions[key].users:
                        del self.sessions[key]
                        if len(self.sessions) <= 64:
                            break

    async def profile(self, client: httpx.AsyncClient, url: str, authorization: str, token: str) -> Profile | None:
        async with self.session(url, token) as entry:
            if entry.profile is not None:
                logger.info("profile source=cache")
                return entry.profile
            logger.info("profile source=stand")
            entry.profile = await get_profile(client, url, authorization, token)
            return entry.profile

    async def refresh_profile(self, client: httpx.AsyncClient, url: str, authorization: str, token: str,
                              *, event: str, action_id: str) -> bool:
        update = hashlib.sha256(f"{event}\0{action_id}".encode()).digest()
        async with self.session(url, token) as entry:
            if update in entry.updates:
                return True
            # После подтверждения старый снимок уже недостоверен даже при ошибке GET.
            entry.profile = None
            entry.profile = await get_profile(client, url, authorization, token)
            if entry.profile is None:
                return False
            entry.updates[update] = None
            if len(entry.updates) > 128:
                entry.updates.popitem(last=False)
            logger.info("profile source=stand event=%s", event)
            return True

    async def knowledge(self, client: httpx.AsyncClient, url: str, authorization: str, token: str, query: str,
                        *, refresh: bool = False) -> tuple[dict | None, bool]:
        key = " ".join(query.casefold().split())
        async with self.session(url, token) as entry:
            if not refresh and (rows := entry.cached_sources(key)) is not None:
                logger.info("knowledge source=cache")
                return rows, True
            logger.info("knowledge source=stand")
            rows = await search_knowledge(client, url, authorization, query, token)
            if rows:
                entry.store_sources(key, rows)
                return fragments(entry.knowledge[key].rows), False
            return rows, False
