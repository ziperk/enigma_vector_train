"""LangGraph для одного хода чата."""

import logging
import re
from collections.abc import AsyncIterator
from contextlib import aclosing
from dataclasses import dataclass, field
from typing import TypedDict

import httpx
from langgraph.config import get_stream_writer
from langgraph.graph import END, START, StateGraph
from langgraph.runtime import Runtime

from cache import StandCache
from privacy import CONTROL, plain_text, redact
from providers import Final, Initial, check_jev, decide
from settings import Settings
from stand import LoginRequired, Profile


logger = logging.getLogger("uvicorn.error")
LOGIN = {"type": "error", "text": "Войдите в приложение заново."}
UNAVAILABLE = {"type": "error", "text": "Сейчас не удаётся обработать запрос. Попробуйте ещё раз чуть позже."}
ASK_AGAIN = "Уточните, пожалуйста, какой результат вы хотите получить по услугам МОТИВ."
NUMBER = re.compile(r"\d+(?:[.,]\d+)?")
WHITE_LIST_SERVICES = (
    ("Сайт МОТИВ", "https://motivtelecom.ru/"),
    ("МОТИВ.PAY", "https://motivpay.ru/"),
    ("Яндекс Go", "https://taxi.yandex.ru/ru_ru/"),
    ("2ГИС", "https://2gis.ru/"),
    ("Ozon", "https://www.ozon.ru/"),
    ("Полный список МОТИВ", "https://whitelist.motivtelecom.ru/"),
)
CONNECTED_REQUEST = re.compile(
    r"какие\s+(?:(?:у меня|сейчас|щас|теперь)\s+){0,3}"
    r"(?:подключен[ыа]|подключ[её]нные|активны|активные)\s+услуги(?:\s+\d{1,3})?",
    re.I,
)
REQUESTS_SECRET = re.compile(
    r"\b(?:укаж\w*|пришл\w*|сообщ\w*|отправ\w*|введ\w*|напиш\w*)\b"
    r"[^.!?\n]{0,80}\b(?:парол\w*|токен\w*|код\w*|номер\s+телефона)\b", re.I,
)


class Turn(TypedDict, total=False):
    dialogue: dict
    query: str
    use_tariff: bool
    use_regional_restriction: bool
    profile: Profile | None
    sources: dict | None
    knowledge_cached: bool
    refresh_knowledge: bool
    direct_reply: dict
    event: dict


@dataclass(frozen=True)
class Dependencies:
    client: httpx.AsyncClient
    settings: Settings
    authorization: str = field(repr=False)
    token: str = field(repr=False)
    cache: StandCache


def message(text: str, *buttons: dict) -> dict:
    return {"type": "message", "text": text, "buttons": list(buttons)}


def progress(label: str) -> None:
    get_stream_writer()({"type": "status", "label": label})


def reply_text(text: str, token: str) -> str:
    safe = plain_text(text, 1400, token)
    return "" if REQUESTS_SECRET.search(safe) else safe


async def guard(state: Turn, runtime: Runtime[Dependencies]) -> dict:
    deps = runtime.context
    progress("Проверяю обращение…")
    verdict = await check_jev(deps.client, deps.settings, state["dialogue"])
    controlled = bool(CONTROL.search(state["dialogue"]["message"]))
    logger.info("jev verdict=%s confidence=%s threshold=%s local_control=%s",
                verdict.reason, verdict.confidence, deps.settings.threshold, controlled)
    if verdict.safe and not controlled:
        return {}
    if verdict.reason in ("unavailable", "unconfigured", "invalid_verdict", "invalid_confidence"):
        return {"event": {"type": "error", "text": "Не удалось проверить обращение. Попробуйте отправить его ещё раз."}}
    return {"event": message("Сформулируйте, пожалуйста, свой вопрос по услугам МОТИВ отдельным сообщением.")}


async def route_request(state: Turn, runtime: Runtime[Dependencies]) -> dict:
    deps = runtime.context
    progress("Уточняю цель обращения…")
    result = await decide(deps.client, deps.settings, {"dialogue": state["dialogue"]}, Initial)
    if result is None:
        return {"event": UNAVAILABLE}
    if result.action != "get_profile":
        return {"direct_reply": message(reply_text(result.text, deps.token) or ASK_AGAIN)}
    query = plain_text(result.query, 300, deps.token) or plain_text(state["dialogue"]["message"], 300, deps.token)
    return {"query": query or "услуги связи МОТИВ", "use_tariff": result.use_tariff,
            "use_regional_restriction": result.use_regional_restriction}


