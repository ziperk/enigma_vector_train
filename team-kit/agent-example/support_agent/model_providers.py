"""Подключение к Jev SystemOne и к моделям с API Chat Completions."""

import json
import logging
import os
from dataclasses import dataclass, field

import httpx

from .classification_prompt import (
    CHAT_RESPONSE_FORMAT, CONTEXTUAL_CRITERIA, CONTEXTUAL_RESPONSE_FORMAT, CONTEXTUAL_RULES,
    CRITERIA, HISTORY_RULES, JEV_CHECKS, JEV_GOALS, JEV_QUESTIONS, RULES, TRUST_RULES,
    Classification, ContextualClassification,
)


logger = logging.getLogger("uvicorn.error")


class LowConfidence(ValueError):
    """Оценка Jev ниже порога для метки, определяющей маршрут чата."""


def _unique_keys(pairs: list[tuple]) -> dict:
    result = {}
    for key, value in pairs:
        if key in result:
            raise ValueError("Повтор поля в ответе модели")
        result[key] = value
    return result


def _record_usage(raw: dict, usage: dict) -> None:
    # SystemOne возвращает input/output, Chat Completions — prompt/completion.
    for name, alias in (("prompt_tokens", "input_tokens"), ("completion_tokens", "output_tokens")):
        value = raw.get(name, raw.get(alias))
        if type(value) is int and 0 <= value < 10**15:
            usage[name] = value
    details = raw.get("prompt_tokens_details")
    cached = raw.get("prompt_cache_hit_tokens")
    if cached is None and isinstance(details, dict):
        cached = details.get("cached_tokens")
    if type(cached) is int and 0 <= cached <= usage.get("prompt_tokens", -1):
        usage["cached_tokens"] = cached
    # Совместимые шлюзы возвращают usage.cost в USD, иногда явно указывают валюту.
    currency = raw.get("currency", "USD")
    cost = raw.get("cost")
    if currency == "USD" and type(cost) in (int, float) and 0 <= cost < 1e15:
        usage["cost"] = cost


def _chat_route(data: dict, schema: type[Classification]) -> Classification:
    choices = data.get("choices")
    if not isinstance(choices, list) or len(choices) != 1 or not isinstance(choices[0], dict):
        raise ValueError("Ожидался один результат классификации")
    choice = choices[0]
    reply = choice.get("message")
    if choice.get("finish_reason", "stop") != "stop" or not isinstance(reply, dict):
        raise ValueError("Модель не завершила ответ с классификацией")
    if (reply.get("role", "assistant") != "assistant" or reply.get("refusal") not in (None, "")
            or reply.get("tool_calls") not in (None, []) or reply.get("function_call") is not None):
        raise ValueError("Ожидался текстовый ответ ассистента с классификацией")
    content = reply.get("content")
    if not isinstance(content, str):
        raise ValueError("Классификация должна быть закодирована в строке JSON")
    return schema.model_validate(json.loads(content, object_pairs_hook=_unique_keys))


def _jev_route(answers: dict, criteria: dict, schema: type[Classification],
               min_confidence: float | None) -> Classification:
    if not isinstance(answers, dict) or answers.keys() != criteria.keys():
        raise ValueError("Набор ответов Jev не совпадает с заданными вопросами")
    labels = {}
    for field_name, choices in criteria.items():
        answer = answers[field_name]
        if not isinstance(answer, dict) or answer.get("type") != "choice":
            raise ValueError("Ожидался структурированный выбор Jev")
        selected = answer.get("choice")
        if not isinstance(selected, str) or selected not in choices:
            raise ValueError("Некорректная метка Jev")
        score = answer.get("confidence")
        if score is not None and (type(score) not in (int, float) or not 0 <= score <= 1):
            raise ValueError("Некорректная оценка уверенности Jev")
        labels[field_name] = selected
    number_use = labels.pop("number_use")
    authority = labels.pop("authority")
    connection_target = labels.pop("connection_target")
    intent, decision, _ = JEV_GOALS[labels["intent_id"]]
    decision_field = "intent_id" if decision is not None else "decision"
    # Дополнительные вопросы оцениваются параллельно. Используем их ответы
    # только в тех сценариях, для которых это различие меняет маршрут.
    target_intent = {"device_function": 11, "account_option": 14}.get(connection_target)
    target_changed = intent in (11, 14) and target_intent is not None and intent != target_intent
    if target_changed:
        intent = target_intent
    if intent in (4, 5, 6) and authority == "manual":
        decision, decision_field = "handoff", "authority"
    elif intent == 6 and decision != "handoff":
        if number_use == "retire":
            decision, decision_field = "handoff", "number_use"
        elif number_use in ("preserve", "inquire") and decision != "self":
            decision, decision_field = "self", "number_use"
    labels["intent_id"] = intent
    if decision is not None:
        labels["decision"] = decision
    route = schema.model_validate(labels)
    if min_confidence is not None:
        _check_confidence(route, answers, min_confidence, decision_field, target_changed)
    return route


