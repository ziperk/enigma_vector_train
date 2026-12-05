"""Баланс, тариф, дата списания и остатки пакетов абонента."""
from decimal import Decimal, DecimalException

from ..responses.events import message, operator


def number(value) -> Decimal | None:
    try:
        amount = Decimal(str(value))
    except DecimalException:
        return None
    return amount if amount.is_finite() and amount.adjusted() <= 15 else None


def rubles(amount: Decimal) -> str:
    return f"{amount:.2f}".replace(".", ",") + " ₽"


def balance(profile: dict) -> Decimal:
    accounts = profile["billing"]["balance"]
    if not isinstance(accounts, list) or not accounts:
        raise ValueError("Нет данных о балансе")
    amounts = [number(account["sum"]) for account in accounts]
    if None in amounts:
        raise ValueError("Некорректная сумма")
    return sum(amounts, Decimal(0))


def balance_card(profile: dict) -> dict:
    return {"type": "card", "title": "Ваш счёт", "rows": [
        {"label": "Баланс", "value": rubles(balance(profile))},
    ]}


def charge_date(profile: dict) -> str | None:
    tariff = profile["billing"].get("tariff") or {}
    plan = tariff.get("tariffPlan") or {}
    roaming = profile.get("roaming") or {}
    date = plan.get("nextChargeDate") or roaming.get("charge_date")
    return str(date) if date else None


def charge_card(profile: dict, question: str, *, last: bool = False) -> dict:
    if last:
        tariff = profile["billing"].get("tariff") or {}
        date = (tariff.get("tariffPlan") or {}).get("lastChargeDate")
        if not isinstance(date, str) or not date.strip():
            return message("В профиле нет даты последнего списания по тарифу.", [
                operator(question, 12, "Дата последнего списания отсутствует.", ["Тариф"], offer=True)
            ])
        return {"type": "card", "title": "Абонплата", "rows": [
            {"label": "Последнее списание", "value": date},
        ]}
    date = charge_date(profile)
    if not date:
        return message("В профиле нет даты следующего списания.", [
            operator(question, 12, "Дата следующего списания отсутствует.", ["Тариф"], offer=True)
        ])
    return {"type": "card", "title": "Абонплата", "rows": [
        {"label": "Следующее списание", "value": date},
    ]}


def tariff_card(profile: dict) -> dict:
    plan = profile["billing"]["tariff"]["tariffPlan"]
    name = plan["name"]
    if not isinstance(name, str) or not name.strip():
        raise ValueError("Нет названия тарифа")

    rows = [{"label": "Тариф", "value": name}]
    next_charge = plan.get("nextChargeDate")
    if isinstance(next_charge, str) and next_charge.strip():
        rows.append({"label": "Следующее списание", "value": next_charge})

    # Абонплата находится в той же части профиля, что и на главном экране.
    roaming_tariff = (profile.get("roaming") or {}).get("tariff") or {}
    subscription = (roaming_tariff.get("constructor") or {}).get("abon")
    if subscription is not None and subscription != "":
        amount = Decimal(str(subscription))
        if amount.is_finite() and amount >= 0 and amount.adjusted() <= 15:
            rows.append({"label": "Абонплата", "value": rubles(amount)})
    return {"type": "card", "title": "Ваш тариф", "rows": rows}


def resources_card(profile: dict) -> dict:
    packs = profile["billing"]["resourcePack"]
    if not isinstance(packs, list):
        raise ValueError("Некорректный список пакетов")
    if not packs:
        return {"type": "message", "text": "В профиле нет данных об остатках пакетов."}

    units = {"Гб": ("Интернет", "ГБ"), "Мин": ("Звонки", "мин"), "SMS": ("Сообщения", "SMS")}
    rows = []
    for pack in packs:
        label, unit = units[pack["unit_name"]]
        remaining = Decimal(str(pack["volume"]))
        if not remaining.is_finite() or remaining < 0:
            raise ValueError("Некорректный остаток")

        value = str(remaining).replace(".", ",")
        if pack.get("nominal") is not None and pack["nominal"] != "":
            nominal = Decimal(str(pack["nominal"]))
            if not nominal.is_finite() or nominal < 0:
                raise ValueError("Некорректный объём пакета")
            if nominal > 0:
                value += " из " + str(nominal).replace(".", ",")
        rows.append({"label": label, "value": f"{value} {unit}"})
    return {"type": "card", "title": "Остатки пакетов", "rows": rows}
