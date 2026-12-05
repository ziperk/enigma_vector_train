"""Подключение к Jev SystemOne и к моделям с API Chat Completions."""

import json
import logging
import os
from dataclasses import dataclass, field

import httpx

from .classification_prompt import CHAT_RESPONSE_FORMAT, CRITERIA, HISTORY_RULES, RULES, Classification


logger = logging.getLogger("uvicorn.error")


class LowConfidence(ValueError):
    """Оценка Jev ниже порога для метки, определяющей маршрут чата."""


def _jev_route(answers: dict, min_confidence: float | None) -> Classification:
    labels = {}
    for field_name, choices in CRITERIA.items():
        answer = answers[field_name]
        if answer["type"] != "choice" or answer["choice"] not in choices:
            raise ValueError("Некорректная метка Jev")
        labels[field_name] = answer["choice"]
    labels["intent_id"] = int(labels["intent_id"].removeprefix("intent_"))
    route = Classification.model_validate(labels)
    if min_confidence is not None:
        _check_confidence(route, answers, min_confidence)
    return route


def _check_confidence(route: Classification, answers: dict, threshold: float) -> None:
    fields = ["topic"]
    if route.topic == "motif":
        fields.append("decision")
        if route.decision != "clarify":
            fields.append("intent_id")
    for field_name in fields:
        score = answers[field_name].get("confidence")
        if type(score) in (int, float) and 0 <= score < threshold:
            logger.info("Jev low confidence field=%s score=%.3f threshold=%.3f",
                        field_name, score, threshold)
            raise LowConfidence(field_name)


@dataclass(frozen=True)
class ModelProvider:
    source: str
    base_url: str
    model: str
    api_key: str = field(repr=False)

    @classmethod
    def from_env(cls, prefix: str) -> "ModelProvider":
        model = os.getenv(prefix + "MODEL", "jev-latest" if prefix == "JEV_" else "")
        if prefix == "FALLBACK_LLM_":
            source = "fallback_llm"
        elif model.split("/")[-1].lower().startswith("jev"):
            source = "jev"
        else:
            source = "llm"
        return cls(source, os.getenv(prefix + "BASE_URL", "").rstrip("/"),
                   model, os.getenv(prefix + "API_KEY", ""))

    async def predict(self, client: httpx.AsyncClient, context: dict, usage: dict,
                      *, min_confidence: float | None = None) -> Classification:
        rules = RULES + HISTORY_RULES if context.get("history") else RULES
        if self.source == "jev":
            questions = {
                name: {"type": "choice", "instructions": rules, "criteria": choices}
                for name, choices in CRITERIA.items()
            }
            body = {"model": self.model, "state": context, "questions": questions}
            data = await self._post(client, "systemone", body, usage)
            return _jev_route(data["answers"], min_confidence)

        body = {"model": self.model, "temperature": 0, "messages": [
            {"role": "system", "content": rules + CHAT_RESPONSE_FORMAT},
            {"role": "user", "content": json.dumps(context, ensure_ascii=False)},
        ]}
        data = await self._post(client, "chat/completions", body, usage)
        return Classification.model_validate_json(data["choices"][0]["message"]["content"])

    async def _post(self, client: httpx.AsyncClient, path: str, body: dict, usage: dict) -> dict:
        if not self.base_url or not self.model:
            raise ValueError("Модель не настроена")
        headers = {"Authorization": f"Bearer {self.api_key}"} if self.api_key else {}
        response = await client.post(f"{self.base_url}/{path}", headers=headers, json=body)
        response.raise_for_status()
        data = response.json()
        if isinstance(data, dict) and isinstance(data.get("usage"), dict):
            for name in ("prompt_tokens", "completion_tokens", "cost"):
                value = data["usage"].get(name)
                if type(value) in (int, float) and 0 <= value < 1e15:
                    usage[name] = value
        return data


def primary_provider() -> ModelProvider:
    prefix = "LLM_" if os.getenv("LLM_BASE_URL") else "JEV_"
    return ModelProvider.from_env(prefix)


def fallback_provider(primary: ModelProvider) -> ModelProvider | None:
    if primary.source == "jev" and os.getenv("FALLBACK_LLM_BASE_URL") and os.getenv("FALLBACK_LLM_MODEL"):
        return ModelProvider.from_env("FALLBACK_LLM_")
    return None