def _check_confidence(route: Classification, answers: dict, threshold: float, decision_field: str,
                      target_changed: bool) -> None:
    fields = ["topic"]
    if isinstance(route, ContextualClassification):
        fields.append("dialogue_act")
    if route.topic == "motif":
        fields.append(decision_field)
        if target_changed:
            fields.append("connection_target")
        if decision_field != "intent_id" and route.decision != "clarify":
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
    reasoning_effort: str | None = None

    @classmethod
    def from_env(cls, prefix: str) -> "ModelProvider":
        model = os.getenv(prefix + "MODEL", "jev-latest" if prefix == "JEV_" else "")
        if prefix in ("LLM_", "FALLBACK_LLM_") and model.split("/")[-1].lower().startswith("deepseek-"):
            source = "deepseek"
        elif prefix == "FALLBACK_LLM_":
            source = "fallback_llm"
        elif model.split("/")[-1].lower().startswith("jev"):
            source = "jev"
        else:
            source = "llm"
        effort = os.getenv("DEEPSEEK_REASONING_EFFORT") if source == "deepseek" else None
        return cls(source, os.getenv(prefix + "BASE_URL", "").rstrip("/"),
                   model, os.getenv(prefix + "API_KEY", ""), effort or None)

    async def predict(self, client: httpx.AsyncClient, context: dict, usage: dict,
                      *, min_confidence: float | None = None, retry_connect: bool = True) -> Classification:
        history_rules = HISTORY_RULES if context.get("history") else ""
        if "dialogue_state" in context:
            history_rules += CONTEXTUAL_RULES
            criteria, schema, response_format = CONTEXTUAL_CRITERIA, ContextualClassification, CONTEXTUAL_RESPONSE_FORMAT
        else:
            criteria, schema, response_format = CRITERIA, Classification, CHAT_RESPONSE_FORMAT
        if self.source == "jev":
            criteria = {**criteria, **JEV_CHECKS}
            questions = {
                name: {"type": "choice", "instructions": " ".join((JEV_QUESTIONS[name], TRUST_RULES, history_rules)).strip(),
                       "criteria": choices}
                for name, choices in criteria.items()
            }
            body = {"model": self.model, "state": context, "questions": questions}
            data = await self._post(client, "systemone", body, usage)
            route = _jev_route(data["answers"], criteria, schema, min_confidence)
        else:
            body = {"model": self.model, "temperature": 0, "messages": [
                {"role": "system", "content": RULES + history_rules + response_format},
                {"role": "user", "content": json.dumps(context, ensure_ascii=False)},
            ]}
            if self.source == "deepseek":
                body["response_format"] = {"type": "json_object"}
                body["messages"][0]["content"] += (
                    " Верни плоский JSON-объект. intent_id — число, остальные поля — строки "
                    "с выбранными метками из словаря."
                )
                body["thinking"] = {"type": "enabled" if self.reasoning_effort else "disabled"}
                if self.reasoning_effort:
                    body.pop("temperature")
                    body["reasoning_effort"] = self.reasoning_effort
            data = await self._post(client, "chat/completions", body, usage,
                                    retry_connect=retry_connect and "dialogue_state" in context)
            route = _chat_route(data, schema)
        if (isinstance(route, ContextualClassification) and route.dialogue_act == "new_request"
                and route.topic != "motif" and route.intent_id != 0):
            raise ValueError("Новая тема вне услуг МОТИВ несовместима с классом услуги")
        return route

    async def _post(self, client: httpx.AsyncClient, path: str, body: dict, usage: dict,
                    *, retry_connect: bool = False) -> dict:
        if not self.base_url or not self.model:
            raise ValueError("Модель не настроена")
        headers = {"Authorization": f"Bearer {self.api_key}"} if self.api_key else {}
        url = f"{self.base_url}/{path}"
        try:
            response = await client.post(url, headers=headers, json=body)
        except (httpx.ConnectError, httpx.ConnectTimeout):
            if not retry_connect:
                raise
            # Соединение не установлено. Общий дедлайн снаружи охватывает обе попытки.
            response = await client.post(url, headers=headers, json=body)
        try:
            data = response.json(object_pairs_hook=_unique_keys)
        except (ValueError, RecursionError):
            response.raise_for_status()
            raise
        if isinstance(data, dict) and isinstance(data.get("usage"), dict):
            _record_usage(data["usage"], usage)
        response.raise_for_status()
        if not isinstance(data, dict) or data.get("error") is not None:
            raise ValueError("Некорректный ответ провайдера")
        return data


def primary_provider() -> ModelProvider:
    prefix = "LLM_" if os.getenv("LLM_BASE_URL") else "JEV_"
    return ModelProvider.from_env(prefix)


def fallback_provider(primary: ModelProvider) -> ModelProvider | None:
    if primary.source == "jev" and os.getenv("FALLBACK_LLM_BASE_URL") and os.getenv("FALLBACK_LLM_MODEL"):
        return ModelProvider.from_env("FALLBACK_LLM_")
    return None
