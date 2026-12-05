"""HTTP API чата МОТИВ."""
import json
from typing import Literal

from fastapi import FastAPI, Header
from fastapi.middleware.cors import CORSMiddleware
from fastapi.responses import StreamingResponse
from pydantic import BaseModel, ConfigDict, Field

from support_agent.chat import handle
from support_agent.dialogue import DialogueState

app = FastAPI(title="Агент поддержки МОТИВ")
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
async def chat(body: ChatIn, authorization: str = Header("")):
    history = [turn.model_dump() for turn in body.history]

    async def stream():
        async for event in handle(body.message, history, authorization):
            yield f"data: {json.dumps(event, ensure_ascii=False)}\n\n"

    return StreamingResponse(stream(), media_type="text/event-stream")


@app.post("/chat/proactive")
async def proactive(authorization: str = Header(...)):
    return None


@app.get("/health")
def health():
    return {"ok": True}
