"""SSE-бэкенд локального чата МОТИВ с классификацией через Jev."""
import json
import logging
import os

import httpx
from fastapi import FastAPI, Header
from fastapi.middleware.cors import CORSMiddleware
from fastapi.responses import StreamingResponse
from pydantic import BaseModel

from classifier import SENSITIVE_TEXT, classify

JEV_BASE_URL = os.getenv("JEV_BASE_URL", "").rstrip("/")
JEV_API_KEY = os.getenv("JEV_API_KEY", "")
JEV_MODEL = os.getenv("JEV_MODEL", "jev-latest")
LOGGER = logging.getLogger(__name__)

STAND_URL = os.getenv("STAND_URL", "http://localhost:8080").rstrip("/")
# Модель — ваша, любая с OpenAI-совместимым интерфейсом (организаторы модель не выдают).
# Меняется тремя переменными в .env: адрес API (…/v1), ключ и имя модели.
LLM_BASE_URL = os.getenv("LLM_BASE_URL", "").rstrip("/")
LLM_API_KEY = os.getenv("LLM_API_KEY", "")
LLM_MODEL = os.getenv("LLM_MODEL", "")

app = FastAPI(title="Пример агента")
app.add_middleware(CORSMiddleware, allow_origins=["*"], allow_methods=["*"], allow_headers=["*"])


class ChatIn(BaseModel):
    message: str
    history: list[dict] = []


def sse(ev: dict) -> str:
    return f"data: {json.dumps(ev, ensure_ascii=False)}\n\n"


async def stand(method: str, path: str, token: str, **kw) -> dict:
    async with httpx.AsyncClient(base_url=STAND_URL, timeout=15) as c:
        r = await c.request(method, path, headers={"Authorization": token}, **kw)
        r.raise_for_status()
        return r.json()


async def handle_jev(msg: ChatIn):
    yield {"type": "status", "label": "Определяю тему обращения…"}
    try:
        classification = await classify(JEV_BASE_URL, JEV_API_KEY, JEV_MODEL, msg.message, msg.history)
    except (TimeoutError, httpx.HTTPError, ValueError) as exc:
        status = exc.response.status_code if isinstance(exc, httpx.HTTPStatusError) else None
        LOGGER.warning("Jev classification failed: %s (HTTP status: %s)", type(exc).__name__, status)
        yield {"type": "message", "text": "Уточните, пожалуйста, с каким вопросом по услугам МОТИВ помочь?"}
        return

    if classification["topic"] == "off_topic":
        reply = "Я помогаю с мобильной связью и услугами МОТИВ. Есть вопрос по этим темам?"
    elif classification["topic"] == "unclear" or classification["decision"] == "clarify":
        reply = "Уточните, пожалуйста, с каким вопросом по услугам МОТИВ помочь?"
    elif classification["intent_id"] == 6 and classification["decision"] == "handoff":
        yield {
            "type": "handoff",
            "question": SENSITIVE_TEXT.sub("[скрыто]", msg.message),
            "summary": "Обращение о блокировке или отказе от номера. Уточните причину и обсудите условия обслуживания.",
        }
        return
    elif classification["intent_id"] == 6 and classification["decision"] == "self":
        reply = (
            "При потере или краже телефона временно заблокируйте номер через "
            "[личный кабинет МОТИВ](https://info.motivtelecom.ru/). "
            "Если телефон нашёлся, запросите снятие временной блокировки "
            "через официальный канал МОТИВ и подтвердите, что номер принадлежит вам."
        )
    elif classification["decision"] == "handoff":
        reply = "Для решения этого вопроса нужна помощь оператора."
    else:
        reply = "Я определил тему обращения. В этой версии чата доступна классификация запроса."

    yield {"type": "message", "text": reply, "classification": classification}


async def handle(msg: ChatIn, token: str):
    if JEV_BASE_URL:
        async for event in handle_jev(msg):
            yield event
        return

    yield {"type": "status", "label": "Получаю данные абонента…"}
    profile = await stand("GET", "/profile", token)
    yield {"type": "status", "label": "Ищу в базе знаний…"}
    kb = await stand("GET", "/kb/search", token, params={"q": msg.message, "limit": 1})
    top = kb["results"][0] if kb["results"] else None
    yield {"type": "status", "label": "Формулирую ответ…"}
    answer = await llm([
        {"role": "system", "content": "Ты ассистент поддержки оператора Мотив. Отвечай кратко, по-русски, "
                                      "только по тексту статьи."},
        {"role": "user", "content": f"Статья: {top['text'] if top else 'нет'}\n\nВопрос абонента: {msg.message}"},
    ])
    # ВНИМАНИЕ: модель иногда отвечает чушью (китайский текст, обрыв, зацикливание, чужие цифры…).
    # Здесь ответ показывается как есть — проверить его и не пропустить мусор к абоненту — ваша задача.
    yield {"type": "message", "text": (
        f"Это пример агента. Абонент: **{profile['owner']['full_name']}**. "
        f"Статья: «{top['title'] if top else 'не найдена'}».\n\n{answer}")}


async def llm(messages: list[dict]) -> str:
    """Вызов вашей модели (OpenAI-совместимый /chat/completions). Замените, если у модели другой API."""
    if not LLM_BASE_URL or not LLM_MODEL:
        raise RuntimeError("Модель не настроена: задайте LLM_BASE_URL, LLM_API_KEY и LLM_MODEL в .env")
    headers = {"Authorization": f"Bearer {LLM_API_KEY}"} if LLM_API_KEY else {}
    try:
        async with httpx.AsyncClient(base_url=LLM_BASE_URL, timeout=120) as c:
            r = await c.post("/chat/completions", headers=headers,
                             json={"model": LLM_MODEL, "messages": messages, "temperature": 0.2})
            r.raise_for_status()
            return r.json()["choices"][0]["message"]["content"] or ""
    except httpx.HTTPStatusError as e:
        raise RuntimeError(f"Модель ответила ошибкой {e.response.status_code}: {e.response.text[:200]}") from e
    except httpx.HTTPError as e:
        raise RuntimeError(f"Не удалось обратиться к модели ({LLM_BASE_URL}): {e}") from e


@app.post("/chat")
async def chat(body: ChatIn, authorization: str = Header(...)):
    async def stream():
        try:
            async for ev in handle(body, authorization):
                yield sse(ev)
        except httpx.HTTPStatusError as e:   # ошибка стенда (ошибки модели приходят как RuntimeError из llm())
            yield sse({"type": "error", "text": f"Стенд ответил ошибкой: {e.response.text[:200]}"})
        except Exception as e:  # noqa: BLE001
            yield sse({"type": "error", "text": f"Ошибка агента: {e}"})
    return StreamingResponse(stream(), media_type="text/event-stream")


@app.post("/chat/proactive")
async def proactive(authorization: str = Header(...)):
    return None   # верните {"title", "text", "message", "button"}, чтобы показать плашку на главной


@app.get("/health")
def health():
    return {"ok": True}
