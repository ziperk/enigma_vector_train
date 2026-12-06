"""HTTP API независимого агента МОТИВ."""

import asyncio
import json
from contextlib import aclosing, asynccontextmanager
from typing import Annotated, Literal

import httpx
from fastapi import FastAPI, Header, HTTPException, Request
from fastapi.middleware.cors import CORSMiddleware
from fastapi.responses import JSONResponse, StreamingResponse
from pydantic import BaseModel, ConfigDict, Field

from cache import StandCache
from privacy import bearer, redact
from settings import Settings
from stand import LoginRequired
from workflow import LOGIN, Dependencies, is_guard_notice, run


class Turn(BaseModel):
    model_config = ConfigDict(str_strip_whitespace=True)

    role: Literal["user", "assistant"]
    content: str = Field(min_length=1, max_length=8000)


class ChatIn(BaseModel):
    model_config = ConfigDict(str_strip_whitespace=True)

    message: str = Field(min_length=1, max_length=4000)
    history: list[Turn] = Field(default_factory=list, max_length=200)


class HandoffIn(BaseModel):
    model_config = ConfigDict(str_strip_whitespace=True)

    summary: str = Field(min_length=1, max_length=4000)
    question: str = Field(default="", max_length=2000)
    checked: list[Annotated[str, Field(max_length=150)]] = Field(default_factory=list, max_length=15)
    intent: str = Field(default="0", max_length=30)
    history: list[Turn] = Field(default_factory=list, max_length=16)


class ProfileRefreshIn(BaseModel):
    event: Literal["service_confirmed", "payment_paid"]
    action_id: str = Field(min_length=1, max_length=160)


@asynccontextmanager
async def lifespan(app: FastAPI):
    app.state.settings = Settings.from_env()
    app.state.cache = StandCache()
    async with httpx.AsyncClient(timeout=10) as client:
        app.state.client = client
        yield


app = FastAPI(title="МОТИВ · LangGraph", lifespan=lifespan)
app.add_middleware(CORSMiddleware, allow_origins=["*"], allow_methods=["*"], allow_headers=["*"])


@app.post("/chat")
async def chat(body: ChatIn, request: Request, authorization: str = Header("")):
    async def stream():
        token = bearer(authorization)
        if token is None:
            yield sse(LOGIN)
            return
        deps = Dependencies(request.app.state.client, request.app.state.settings, authorization, token,
                            request.app.state.cache)
        async with aclosing(run(body.message, [turn.model_dump() for turn in body.history], deps)) as events:
            async for event in events:
                yield sse(event)

    return StreamingResponse(stream(), media_type="text/event-stream",
                             headers={"Cache-Control": "no-cache", "X-Accel-Buffering": "no"})


def sse(event: dict) -> str:
    return f"data: {json.dumps(event, ensure_ascii=False)}\n\n"


@app.post("/chat/profile/refresh")
async def refresh_profile(body: ProfileRefreshIn, request: Request, authorization: str = Header("")):
    token = bearer(authorization)
    if token is None:
        raise HTTPException(401, LOGIN["text"])
    try:
        refreshed = await request.app.state.cache.refresh_profile(
            request.app.state.client, request.app.state.settings.stand_url, authorization, token,
            event=body.event, action_id=body.action_id,
        )
    except LoginRequired:
        raise HTTPException(401, LOGIN["text"]) from None
    if not refreshed:
        raise HTTPException(503, "Не удалось обновить профиль.")
    return {"ok": True}


def handoff_summary(summary: str, history: list[Turn], token: str) -> str:
    summary = redact(summary, token) or "Абонент просит помощи оператора."
    heading = "\n\nПоследние реплики:\n"
    recent = []
    remaining = 4000 - min(1200, len(summary)) - len(heading)
    for turn in reversed(history):
        if is_guard_notice(turn.role, turn.content) or not (content := redact(turn.content, token)):
            continue
        role = "Абонент" if turn.role == "user" else "Ассистент"
        line = f"{role}: {content}"
        if len(line) > remaining:
            if not recent:
                recent.append(line[:remaining - 1].rstrip() + "…")
            break
        recent.append(line)
        remaining -= len(line) + 1
    if not recent:
        return summary[:4000]
    return summary[:1200] + heading + "\n".join(reversed(recent))


@app.post("/chat/handoff")
async def handoff(body: HandoffIn, request: Request, authorization: str = Header("")):
    token = bearer(authorization)
    if token is None:
        raise HTTPException(401, LOGIN["text"])
    url = request.app.state.settings.stand_url
    if not url:
        raise HTTPException(503, "Стенд не настроен.")
    payload = {
        "summary": handoff_summary(body.summary, body.history, token),
        "question": redact(body.question, token),
        "checked": [redact(item, token) for item in body.checked],
        "intent": body.intent if body.intent.isascii() and body.intent.isdecimal() else "0",
    }
    try:
        async with asyncio.timeout(6):
            response = await request.app.state.client.post(f"{url}/handoff", json=payload,
                                                           headers={"Authorization": authorization})
            data = response.json()
    except (TimeoutError, httpx.HTTPError, httpx.InvalidURL, ValueError, RecursionError):
        raise HTTPException(502, "Не удалось получить подтверждение от оператора.") from None
    return JSONResponse(data, status_code=response.status_code)


@app.post("/chat/proactive")
async def proactive():
    return None


@app.get("/health")
async def health():
    return {"ok": True}
