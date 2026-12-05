"""Чат МОТИВ. Для Jev задайте LLM_BASE_URL=https://api.typesafe.ai/v1,
LLM_MODEL=jev-latest и LLM_API_KEY в team-kit/.env при запуске Compose.
"""
import json

from fastapi import FastAPI, Header
from fastapi.middleware.cors import CORSMiddleware
from fastapi.responses import StreamingResponse

from classifier import ChatIn
from scenarios import handle

app = FastAPI(title="Агент поддержки МОТИВ")
app.add_middleware(CORSMiddleware, allow_origins=["*"], allow_methods=["*"], allow_headers=["*"])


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