async def lookup_profile(state: Turn, runtime: Runtime[Dependencies]) -> dict:
    deps = runtime.context
    progress("Смотрю профиль абонента…")
    try:
        profile = await deps.cache.profile(deps.client, deps.settings.stand_url, deps.authorization, deps.token)
    except LoginRequired:
        return {"event": LOGIN}
    update = {"profile": profile}
    if "direct_reply" in state:
        update["event"] = state["direct_reply"]
    return update


async def lookup_knowledge(state: Turn, runtime: Runtime[Dependencies]) -> dict:
    deps = runtime.context
    progress("Ищу в базе знаний…")
    query = state["query"]
    profile = state["profile"]
    qualifiers = []
    if state.get("use_tariff") and profile is not None:
        tariff = plain_text(profile.facts.get("tariff", {}).get("value"), 150, deps.token)
        if tariff and tariff.casefold() not in query.casefold():
            qualifiers.append(tariff)
    if (state.get("use_regional_restriction") and profile is not None and profile.regional_restriction
            and not re.search(r"\bбел\w+\s+списк\w*", query, re.I)):
        qualifiers.append("Белые списки")
    if qualifiers:
        context = " ".join(qualifiers)
        query = f"{query[:300 - len(context) - 1].rstrip()} {context}"
    refresh = state.get("refresh_knowledge", False)
    try:
        sources, cached = await deps.cache.knowledge(
            deps.client, deps.settings.stand_url, deps.authorization, deps.token, query, refresh=refresh,
        )
        if sources == {} and query != state["query"]:
            sources, cached = await deps.cache.knowledge(
                deps.client, deps.settings.stand_url, deps.authorization, deps.token, state["query"], refresh=refresh,
            )
    except LoginRequired:
        return {"event": LOGIN}
    if not sources and state.get("refresh_knowledge"):
        sources = state.get("sources")
    return {"sources": sources, "knowledge_cached": cached}


def grounded_answer(result: Final, profile: Profile, sources: dict, text: str, follow_up: str) -> dict:
    if (not result.fact_ids and not result.source_ids or
            any(key not in profile.facts for key in result.fact_ids) or
            any(key not in sources for key in result.source_ids)):
        return message(ASK_AGAIN)
    facts = [profile.facts[key] for key in dict.fromkeys(result.fact_ids)]
    excerpts = [sources[key] for key in dict.fromkeys(result.source_ids)]
    evidence_numbers = {value.replace(",", ".") for row in facts + excerpts
                        for value in NUMBER.findall(f"{row['label']} {row['value']}")}
    if any(value.replace(",", ".") not in evidence_numbers for value in NUMBER.findall(text)):
        text = ""
    title = "Данные по вашему запросу" if facts else "Справка МОТИВ"
    event = {"type": "card", "title": title, "text": text, "rows": facts}
    if excerpts:
        event["sources"] = excerpts
    if follow_up.endswith("?") and follow_up.count("?") == 1 and follow_up not in text:
        event["follow_up"] = follow_up
    return event


def connected_services(profile: Profile | None) -> dict:
    if profile is None:
        return message("Не удалось получить профиль и проверить, какие услуги подключены.")
    rows = [fact for key, fact in profile.facts.items() if key.startswith("connected_")]
    if not rows:
        return message("В профиле нет данных о подключённых услугах.")
    return {"type": "card", "title": "Ваши подключённые услуги", "rows": rows}


def service_button(service: dict, operation: str) -> dict:
    verb = "Подключить" if operation == "activate" else "Отключить"
    return {"kind": "service", "label": f"{verb} «{service['name']}»",
            "service_id": service["id"], "action": operation}


def deactivatable_services(profile: Profile | None) -> dict:
    if profile is None:
        return message("Не удалось получить профиль и проверить, какие услуги можно отключить.")
    eligible = {service["id"]: service for service in profile.services if "deactivate" in service["operations"]}
    if not eligible:
        return message("По данным профиля у вас нет услуг, которые можно отключить самостоятельно.")
    return {
        "type": "card",
        "title": "Услуги, которые можно отключить",
        "rows": [{"label": service["name"], "value": "Можно отключить"} for service in eligible.values()],
        "buttons": [service_button(service, "deactivate") for service in eligible.values()],
    }


