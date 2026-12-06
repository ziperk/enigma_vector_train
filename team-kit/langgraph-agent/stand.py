"""Инструменты стенда и преобразование профиля в факты для агента."""

import asyncio
import logging
from dataclasses import dataclass, field
from decimal import Decimal, InvalidOperation

import httpx

from privacy import plain_text


logger = logging.getLogger("uvicorn.error")
KB_LIMIT = 5


class LoginRequired(Exception):
    """Стенд отклонил токен абонента."""


@dataclass(frozen=True)
class Profile:
    facts: dict = field(default_factory=dict)
    services: list[dict] = field(default_factory=list)
    regional_restriction: bool | None = None


def mapping(value: object) -> dict:
    return value if isinstance(value, dict) else {}


def records(value: object, limit: int) -> list[dict]:
    return [item for item in value[:limit] if isinstance(item, dict)] if isinstance(value, list) else []


def amount(value: object) -> Decimal | None:
    if type(value) not in (str, int, float, Decimal) or len(str(value)) > 30:
        return None
    try:
        result = Decimal(str(value).replace(",", "."))
        if result.is_finite() and abs(result) < 10**12:
            if not result:
                return Decimal(0)
            if result.adjusted() >= -8:
                return result
    except InvalidOperation:
        pass
    return None


def rubles(value: Decimal) -> str:
    return f"{value:.2f}".replace(".", ",") + " ₽"


def project_profile(raw: dict, token: str) -> Profile:
    restriction = raw.get("regional_restriction")
    profile = Profile(regional_restriction=restriction if isinstance(restriction, bool) else None)
    facts = profile.facts

    def add(key: str, label: str, value: str):
        if value:
            facts[key] = {"label": label, "value": value}

    def text(value: object, limit: int = 150) -> str:
        return plain_text(value, limit, token)

    billing = mapping(raw.get("billing"))
    tariff = mapping(mapping(billing.get("tariff")).get("tariffPlan"))
    roaming = mapping(raw.get("roaming"))
    add("tariff", "Текущий тариф", text(tariff.get("name")))
    add("last_charge", "Последняя дата абонплаты", text(tariff.get("lastChargeDate")))
    add("next_charge", "Следующая дата абонплаты", text(tariff.get("nextChargeDate") or roaming.get("charge_date")))
    fee = amount(mapping(mapping(roaming.get("tariff")).get("constructor")).get("abon"))
    if fee is not None:
        add("subscription_fee", "Абонплата", rubles(fee))
    if roaming.get("status_id") in (3, "3"):
        add("subscription_due", "Статус абонплаты", "Абонплата не списана")
    if profile.regional_restriction is not None:
        add("regional_restriction", "Региональные ограничения",
            "Действуют" if profile.regional_restriction else "В профиле отсутствуют")

    balances = billing.get("balance")
    if isinstance(balances, list) and 0 < len(balances) <= 100:
        sums = [amount(mapping(row).get("sum")) for row in balances]
        if all(value is not None for value in sums):
            add("balance", "Баланс", rubles(sum(sums, Decimal(0))))

    for index, row in enumerate(records(billing.get("resourcePack"), 12)):
        volume = amount(row.get("volume"))
        unit = text(row.get("unit_name"), 25)
        if unit and volume is not None:
            add(f"pack_{index}", "Остаток пакета", f"{volume:f} {unit}")
    for index, row in enumerate(records(billing.get("payment"), 5)):
        paid = amount(row.get("sum", row.get("amount")))
        if paid is not None:
            date = text(row.get("date"), 40)
            add(f"payment_{index}", f"Пополнение · {date}" if date else "Пополнение", rubles(paid))
    operations = mapping(raw.get("detalization")).get("operations")
    kinds = {"call": "Звонок", "sms": "SMS", "fee": "Плата за услугу или тариф"}
    for index, row in enumerate(records(operations, 8)):
        price = amount(row.get("price"))
        if price is not None:
            kind = kinds.get(text(row.get("type"), 20), "Операция")
            date = text(row.get("date"), 40)
            add(f"charge_{index}", f"{kind} · {date}" if date else kind, rubles(price))

    services = mapping(billing.get("services"))
    active = records(services.get("service"), 20) + records(services.get("ownTariffService"), 20)
    connected_names: set[str] = set()
    connected_ids: set[int] = set()

    def add_connected(name: str, service_id: object, *, blocked: bool = False):
        if not name or name.casefold() in connected_names:
            return
        if type(service_id) is int:
            if service_id in connected_ids:
                return
            connected_ids.add(service_id)
        index = len(connected_names)
        connected_names.add(name.casefold())
        add(f"connected_{index}", name, "Заблокирована" if blocked else "Подключена")

    for row in active:
        name = text(row.get("fullName") or row.get("name"))
        add_connected(name, row.get("id"), blocked=row.get("is_blocked") is True)
    for row in records(raw.get("available_services"), 50):
        service_id, name = row.get("id"), text(row.get("name"))
        if type(service_id) is not int or service_id <= 0 or not name:
            continue
        allowed = []
        if row.get("is_active") is False and row.get("can_activate") is True:
            allowed.append("activate")
        if row.get("is_active") is True and row.get("can_deactivate") is True:
            allowed.append("deactivate")
        if row.get("is_active") is True:
            add_connected(name, service_id)
        service = {"id": service_id, "name": name, "operations": allowed}
        price = amount(row.get("price_rub"))
        if price is not None:
            service["price"] = rubles(price)
        if conditions := text(row.get("conditions"), 300):
            service["conditions"] = conditions
        profile.services.append(service)
    return profile


def read_data(response: httpx.Response) -> dict:
    if response.status_code in (401, 403):
        raise LoginRequired
    response.raise_for_status()
    raw = response.json(parse_float=Decimal)
    if not isinstance(raw, dict):
        raise ValueError("invalid stand body")
    return raw


async def get_profile(client: httpx.AsyncClient, url: str, authorization: str, token: str) -> Profile | None:
    if not url:
        return None
    try:
        async with asyncio.timeout(6):
            logger.info("stand request method=GET path=/profile params={}")
            response = await client.get(f"{url}/profile", headers={"Authorization": authorization})
            return project_profile(read_data(response), token)
    except (TimeoutError, httpx.HTTPError, httpx.InvalidURL, ValueError, RecursionError) as error:
        logger.info("stand tool=get_profile error=%s", type(error).__name__)
        return None


async def search_knowledge(client: httpx.AsyncClient, url: str, authorization: str,
                           query: str, token: str) -> dict | None:
    if not url:
        return None
    headers = {"Authorization": authorization}
    params = {"q": query, "limit": KB_LIMIT}
    try:
        async with asyncio.timeout(6):
            logger.info("stand request method=GET path=/kb/search q=%r limit=%d", query, KB_LIMIT)
            response = await client.get(f"{url}/kb/search", headers=headers, params=params)
        raw = read_data(response)
        if not isinstance(raw.get("results"), list):
            raise ValueError("invalid knowledge results")
    except (TimeoutError, httpx.HTTPError, httpx.InvalidURL, ValueError, RecursionError) as error:
        logger.info("stand tool=search_knowledge error=%s", type(error).__name__)
        return None

    sources = {}
    for index, row in enumerate(records(raw["results"], KB_LIMIT), 1):
        title = plain_text(row.get("title"), 150, token)
        section = plain_text(row.get("section"), 120, token)
        text = plain_text(row.get("text"), 1600, token)
        if title and text:
            sources[f"source_{index}"] = {"label": f"{title} · {section}" if section else title, "value": text}
    return sources
