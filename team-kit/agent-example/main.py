"""Чат МОТИВ. Для Jev задайте LLM_BASE_URL=https://api.typesafe.ai/v1,
LLM_MODEL=jev-latest и LLM_API_KEY в team-kit/.env при запуске Compose.
"""
import json
from typing import Literal

from fastapi import FastAPI, Header
from fastapi.middleware.cors import CORSMiddleware
from fastapi.responses import StreamingResponse
from pydantic import BaseModel, ConfigDict, Field

from scenarios import handle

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
