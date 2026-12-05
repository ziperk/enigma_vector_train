"""HTTP API чата МОТИВ."""
import asyncio
import json
import re
from contextlib import aclosing, asynccontextmanager
from time import monotonic
from typing import Literal

import httpx

from fastapi import BackgroundTasks, FastAPI, Header, HTTPException, Request
from fastapi.middleware.cors import CORSMiddleware
from fastapi.responses import JSONResponse, StreamingResponse
from pydantic import BaseModel, ConfigDict, Field

from classifier import CHAT_TIMEOUT
from support_agent.chat import handle
from support_agent.dialogue import DialogueState
from support_agent.events import RETRY_LATER
from support_agent.input_guard import redact_chat_text
from support_agent.kb_index import KnowledgeIndex
from support_agent.stand import transfer_to_operator

# Оставляем время до клиентского таймера на доставку SSE и отрисовку.
DELIVERY_RESERVE = 0.25
FINAL_EVENT_RESERVE = 0.1

@asynccontextmanager
async def lifespan(app: FastAPI):
    app.state.kb_index = KnowledgeIndex()
    async with httpx.AsyncClient(timeout=CHAT_TIMEOUT, limits=httpx.Limits(keepalive_expiry=60)) as models:
        app.state.model_client = models
        yield


app = FastAPI(title="Агент поддержки МОТИВ", lifespan=lifespan)
app.add_middleware(CORSMiddleware, allow_origins=["*"], allow_methods=["*"], allow_headers=["*"])


class Turn(BaseModel):
    model_config = ConfigDict(extra="forbid", strict=True, str_strip_whitespace=True)
    content: str = Field(min_length=1, max_length=8000)


class UserTurn(Turn):
    role: Literal["user"]


class AssistantTurn(Turn):
    role: Literal["assistant"]
    dialogue_state: DialogueState | None = None


class ChatIn(BaseModel):
    model_config = ConfigDict(extra="forbid", strict=True, str_strip_whitespace=True)
    message: str = Field(min_length=1, max_length=4000)
    history: list[UserTurn | AssistantTurn] = Field(default_factory=list, max_length=200)


class HandoffIn(BaseModel):
    model_config = ConfigDict(extra="forbid", strict=True, str_strip_whitespace=True)
    summary: str = Field(min_length=1, max_length=4000)
    question: str | None = Field(default=None, max_length=2000)
    checked: list[str] | None = None
    intent: str | None = None


@app.post("/chat")
async def chat(body: ChatIn, request: Request, background: BackgroundTasks, authorization: str = Header("")):
    deadline = monotonic() + CHAT_TIMEOUT - DELIVERY_RESERVE
    history = [turn.model_dump() for turn in body.history]

    async def stream():
        events = handle(body.message, history, authorization, request.app.state.kb_index, background,
                        model_client=request.app.state.model_client, deadline=deadline - FINAL_EVENT_RESERVE)
        async with aclosing(events):
            while True:
                try:
                    remaining = deadline - monotonic()
                    if remaining <= 0:
                        raise TimeoutError
                    async with asyncio.timeout(remaining):
                        event = await anext(events)
                    if monotonic() >= deadline:
                        raise TimeoutError
                except StopAsyncIteration:
                    return
                except TimeoutError:
                    event = RETRY_LATER
                yield f"data: {json.dumps(event, ensure_ascii=False)}\n\n"
                if event["type"] != "status":
                    return

    return StreamingResponse(stream(), media_type="text/event-stream", background=background)


@app.post("/chat/handoff")
async def handoff(body: HandoffIn, authorization: str = Header("")):
    auth = re.fullmatch(r"(?i)Bearer +([A-Za-z0-9._~+/=-]+)", authorization)
    if not auth:
        raise HTTPException(401, "Войдите в приложение заново.")
    payload = body.model_dump()
    payload["summary"] = redact_chat_text(body.summary, auth[1])[:4000]
    if body.question is not None:
        payload["question"] = redact_chat_text(body.question, auth[1])[:2000]
    if body.checked is not None:
        payload["checked"] = [redact_chat_text(item, auth[1]) for item in body.checked]
    if body.intent is not None:
        payload["intent"] = redact_chat_text(body.intent, auth[1])
    status, data = await transfer_to_operator(payload, authorization)
    return JSONResponse(data, status_code=status)


@app.post("/chat/proactive")
async def proactive(authorization: str = Header(...)):
    return None


@app.get("/health")
def health():
    return {"ok": True}
