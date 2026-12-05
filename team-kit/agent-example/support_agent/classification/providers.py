"""Подключение к Jev SystemOne и к моделям с API Chat Completions."""

import json
import logging
import os
from dataclasses import dataclass, field

import httpx

from .prompts import (
    CHAT_RESPONSE_FORMAT, CONTEXTUAL_CRITERIA, CONTEXTUAL_RESPONSE_FORMAT, CONTEXTUAL_RULES,
    CRITERIA, HISTORY_RULES, INTENTS, JEV_CHECKS, JEV_GOALS, JEV_QUESTIONS, RULES, TRUST_RULES,
    BatchClassification, Classification, ContextualClassification,
)
from ..dialogue.planning import ACCOUNT_TOPIC_IDS, READ_TOPIC_IDS, selected_read_topic
from ..dialogue.state import READ_OFFERS, TOPIC_NAMES, choice_question
from ..knowledge.articles import KB_TOPICS
from ..tools.catalog import TOOLS


logger = logging.getLogger("uvicorn.error")
_SCOPE_CHOICES = {
    **{str(i): name for i, name in enumerate(TOPIC_NAMES) if i},
    "10": "Географическое условие: страна, регион, место пребывания вне домашней сети, условия поездки.",
    "11": "Настройка устройства или способа подключения: точка доступа, модем, роутер, сетевые параметры.",
    "none": "Нет отдельного смыслового дополнения.",
}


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


def _resolve_sources(route: Classification, state: dict) -> None:
    if not isinstance(route, ContextualClassification) or route.topic != "motif" or route.decision == "handoff":
        return
    alternate = route.alternative_intent
    if route.intent_id not in ACCOUNT_TOPIC_IDS or alternate not in KB_TOPICS:
        return
    if route.dialogue_act not in ("new_request", "followup", "ambiguous", "correction"):
        return
    # Профиль сообщает текущее состояние счёта. Условия применимости есть только в справке.
    # После выбора абонента из предложенной пары известен источник, иначе уточняем.
    if (route.dialogue_act == "correction" and route.intent_id == state.get("active_intent")
            or route.dialogue_act == "followup" and alternate == state.get("alternative_intent")):
        route.intent_id = alternate
        route.alternative_intent = None
        route.dialogue_act = "correction"
        route.decision = "self"
        return
    route.dialogue_act = "ambiguous"
    route.decision = "clarify"


def needs_focus_check(context: dict) -> bool:
    state = context.get("dialogue_state", {})
    history = context.get("history", [])
    previous = next((t["content"] for t in reversed(history) if t["role"] == "user"), None)
    if previous == context["message"]:
        return False
    active = state.get("active_intent")
    if state.get("alternative_intent") or active in ACCOUNT_TOPIC_IDS:
        return True
    return bool(active in KB_TOPICS and previous and history[-1]["role"] == "assistant"
                and not state.get("pending_question"))


def apply_focus(route: Classification, focus: int | None, state: dict) -> Classification:
    if (focus is None or not isinstance(route, ContextualClassification) or route.decision == "handoff"
            or route.dialogue_act in ("reply", "close", "accept_offer")):
        return route
    if focus == 0:
        # Абонент явно исключил справочное ограничение. Из двух распознанных целей осталась личная.
        pair = (route.intent_id, route.alternative_intent)
        if route.dialogue_act == "ambiguous" and any(candidate in KB_TOPICS for candidate in pair):
            account = next((candidate for candidate in pair if candidate in ACCOUNT_TOPIC_IDS), None)
            if account is not None:
                return route.model_copy(update={"intent_id": account, "decision": "self",
                                                "dialogue_act": "correction", "alternative_intent": None})
        return route
    previous = state["active_intent"]
    options = (previous, state.get("alternative_intent"))
    if options[1]:
        if (focus in options and focus in READ_TOPIC_IDS
                and (route.intent_id in options or route.dialogue_act in ("unanswered", "ambiguous"))):
            return route.model_copy(update={"topic": "motif", "intent_id": focus, "decision": "self",
                                            "dialogue_act": "correction", "alternative_intent": None})
    elif previous in KB_TOPICS and focus == previous and route.dialogue_act == "ambiguous":
        pair = (route.intent_id, route.alternative_intent)
        if previous in pair and any(candidate in ACCOUNT_TOPIC_IDS for candidate in pair):
            return route.model_copy(update={"intent_id": previous, "decision": "self", "dialogue_act": "followup",
                                            "reference_turn": 1, "alternative_intent": None})
    elif (previous in ACCOUNT_TOPIC_IDS and route.intent_id == previous and focus in KB_TOPICS
          and route.dialogue_act in ("correction", "new_request", "followup")):
        route = route.model_copy(update={"alternative_intent": focus})
        _resolve_sources(route, state)
    return route


