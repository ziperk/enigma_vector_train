"""Классификация реплик через Jev SystemOne."""

import asyncio
from collections.abc import Mapping
import json
import re

import httpx


INTENTS = {
    "0": "Нет ясной цели, несколько равноправных запросов или цель вне классов 1–15",
    "1": "Мобильный интернет не работает совсем. В роуминге выбери 10, для модема или раздачи — 11",
    "2": "Узнать текущий тариф, его стоимость или состав",
    "3": "Нет мобильной сети, не работают звонки или не определяется SIM",
    "4": "Объяснить или оспорить списание, вернуть деньги за тариф или услугу",
    "5": "Пополнение или платёж не поступил на баланс",
    "6": "Узнать статус блокировки номера, заблокировать или разблокировать номер",
    "7": "Мобильный интернет работает, но медленно. В роуминге выбери 10",
    "8": "Сменить тариф или подобрать новый",
    "9": "Отключить услугу, подписку или пакет без требования возврата",
    "10": "Роуминг: условия, цены, связь или интернет в поездке за пределами домашнего региона",
    "11": "Настройки APN, модем, роутер с SIM или раздача интернета",
    "12": "Узнать, когда спишется абонплата или почему изменилась дата",
    "13": "Узнать остаток пакета или причину его исчерпания. Для покупки пакета выбери 14",
    "14": "Подключить услугу оператора, дополнительный пакет, обещанный платёж или мелодию вместо гудков (рингбэктон)",
    "15": "Узнать денежный баланс счёта",
}

TOPICS = {
    "motif": "Есть хотя бы один вопрос о тарифе, балансе, начислениях, подписке, связи или другой услуге оператора, даже без слова МОТИВ",
    "off_topic": "Вся реплика посвящена посторонней теме и в ней нет ни одного вопроса об услугах оператора",
    "unclear": "Цель пока неясна: приветствие, короткий ответ без достаточного контекста или бессвязный ввод",
}

DECISIONS = {
    "self": "Понятная цель, с которой можно начать помогать в чате: узнать данные, объяснить списание, дать справку, диагностировать, подобрать или сменить тариф, предложить услугу. Отсутствие названия нового тарифа не делает цель неясной",
    "clarify": "Неясна сама цель: приветствие, бессвязный ввод или несколько равноправных целей по услугам оператора без главной",
    "handoff": "Запрошен возврат, ручная корректировка, проверка личности или другая операция вне полномочий агента. Также явно посторонняя просьба, например посоветовать фильм",
}

QUESTIONS = {
    "topic": {
        "type": "choice",
        "instructions": "Определи тему последней реплики. Если есть часть об услугах оператора, она важнее посторонней части. «Какая завтра погода и почему у меня списали деньги?» → motif: вопрос о списании. «Какая завтра погода?» → off_topic. «Здравствуйте» → unclear.",
        "criteria": TOPICS,
    },
    "intent_id": {
        "type": "choice",
        "instructions": "Определи главную цель последней реплики с учётом истории. В смешанной реплике отбрось постороннюю часть: «Какая завтра погода и почему у меня списали деньги?» → 4. Если вопроса об услугах вообще нет или цель неясна, выбери 0.",
        "criteria": INTENTS,
    },
    "decision": {
        "type": "choice",
        "instructions": "Выбери решение по цели, а не по тому, хватает ли всех деталей для исполнения. «Хочу сменить тариф» и «Почему списали деньги?» → self. «Верните деньги» и «Посоветуй фильм» → handoff. «Здравствуйте» → clarify. В смешанной реплике оцени только часть об услугах оператора. При потере, краже или находке телефона блокировка и восстановление доступа → self. Если номер больше не нужен или абонент хочет отказаться от него, даже в форме вопроса «как заблокировать номер?» → handoff. «Как поставить рингбэктон» → self, нужна инструкция по подключению услуги.",
        "criteria": DECISIONS,
    },
}

SENSITIVE_TEXT = re.compile(
    r"\bBearer\s+\S+|\beyJ[\w-]+(?:\.[\w-]+){2}|[\w.+-]+@[\w.-]+\.[a-z]{2,}"
    r"|\b[\da-f]{8}(?:-[\da-f]{4}){3}-[\da-f]{12}\b"
    r"|(?<!\w)\+?\d(?:[ ().-]*\d){5,}(?!\w)"
    r"|\b(?:код(?:\s+из\s+(?:SMS|СМС))?|SMS|СМС)[:\s-]*\d{4,5}\b",
    re.IGNORECASE,
)


class InvalidClassification(ValueError):
    """Неполный ответ Jev или метка вне контракта."""


def model_state(message: str, history: list[dict]) -> str:
    context = [
        {"role": entry["role"], "content": SENSITIVE_TEXT.sub("[скрыто]", entry["content"][:1500])}
        for entry in history[-8:]
        if entry.get("role") in ("user", "assistant") and isinstance(entry.get("content"), str)
    ]
    return json.dumps({"history": context, "message": SENSITIVE_TEXT.sub("[скрыто]", message[:4000])}, ensure_ascii=False)


def parse_classification(payload: object) -> dict:
    if not isinstance(payload, dict) or not isinstance(payload.get("answers"), dict):
        raise InvalidClassification("Нет объекта answers")
    result = {}
    for field, question in QUESTIONS.items():
        answer = payload["answers"].get(field)
        choice = answer.get("choice") if isinstance(answer, dict) and answer.get("type") == "choice" else None
        if not isinstance(choice, str) or choice not in question["criteria"]:
            raise InvalidClassification(f"Недопустимая метка {field}")
        result[field] = int(choice) if field == "intent_id" else choice
    return result


async def classify(base_url: str, api_key: str, model: str, message: str, history: list[dict]) -> dict:
    headers = {"Authorization": f"Bearer {api_key}"} if api_key else {}
    request = {"model": model, "state": model_state(message, history), "questions": QUESTIONS}
    async with asyncio.timeout(5):
        async with httpx.AsyncClient(base_url=base_url, headers=headers) as client:
            response = await client.post("systemone", json=request)
            response.raise_for_status()
            return parse_classification(response.json())


async def classify_messages(
    messages: Mapping[str, str], *, base_url: str, api_key: str, model: str,
) -> dict[str, tuple[str, str]]:
    """Разметить сообщения по ID и вернуть пары для контрольной сверки."""
    if not base_url or not model:
        raise ValueError("Укажите JEV_BASE_URL и JEV_MODEL в team-kit/.env")

    slots = asyncio.Semaphore(3)
    async def predict_one(record_id, text):
        async with slots:
            for attempt in range(3):
                try:
                    route = await classify(base_url, api_key, model, text, [])
                    return record_id, (str(route["intent_id"]), route["decision"])
                except httpx.HTTPStatusError as error:
                    status = error.response.status_code
                    reason = f"HTTP {status}"
                    retryable = status == 429 or status >= 500
                except (httpx.TransportError, TimeoutError) as error:
                    reason = type(error).__name__
                    retryable = True
                except (ValueError, KeyError, TypeError, IndexError, httpx.InvalidURL):
                    reason = "неверная конфигурация или некорректный ответ модели"
                    retryable = False
                if not retryable or attempt == 2:
                    raise RuntimeError(f"{record_id}: {reason}") from None
                await asyncio.sleep(2 ** attempt)

    async with asyncio.TaskGroup() as tasks:
        predictions = [tasks.create_task(predict_one(record_id, text)) for record_id, text in messages.items()]
    return dict(task.result() for task in predictions)
