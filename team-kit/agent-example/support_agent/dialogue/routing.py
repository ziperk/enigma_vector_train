"""Правила ответа до обращения к профилю или базе знаний."""

import re
from dataclasses import dataclass

from ..classification.prompts import Classification, last_user_message
from ..input_guard import HIDDEN_PHONE, PHONE, SubscriberMessage
from ..tools.catalog import TOP_UP_REQUEST
from ..subscriber.operations import LAST_PAYMENT_REQUEST, SHORT_CHARGE
from ..subscriber.services import requests_promised_payment, service_status_name
from .planning import selected_read_topic
from .state import (BLOCK_OPTIONS, BLOCK_REASON, CONNECTED_SERVICES_INTENT, TOP_UP_INTENT)


PREVIOUS_NUMBER = re.compile(r"\b(?:этот|этого|этом|тот же|того же|по нему|на нём)\b", re.I)
END_SERVICE = re.compile(
    r"(?:я )?(?:(?:ухожу|хочу уйти|решил[а]? уйти) (?:от вас|из мотива|к другому оператору)"
    r"|(?:хочу |решил[а]? )(?:отказаться от (?:своего )?номера|расторгнуть договор(?: с вами)?)"
    r"|(?:перехожу|хочу перейти) к другому оператору"
    r"|(?:мне )?(?:мой |этот )?номер (?:мне )?(?:уже |больше )*не нужен)"
)
BLOCK_REQUEST = re.compile(r"(?:как |хочу |прошу )?(?:заблокируй(?:те)?|заблокировать|блокнуть) (?:мой |этот )?номер")
NUMBER_ANSWER = re.compile(r"(?:он )?(?:мне )?(?:уже |больше |совсем )*не нужен")
BILLING_TIME = re.compile(r"\b(?:когда|какого числа|в какую дату|дата|во сколько)\b", re.I)
BILLING_FEE = re.compile(
    r"\b(?:абонплат\w*|абонентск\w+ плат\w*|(?:списан\w*|спиш\w*|списыва\w*|списал\w*) (?:по тарифу|за тариф))\b",
    re.I,
)
BILLING_DISPUTE = re.compile(r"\b(?:почему|за что|верн\w*|возврат\w*|двойн\w*|ошибоч\w*)\b", re.I)
LAST_CHARGE = re.compile(r"\b(?:последн\w*|предыдущ\w*|прошл\w*|списал[аиось]*)\b", re.I)
CHARGE_FOLLOWUP = re.compile(r"(?:последн\w*|предыдущ\w*|прошл\w*|следующ\w*|ближайш\w*)(?: списание)?(?: по тарифу)?|по тарифу", re.I)
CONTACT_PREFIX = re.compile(r"(?:здравствуйте[, ]+)?[а-яё-]+(?: [а-яё-]+){1,2}\s*", re.I)
ROAMING_DESTINATION = re.compile(
    r"(?:здравствуйте[, ]+)?роуминг (?:во?|на) (?!целом\b|ч[её]м\b|поездке\b)[а-яё-]+(?: [а-яё-]+){0,2}", re.I,
)
DISABLE_INSTRUCTIONS = re.compile(
    r"(?:здравствуйте[, ]+)?(?:как|подскажите[, ]+как) отключить (?:подписку|услугу|пакет)"
    r"(?: на)?(?: [\w«»\"'-]+){0,5}", re.I,
)
ACTIVATION_CATALOGUE = re.compile(
    r"(?:(?:здравствуйте|подскажите|пожалуйста)[, ]+)*"
    r"(?:(?:я )?(?:хочу|можно|нужно|как|помогите) подключить (?:услугу|пакет|подписку)"
    r"|подключит[ье] (?:услугу|пакет|подписку)"
    r"|какие (?:услуги|пакеты|подписки) (?:можно|доступно) подключить"
    r"|какую (?:услугу|подписку) можно подключить"
    r"|не знаю[, ]+какую (?:услугу|подписку) подключить"
    r"|(?:покажите )?список услуг (?:для подключения|доступных к подключению)"
    r"|что (?:я )?могу подключить)[ .!?]*",
    re.I,
)
DEACTIVATION_CATALOGUE = re.compile(
    r"(?:(?:здравствуйте|подскажите|пожалуйста)[, ]+)*"
    r"(?:(?:я )?(?:хочу|можно|нужно|как|помогите) отключить (?:услугу|пакет|подписку)"
    r"|отключит[ье] (?:услугу|пакет|подписку)"
    r"|какие (?:услуги|пакеты|подписки) (?:можно|доступно) отключить"
    r"|что (?:я )?могу отключить)[ .!?]*",
    re.I,
)
CONNECTED_SERVICES_REQUEST = re.compile(
    r"(?:(?:пожалуйста|подскажите)[, ]+)*"
    r"(?:(?:хочу (?:получить |посмотреть |узнать )?|покажите |покажи |дайте |посмотреть |узнать )?"
    r"(?:список подключ[её]нных (?:услуг(?: и пакетов)?|пакетов и услуг)"
    r"|подключ[её]нные (?:услуги(?: и пакеты)?|пакеты и услуги))"
    r"|(?:покажите |покажи |хочу узнать )?какие (?:услуги(?: и пакеты)?|пакеты и услуги)"
    r"(?: у меня)? подключены(?: у меня)?)"
    r"[ .!?]*",
    re.I,
)