def focus_clarification(focus: int | None, context: dict) -> Classification | None:
    state = context["dialogue_state"]
    previous = state["active_intent"]
    second = state.get("alternative_intent")
    if second is not None:
        if (previous != second and focus in (previous, second) and focus in READ_TOPIC_IDS
                and state.get("pending_question") == choice_question(previous, second)):
            # Используем тот же маршрут и исходный вопрос, что при нажатии кнопки выбора.
            return selected_read_topic(TOPIC_NAMES[focus], context)
        return None
    if focus in KB_TOPICS and previous in ACCOUNT_TOPIC_IDS and focus != previous:
        return ContextualClassification(topic="motif", intent_id=previous, decision="clarify",
                                        dialogue_act="ambiguous", alternative_intent=focus)
    return None


def _jev_route(answers: dict, criteria: dict, schema: type[Classification],
               min_confidence: float | None, state: dict) -> Classification:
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
    if "alternative_intent" in labels:
        alternate = labels["alternative_intent"]
        labels["alternative_intent"] = None if alternate == "none" else int(alternate)
    if "reference_turn" in labels:
        labels["reference_turn"] = int(labels["reference_turn"])
    if "dialogue_act" in labels:
        alternate = labels.get("alternative_intent")
        # Независимая оценка второго вопроса иногда увереннее выбора первой цели.
        score = answers["alternative_intent"].get("confidence")
        first_score = answers["intent_id"].get("confidence")
        second_goal = (alternate and alternate != intent and min_confidence is not None
                       and score is not None and score >= min_confidence
                       and first_score is not None and first_score < min_confidence)
        if (labels["topic"] == "motif" and intent and labels["decision"] != "handoff"
                and labels["dialogue_act"] == "new_request" and second_goal):
            labels["dialogue_act"] = "ambiguous"
    if labels.get("dialogue_act") == "ambiguous":
        labels["decision"] = "clarify"
    route = schema.model_validate(labels)
    _resolve_sources(route, state)
    if min_confidence is not None:
        _check_confidence(route, answers, min_confidence, decision_field, target_changed, state)
    return route


