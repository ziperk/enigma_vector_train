"""HTTP API чата МОТИВ."""
import json
from contextlib import aclosing, asynccontextmanager

import httpx

from fastapi import BackgroundTasks, FastAPI, Header, HTTPException, Request
from fastapi.middleware.cors import CORSMiddleware
from fastapi.responses import JSONResponse, StreamingResponse

from ..dialogue.chat import handle
from ..input_guard import bearer_token, redact_chat_text
from ..knowledge.index import KnowledgeIndex
from ..stand import transfer_to_operator
from .schemas import ChatIn, HandoffIn


@asynccontextmanager
async def lifespan(app: FastAPI):
    app.state.kb_index = KnowledgeIndex()
    async with httpx.AsyncClient(timeout=None, limits=httpx.Limits(keepalive_expiry=60)) as models:
        app.state.model_client = models
        yield


app = FastAPI(title="Агент поддержки МОТИВ", lifespan=lifespan)
app.add_middleware(CORSMiddleware, allow_origins=["*"], allow_methods=["*"], allow_headers=["*"])


@app.post("/chat")
async def chat(body: ChatIn, request: Request, background: BackgroundTasks, authorization: str = Header("")):
    history = [turn.model_dump() for turn in body.history]

    async def stream():
        events = handle(body.message, history, authorization, request.app.state.kb_index, background,
                        model_client=request.app.state.model_client)
        async with aclosing(events):
            async for event in events:
                yield f"data: {json.dumps(event, ensure_ascii=False)}\n\n"

    return StreamingResponse(stream(), media_type="text/event-stream", background=background)


@app.post("/chat/handoff")
async def handoff(body: HandoffIn, authorization: str = Header("")):
    token = bearer_token(authorization)
    if not token:
        raise HTTPException(401, "Войдите в приложение заново.")
    payload = body.model_dump()
    payload["summary"] = redact_chat_text(body.summary, token)[:4000]
    if body.question is not None:
        payload["question"] = redact_chat_text(body.question, token)[:2000]
    if body.checked is not None:
        payload["checked"] = [redact_chat_text(item, token) for item in body.checked]
    if body.intent is not None:
        payload["intent"] = redact_chat_text(body.intent, token)
    status, data = await transfer_to_operator(payload, authorization)
    return JSONResponse(data, status_code=status)


@app.post("/chat/proactive")
async def proactive(authorization: str = Header(...)):
    return None


@app.get("/health")
def health():
    return {"ok": True}
