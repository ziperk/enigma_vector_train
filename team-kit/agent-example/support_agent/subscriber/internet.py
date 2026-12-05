"""Диагностика мобильного интернета по профилю абонента."""
from decimal import Decimal, ROUND_CEILING

from ..responses.events import message, operator
from .account import balance, charge_date, number, rubles
from .services import available, service_button


def diagnose_internet(profile: dict, question: str, intent: int) -> dict:
    billing = profile["billing"]
    roaming = profile.get("roaming") or {}
    services = billing.get("services") or {}
    active_ids = {
        record["id"] for key in ("service", "ownTariffService") for record in (services.get(key) or [])
        if record.get("id") is not None and not record.get("is_blocked")
    }
    available_services = available(profile)
    active_ids.update(service["id"] for service in available_services if service.get("is_active") is True)

    def offer(text, checked):
        return message(text, [operator(question, intent, text, checked, offer=True)])

    def propose(text, ids, action):
        choices = {service["id"]: service for service in available_services}
        buttons = [service_button(choices[service_id], action) for service_id in ids if service_id in choices]
        buttons = [button for button in buttons if button]
        return message(text, buttons) if buttons else offer(text, ["Доступные услуги"])

    def topup(text, amount):
        limit = number((profile.get("payment_limit") or {}).get("left_rub"))
        amount = amount.quantize(Decimal("0.01"), rounding=ROUND_CEILING)
        if not (1 <= amount <= 15000) or (limit is not None and amount > limit):
            return offer(text, ["Баланс", "Лимит пополнения"])
        return message(text + f" Пополните счёт на {rubles(amount)}.", [
            {"kind": "topup", "label": f"Пополнить на {rubles(amount)}", "amount": float(amount)}
        ])

    # Регламент проверяется сверху вниз, даже если причин несколько.
    if profile.get("regional_restriction") is True:
        return offer("Действуют региональные ограничения. Доступны только сервисы из белого списка. "
                     "Срок снятия ограничений неизвестен.", ["Региональные ограничения"])
    if active_ids & {2207, 2208}:
        return offer("Действует период охлаждения SIM. Для восстановления доступа пройдите проверку, "
                     "если оператор предоставил ссылку.", ["Период охлаждения SIM"])

    gigabytes = [number(pack.get("volume")) for pack in (billing.get("resourcePack") or [])
                 if pack.get("unit_name") == "Гб"]
    exhausted = bool(gigabytes) and all(volume == 0 for volume in gigabytes)
    if exhausted and roaming.get("status_id") in (3, "3"):
        tariff = roaming.get("tariff") or {}
        fee = number((tariff.get("constructor") or {}).get("abon"))
        if fee is None:
            return offer("Абонплата не списана. Уточнить нужную сумму поможет оператор.", ["Пакеты", "Абонплата"])
        return topup("Абонплата не списана. После пополнения включите и выключите авиарежим.",
                     fee - balance(profile) + Decimal("0.01"))
    if exhausted:
        date = charge_date(profile)
        timing = f"Дата следующего списания — {date}." if date else "Дата следующего списания в профиле отсутствует."
        return propose("Пакет интернета исчерпан. " + timing, (1249, 1740), "activate")

    current_balance = balance(profile)
    if current_balance < 0:
        return topup("Баланс отрицательный.", -current_balance + Decimal(10))
    if 1244 not in active_ids:
        return propose("Для номера не подключена услуга «Мобильный интернет».", (1244,), "activate")
    if 2027 in active_ids:
        return propose("Услуга «Доступный интернет» ограничивает список доступных сайтов.", (2027,), "deactivate")
    return offer("По данным профиля ограничений не найдено. Проверьте настройки точки доступа (APN) "
                 "и перезапустите мобильные данные. Если проблема останется, позовите оператора.",
                 ["Ограничения", "Услуги", "Пакеты", "Баланс"])