def _check_confidence(route: Classification, answers: dict, threshold: float, decision_field: str,
                      target_changed: bool, state: dict) -> None:
    fields = ["topic"]
    previous_intent = state.get("active_intent")
    offer = READ_OFFERS.get(previous_intent)
    accepting = (isinstance(route, ContextualClassification) and route.dialogue_act == "accept_offer"
                 and offer and state.get("offered_step") == offer[1])
    if isinstance(route, ContextualClassification):
        if (route.dialogue_act == "ambiguous" and route.topic == "motif"
                and route.intent_id and route.alternative_intent and route.alternative_intent != route.intent_id):
            # Для выбора между темами клиенту показываем только два пункта каталога.
            return
        # У первого запроса к профилю нет прежней темы, с которой его можно перепутать.
        # В обоих случаях проверяем уверенность в теме, классе и решении.
        first_lookup = previous_intent is None and route.intent_id in ACCOUNT_TOPIC_IDS
        same_lookup = route.intent_id == previous_intent and route.dialogue_act != "new_request"
        resolved_lookup = (route.topic == "motif" and route.decision == "self" and (first_lookup or same_lookup)
                           and route.dialogue_act in ("new_request", "followup", "correction"))
        if not resolved_lookup:
            fields.append("dialogue_act")
    if route.topic == "motif":
        fields.append(decision_field)
        if target_changed:
            fields.append("connection_target")
        if decision_field != "intent_id" and route.decision != "clarify":
            fields.append("intent_id")
    if accepting:
        # При согласии сервер сам выбирает ранее предложенное информационное действие.
        fields = ["dialogue_act"]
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

    async def current_focus(self, client: httpx.AsyncClient, context: dict, usage: dict) -> int | None:
        state = context["dialogue_state"]
        second = state.get("alternative_intent")
        first = state["active_intent"]
        if second:
            options = {"none": "Выбора нет, нужны обе темы или поставлена другая задача.",
                       str(first): "Первый вариант — " + TOPIC_NAMES[first],
                       str(second): "Второй вариант — " + TOPIC_NAMES[second]}
            question = ("Какой из двух предложенных вариантов абонент выбрал в этой реплике? Учитывай его "
                        "указание на порядок, приоритеты, исправления и явно отвергнутые предметы. "
                        "Явно исключённое абонентом обстоятельство не является выбранной темой.")
        elif first in KB_TOPICS:
            options = {
                str(first): "Нужна только справка по теме — " + _SCOPE_CHOICES[str(first)],
                "0": "Нужны только личные данные номера: баланс, тариф, остаток, платежи, списания или дата. Справочные условия не входят в запрос.",
                "none": "Требуются обе цели, другая помощь, или однозначный выбор невозможен.",
            }
            question = (f"Какую единственную цель выражает последнее сообщение? Последний ответ агента касался темы "
                        f"«{TOPIC_NAMES[first]}». Когда абонент указывает на предмет этой темы, поправляет трактовку "
                        "или спрашивает о её деталях, выбери справку. Если просит проверить личный показатель, выбери "
                        "профиль. Обе задачи, новый предмет поддержки, непонятный запрос или простой ответ на предложение "
                        "— none. Учитывай только то, что человек действительно спрашивает сейчас.")
        else:
            options = {
                "none": "В сообщении нет условия из справочника или абонент его явно исключил. Достаточно персональных данных либо требуется другая операция.",
                "10": "География: названная страна, регион, поездка или условия связи в конкретном месте.",
                "11": "Устройство или настройка: конкретное оборудование для связи, его параметры, подключение через него.",
                "8": "Смена плана: возможный новый тариф, сравнение доступных тарифных планов.",
            }
            question = (f"Какое из перечисленных условий содержится в просьбе абонента помимо персонального "
                        f"показателя «{TOPIC_NAMES[first]}»? Слова могут быть написаны телеграфно, без предлогов и "
                        "глаголов. Когда человек одновременно называет личный показатель и географическое место либо "
                        "оборудование, выбери соответствующее условие. Прямо отвергнутое условие исключи. "
                        "Запрос текущего показателя сам по себе, подтверждение или повтор — none.")
        questions = {"focus": {"type": "choice", "criteria": options, "instructions": question + " " + TRUST_RULES}}
        if not second and first in ACCOUNT_TOPIC_IDS:
            questions["discarded"] = {
                "type": "choice",
                "criteria": {
                    "yes": "Абонент прямо говорит, что другое обстоятельство не имеет для него значения и нужна только сумма, количество или значение из его профиля.",
                    "no": "Нет явного отказа от условия, оно может быть существенным, или поставлен иной вопрос.",
                },
                "instructions": "Игнорирует ли сам абонент в этом сообщении какое-то названное обстоятельство? "
                                "Для yes ищи непосредственное указание, что для результата оно ему неважно или он "
                                "просит исключительно свой личный показатель независимо от обстоятельства. Простое "
                                "упоминание места или оборудования рядом со словами личного показателя не исключает "
                                "интерес к условию. " + TRUST_RULES,
            }
        body = {"model": self.model, "state": {"message": context["message"]}, "questions": questions}
        data = await self._post(client, "systemone", body, usage)
        labels = {}
        for field, criteria in questions.items():
            answer = data["answers"][field]
            confidence = answer.get("confidence") if isinstance(answer, dict) else None
            if (type(confidence) not in (int, float) or not 0.5 <= confidence <= 1 or answer.get("type") != "choice"
                    or answer.get("choice") not in criteria["criteria"]):
                return None
            labels[field] = answer["choice"]
        if labels.get("discarded") == "yes":
            return 0
        if labels["focus"] == "none":
            return None
        return int(labels["focus"])

    async def predict(self, client: httpx.AsyncClient, context: dict, usage: dict,
                      *, min_confidence: float | None = None, retry_connect: bool = True,
                      interactive: bool = False) -> Classification:
        history_rules = HISTORY_RULES if context.get("history") else ""
        conversational = interactive or "dialogue_state" in context
        previous_count = sum(turn.get("role") == "user" for turn in context.get("history", []))
        state = context.get("dialogue_state", {})
        previous = state.get("active_intent")
        if conversational:
            history_rules += CONTEXTUAL_RULES
            alternative = state.get("alternative_intent")
            if (type(previous) is int and 1 <= previous < len(INTENTS) and
                    type(alternative) is int and 1 <= alternative < len(INTENTS)):
                history_rules += (f" В последнем уточнении предложены два варианта по порядку: "
                                  f"1 — {TOPIC_NAMES[previous]}, 2 — {TOPIC_NAMES[alternative]}. "
                                  "При выборе одного из них используй correction и номер соответствующего класса.")
            elif type(previous) is int and 1 <= previous < len(INTENTS):
                history_rules += (" Прежняя гипотеза агента: " + INTENTS[previous]
                                  + " Инструмент этой темы: " + TOOLS[previous].description
                                  + " Если его результат уже показан и новое чтение не требуется, "
                                    "для пояснения или уточнения выбери reply.")
            criteria, schema, response_format = CONTEXTUAL_CRITERIA, ContextualClassification, CONTEXTUAL_RESPONSE_FORMAT
        else:
            criteria, schema, response_format = CRITERIA, BatchClassification, CHAT_RESPONSE_FORMAT
        if self.source == "jev":
            criteria = {**criteria, **JEV_CHECKS}
            if conversational:
                criteria["alternative_intent"] = _SCOPE_CHOICES
                if previous_count:
                    criteria["reference_turn"] = {"0": "Реплика самодостаточна либо нет подходящей ссылки.",
                                                  **{str(i): f"Реплика user номер {i} с конца history."
                                                     for i in range(1, previous_count + 1)}}
            questions = {
                name: {"type": "choice", "instructions": " ".join((JEV_QUESTIONS[name], TRUST_RULES, history_rules)).strip(),
                       "criteria": choices}
                for name, choices in criteria.items()
            }
            if conversational:
                # Для второй оси история с прежним ответом может создать ту же ошибку, что и при первом выборе.
                questions["alternative_intent"]["instructions"] = JEV_QUESTIONS["alternative_intent"] + " " + TRUST_RULES
            body = {"model": self.model, "state": context, "questions": questions}
            data = await self._post(client, "systemone", body, usage)
            route = _jev_route(data["answers"], criteria, schema, min_confidence, context.get("dialogue_state", {}))
        else:
            body = {"model": self.model, "temperature": 0, "messages": [
                {"role": "system", "content": RULES + history_rules + response_format},
                {"role": "user", "content": json.dumps(context, ensure_ascii=False)},
            ]}
            if conversational:
                body["messages"][0]["content"] += (
                    " Сначала заполни alternative_intent по текущей фразе, затем intent_id по диалогу. "
                    + JEV_QUESTIONS["alternative_intent"].replace("выбери none", "верни null")
                    + " Условие, которое абонент прямо отбрасывает, исключи из запроса. "
                    + f" В переданной истории reference_turn может быть от 0 до {previous_count}."
                )
            if self.source == "deepseek":
                body["response_format"] = {"type": "json_object"}
                body["messages"][0]["content"] += (
                    " Верни плоский JSON-объект. Коды намерений и позиции реплик имеют тип integer. "
                    "Для категорий используй строковые метки из словаря."
                )
                body["thinking"] = {"type": "enabled" if self.reasoning_effort else "disabled"}
                if self.reasoning_effort:
                    body.pop("temperature")
                    body["reasoning_effort"] = self.reasoning_effort
            labels = await self.complete_json(client, body, usage, allow_missing_finish=True,
                                              retry_connect=retry_connect and "dialogue_state" in context)
            route = schema.model_validate(labels)
            _resolve_sources(route, context.get("dialogue_state", {}))
        if isinstance(route, ContextualClassification):
            if route.dialogue_act in ("new_request", "correction") and route.topic != "motif" and route.intent_id != 0:
                raise ValueError("Тема вне услуг МОТИВ несовместима с классом услуги")
            if route.reference_turn > previous_count:
                raise ValueError("Ссылка указывает за пределы переданной истории")
            if route.dialogue_act == "ambiguous":
                if (route.topic != "motif" or not route.intent_id or not route.alternative_intent
                        or route.intent_id == route.alternative_intent):
                    raise ValueError("Для уточнения выбора нужны две различные цели")
                route.decision = "clarify"
            else:
                route.alternative_intent = None
            if route.dialogue_act in ("new_request", "ambiguous", "close"):
                route.reference_turn = 0
        return route

    async def complete_json(self, client: httpx.AsyncClient, body: dict, usage: dict, *,
                            allow_missing_finish: bool = False, retry_connect: bool = False) -> dict:
        """Принять единственный текстовый JSON-ответ без вызовов инструментов."""
        data = await self._post(client, "chat/completions", body, usage, retry_connect=retry_connect)
        choices = data.get("choices")
        if not isinstance(choices, list) or len(choices) != 1 or not isinstance(choices[0], dict):
            raise ValueError("Ожидался один результат модели")
        choice = choices[0]
        # Часть совместимых шлюзов опускает finish_reason в ответах классификатора.
        finish = choice.get("finish_reason", "stop" if allow_missing_finish else None)
        reply = choice.get("message")
        if finish != "stop" or not isinstance(reply, dict):
            raise ValueError("Модель не завершила ответ")
        if (reply.get("role", "assistant") != "assistant" or reply.get("refusal") not in (None, "")
                or reply.get("tool_calls") not in (None, []) or reply.get("function_call") is not None):
            raise ValueError("Ожидался текстовый ответ ассистента")
        content = reply.get("content")
        if not isinstance(content, str):
            raise ValueError("Ответ модели должен быть строкой JSON")
        result = json.loads(content, object_pairs_hook=_unique_keys)
        if not isinstance(result, dict):
            raise ValueError("Ожидался объект JSON")
        return result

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