def charge_period(request: str, state: dict | None, history: list[dict]) -> str | None:
    """Распознать дату абонплаты и краткий ответ в уже открытой теме списания."""
    text = " ".join(request.split()).strip(" .?!")
    if BILLING_TIME.search(text) and BILLING_FEE.search(text) and not BILLING_DISPUTE.search(text):
        return "last" if LAST_CHARGE.search(text) else "next"
    if not state or state["active_intent"] not in (4, 12) or not CHARGE_FOLLOWUP.fullmatch(text):
        return None
    for turn in reversed(history):
        if turn["role"] != "user":
            continue
        previous = turn["content"]
        if state["active_intent"] == 12 or (
            BILLING_TIME.search(previous) and BILLING_FEE.search(previous) and not BILLING_DISPUTE.search(previous)
        ):
            return "last" if LAST_CHARGE.search(text) or (text.casefold() == "по тарифу" and LAST_CHARGE.search(previous)) else "next"
        # Пропускаем только короткие договорённости по той же теме.
        if not CHARGE_FOLLOWUP.fullmatch(previous.strip(" .?!")):
            break
    return None


def known_boundary(route: Classification, request: str) -> Classification:
    """Сохранить самостоятельную помощь для двух ясно сформулированных запросов."""
    text = " ".join(request.split()).strip(" .?!")
    if route.topic == "motif" and (
        (route.intent_id == 10 and route.decision == "clarify" and ROAMING_DESTINATION.fullmatch(text))
        or (route.intent_id == 9 and route.decision == "handoff" and DISABLE_INSTRUCTIONS.fullmatch(text)
            and not BILLING_DISPUTE.search(text))
    ):
        return Classification.motif(route.intent_id)
    return route


def requests_number_retirement(request: str, state: dict | None) -> bool:
    """Однозначное волеизъявление абонента; остальные формулировки оценивает модель."""
    text = " ".join(request.casefold().split()).strip(".! ")
    if text.endswith("?"):
        return False
    about_number = bool(state and state.get("pending_question") in (BLOCK_REASON, BLOCK_OPTIONS))
    # Учитываем только утверждения абонента целиком, чтобы отрицание,
    # условие или последующее «передумал» не оформляли обращение.
    clauses = re.split(r"\s*[,.;!?]+\s*", re.sub(r"^(?:здравствуйте|пожалуйста)\b[, ]*", "", text))
    retiring = False
    for clause in clauses:
        if BLOCK_REQUEST.fullmatch(clause):
            about_number = True
        elif END_SERVICE.fullmatch(clause) or (about_number and NUMBER_ANSWER.fullmatch(clause)):
            retiring = True
        else:
            return False
    return retiring


@dataclass(frozen=True)
class ExplicitRoute:
    route: Classification
    charge_period: str | None = None
    selected_topic: bool = False
    retiring_number: bool = False


def match_explicit_route(subscriber: SubscriberMessage, context: dict, history: list[dict]) -> ExplicitRoute | None:
    """Выбрать первый подходящий маршрут до запроса к классификатору."""
    request = subscriber.text
    state = context.get("dialogue_state")
    # Для отфильтрованной реплики этот маршрут используется только для уточнения.
    if requests_number_retirement(request, state):
        return ExplicitRoute(Classification.motif(6, "handoff"), retiring_number=True)
    if subscriber.filtered:
        return None
    if period := charge_period(request, state, history):
        return ExplicitRoute(Classification.motif(12), charge_period=period)
    if state and state["active_intent"] == 4 and SHORT_CHARGE.fullmatch(request):
        return ExplicitRoute(Classification.motif(4))

    text = " ".join(request.split())
    status_service = service_status_name(text)
    if not status_service and requests_promised_payment(request):
        return ExplicitRoute(Classification.motif(14))
    if selection := selected_read_topic(text, context):
        return ExplicitRoute(selection, selected_topic=True)
    if text == LAST_PAYMENT_REQUEST:
        return ExplicitRoute(Classification.motif(5))
    if TOP_UP_REQUEST.fullmatch(text):
        return ExplicitRoute(Classification.motif(TOP_UP_INTENT))
    if status_service or CONNECTED_SERVICES_REQUEST.fullmatch(text):
        return ExplicitRoute(Classification.motif(CONNECTED_SERVICES_INTENT))
    if ACTIVATION_CATALOGUE.fullmatch(text):
        return ExplicitRoute(Classification.motif(14, "clarify"))
    if DEACTIVATION_CATALOGUE.fullmatch(text):
        return ExplicitRoute(Classification.motif(9, "clarify"))
    return None


def refers_to_phone(request: str, history: list[dict], *, has_charge_period: bool = False) -> bool:
    if has_charge_period:
        prefix, separator, question = request.partition(HIDDEN_PHONE)
        if (separator and CONTACT_PREFIX.fullmatch(prefix) and BILLING_TIME.search(question)
                and HIDDEN_PHONE not in question and not PREVIOUS_NUMBER.search(question)):
            return False
    previous = last_user_message(history) if PREVIOUS_NUMBER.search(request) else ""
    return any(HIDDEN_PHONE in text or PHONE.search(text) for text in (request, previous))
