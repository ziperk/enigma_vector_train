"""Чат МОТИВ. Для Jev задайте LLM_BASE_URL=https://api.typesafe.ai/v1,
LLM_MODEL=jev-latest и LLM_API_KEY в team-kit/.env при запуске Compose.
"""
import asyncio
import json
import os
import re
from decimal import Decimal, DecimalException
from typing import Literal

import httpx
from fastapi import FastAPI, Header
from fastapi.middleware.cors import CORSMiddleware
from fastapi.responses import StreamingResponse
from pydantic import BaseModel, ConfigDict, Field

from classifier import classify

STAND_URL = os.getenv("STAND_URL", "http://localhost:8080").rstrip("/")
LOGIN = {"type": "error", "text": "Войдите в приложение заново."}
CLARIFY = {"type": "message", "text": "Что вы хотите узнать об услугах МОТИВ?"}
PROFILE_ERROR = {"type": "error", "text": "Не удалось проверить баланс. Попробуйте позже."}

app = FastAPI(title="Агент поддержки МОТИВ")
app.add_middleware(CORSMiddleware, allow_origins=["*"], allow_methods=["*"], allow_headers=["*"])


class Turn(BaseModel):
    model_config = ConfigDict(extra="forbid")
    role: Literal["user", "assistant"]
    content: str = Field(max_length=8000)


class ChatIn(BaseModel):
    model_config = ConfigDict(extra="forbid", str_strip_whitespace=True)
    message: str = Field(min_length=1, max_length=4000)
    history: list[Turn] = Field(default_factory=list, max_length=200)


# В этом сценарии номера, коды и денежные суммы модели не нужны.
PHONE = re.compile(r"(?<!\d)(?:[78][\s().-]*)?9(?:[\s().-]*\d){9}(?!\d)")
SECRET = re.compile(r"(?i)bearer\s+\S+|[\w.-]+@[\w.-]+|[a-z0-9_.=-]{24,}|\d(?:[\s().-]*\d)*")


def model_context(body: ChatIn, bearer: str) -> dict:
    def clean(value: str) -> str:
        return SECRET.sub("[скрыто]", value.replace(bearer, "[скрыто]"))

    return {
        "message": clean(body.message),
        "history": [
            {"role": turn.role, "content": clean(turn.content)[-1000:]}
            for turn in body.history[-8:]
        ],
    }


def balance_card(profile: dict) -> dict:
    balances = profile["billing"]["balance"]
    if not isinstance(balances, list) or not balances:
        raise ValueError("Нет данных о балансе")
    total = Decimal(0)
    for item in balances:
        amount = Decimal(str(item["sum"]))
        if not amount.is_finite() or amount.adjusted() > 15:
            raise ValueError("Некорректная сумма")
        total += amount
    value = f"{total:.2f}".replace(".", ",") + " ₽"
    return {"type": "card", "title": "Ваш счёт", "rows": [{"label": "Баланс", "value": value}]}


async def handle(body: ChatIn, authorization: str):
    auth = re.fullmatch(r"(?i)Bearer +([A-Za-z0-9._~+/=-]+)", authorization)
    if not auth:
        yield LOGIN
        return

    yield {"type": "status", "label": "Определяю тему обращения…"}
    async with httpx.AsyncClient(timeout=5) as client:
        try:
            route = await asyncio.wait_for(classify(client, model_context(body, auth[1])), 5)
        except (httpx.HTTPError, httpx.InvalidURL, TimeoutError, ValueError, KeyError, IndexError, TypeError):
            yield CLARIFY
            return

        if route.topic == "off_topic":
            yield {"type": "message", "text": "Я помогаю с услугами МОТИВ. Могу подсказать баланс."}
        elif route.topic == "unclear" or route.decision == "clarify":
            yield CLARIFY
        elif route.decision == "self" and route.intent_id == 15:
            # Номер из текста никогда не используется для выбора профиля.
            if PHONE.search(body.message):
                yield {"type": "message", "text": "Могу проверить только ваш счёт. Спросите баланс без номера."}
                return
            yield {"type": "status", "label": "Проверяю баланс…"}
            try:
                response = await client.get(
                    f"{STAND_URL}/profile", headers={"Authorization": authorization}
                )
                response.raise_for_status()
                card = balance_card(response.json(parse_float=Decimal))
            except httpx.HTTPStatusError as exc:
                yield LOGIN if exc.response.status_code == 401 else PROFILE_ERROR
            except (httpx.HTTPError, httpx.InvalidURL, ValueError, KeyError, TypeError, DecimalException):
                yield PROFILE_ERROR
            else:
                yield card
        else:
            yield {"type": "message", "text": "Пока я могу проверить баланс вашего счёта."}


@app.post("/chat")
async def chat(body: ChatIn, authorization: str = Header("")):
    async def stream():
        async for event in handle(body, authorization):
            yield f"data: {json.dumps(event, ensure_ascii=False)}\n\n"
    return StreamingResponse(stream(), media_type="text/event-stream")


@app.post("/chat/proactive")
async def proactive(authorization: str = Header(...)):
    return None


@app.get("/health")
def health():
    return {"ok": True}