def build_event(result: Final, state: Turn, token: str) -> dict:
    if result.action == "list_connected_services":
        return connected_services(state["profile"])
    if result.action == "list_deactivatable_services":
        return deactivatable_services(state["profile"])
    profile = state["profile"] or Profile()
    text = reply_text(result.text, token)
    if result.action == "answer":
        follow_up = reply_text(result.follow_up or "", token)
        return grounded_answer(result, profile, state["sources"] or {}, text, follow_up)
    if result.action == "ask":
        return message(text or ASK_AGAIN)
    if result.action == "offer_operator":
        checked = []
        if state["profile"] is not None:
            checked.append("Профиль абонента")
        if state["sources"] is not None:
            checked.append("Поиск по базе знаний")
        return message("Оператор сможет помочь с вашим вопросом.", {
            "kind": "handoff", "label": "Позвать оператора",
            "summary": text or "Абоненту нужна помощь с вопросом по услугам МОТИВ.",
            "question": state["dialogue"]["message"][:2000], "checked": checked,
        })
    if result.action == "offer_topup":
        return message("Откройте форму пополнения баланса.", {"kind": "topup", "label": "Пополнить баланс"})
    eligible = [service for service in profile.services
                if service["id"] == result.service_id and result.operation in service["operations"]]
    if len(eligible) != 1:
        return message("В профиле не удалось подтвердить, что это действие доступно. Уточните название услуги.")
    return message("Откройте условия услуги перед подтверждением.", service_button(eligible[0], result.operation))


async def finish(state: Turn, runtime: Runtime[Dependencies]) -> dict:
    deps = runtime.context
    progress("Готовлю ответ…")
    profile = state["profile"] or Profile()
    context = {
        "dialogue": state["dialogue"],
        "profile": {"facts": profile.facts, "available_services": profile.services}
        if state["profile"] is not None else None,
        "knowledge": state["sources"],
        "knowledge_from_cache": state["knowledge_cached"],
    }
    result = await decide(deps.client, deps.settings, context, Final)
    if result is None:
        question = state["dialogue"]["message"].strip(" .!?")
        if CONNECTED_REQUEST.fullmatch(question):
            return {"event": connected_services(state["profile"])}
        return {"event": UNAVAILABLE}
    logger.info("deepseek action=%s", result.action)
    if result.action == "search_knowledge":
        if state["knowledge_cached"]:
            return {"refresh_knowledge": True}
        return {"event": message(ASK_AGAIN)}
    return {"event": build_event(result, state, deps.token)}


def has_reply(state: Turn) -> bool:
    return "event" in state


builder = StateGraph(Turn, context_schema=Dependencies)
builder.add_node("guard", guard)
builder.add_node("route_request", route_request)
builder.add_node("lookup_profile", lookup_profile)
builder.add_node("lookup_knowledge", lookup_knowledge)
builder.add_node("finish", finish)
builder.add_edge(START, "guard")
builder.add_conditional_edges("guard", has_reply, {True: END, False: "route_request"})
builder.add_conditional_edges("route_request", has_reply, {True: END, False: "lookup_profile"})
builder.add_conditional_edges("lookup_profile", has_reply, {True: END, False: "lookup_knowledge"})
builder.add_conditional_edges("lookup_knowledge", has_reply, {True: END, False: "finish"})
builder.add_conditional_edges("finish", has_reply, {True: END, False: "lookup_knowledge"})
graph = builder.compile()


def history_text(turn: dict, token: str) -> str:
    if turn["role"] != "assistant":
        return plain_text(turn["content"], 1000, token)
    content = plain_text(turn["content"], 8000, token)
    # Уточнение идёт в конце карточки, оно нужно для следующего хода.
    return content if len(content) <= 1000 else f"{content[:650]}\n…\n{content[-347:]}"


async def run(message_text: str, history: list[dict], deps: Dependencies) -> AsyncIterator[dict]:
    dialogue = {
        "message": redact(message_text, deps.token),
        "history": [{"role": turn["role"], "content": content}
                    for turn in history[-16:] if (content := history_text(turn, deps.token))],
    }
    events = graph.astream({"dialogue": dialogue}, context=deps, stream_mode=["custom", "updates"])
    regional_restriction = False
    async with aclosing(events):
        async for mode, value in events:
            if mode == "custom":
                yield value
            else:
                for update in value.values():
                    if not update:
                        continue
                    if "profile" in update:
                        profile = update["profile"]
                        regional_restriction = profile is not None and profile.regional_restriction is True
                    if "event" in update:
                        yield update["event"]
                        if regional_restriction and update["event"] != LOGIN:
                            yield {
                                "type": "card",
                                "title": "Белые списки: доступные сервисы",
                                "text": "В вашем профиле действуют ограничения мобильного интернета.",
                                "buttons": [{"kind": "link", "label": label, "url": url}
                                            for label, url in WHITE_LIST_SERVICES],
                            }
