"""HTTP API чата МОТИВ."""
import asyncio
import json
from contextlib import aclosing, asynccontextmanager
from time import monotonic
from typing import Literal

import httpx

from fastapi import BackgroundTasks, FastAPI, Header, Request
from fastapi.middleware.cors import CORSMiddleware
from fastapi.responses import StreamingResponse
from pydantic import BaseModel, ConfigDict, Field

from classifier import CHAT_TIMEOUT
from support_agent.chat import handle
from support_agent.dialogue import DialogueState
from support_agent.events import RETRY_LATER
from support_agent.kb_index import KnowledgeIndex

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


@app.post("/chat/proactive")
async def proactive(authorization: str = Header(...)):
    return None


@app.get("/health")
def health():
    return {"ok": True}
