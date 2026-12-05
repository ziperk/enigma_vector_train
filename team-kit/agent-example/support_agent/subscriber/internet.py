"""Диагностика мобильного интернета по профилю абонента."""
from decimal import Decimal, ROUND_CEILING

from ..responses.events import message, operator
from .account import balance, charge_date, number, rubles
from .services import available, service_button


INTERNET_INTENTS = (1, 7)
DIAGNOSIS_HANDOFF_TEXT = "Передаю оператору ваш вопрос и результаты диагностики интернета."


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
    checked = []

    def reply(summary, buttons=(), *, guidance=""):
        handoff = operator(question[:2000], intent, summary, checked, offer=True)
        return message(summary + guidance, [*buttons, {**handoff, "text": DIAGNOSIS_HANDOFF_TEXT}])

    def propose(text, ids, action):
        checked.append("Доступные услуги")
        choices = {service["id"]: service for service in available_services}
        buttons = [service_button(choices[service_id], action) for service_id in ids if service_id in choices]
        return reply(text, [button for button in buttons if button])

    def topup(text, amount):
        checked.append("Лимит пополнения")
        limit = number((profile.get("payment_limit") or {}).get("left_rub"))
        amount = amount.quantize(Decimal("0.01"), rounding=ROUND_CEILING)
        if not (1 <= amount <= 15000) or (limit is not None and amount > limit):
            return reply(text)
        return reply(text + f" Пополните счёт на {rubles(amount)}.", [
            {"kind": "topup", "label": f"Пополнить на {rubles(amount)}", "amount": float(amount)}
        ])

    # Регламент проверяется сверху вниз, даже если причин несколько.
    checked.append("Региональные ограничения")
    if profile.get("regional_restriction") is True:
        return reply("Действуют региональные ограничения. Доступны только сервисы из белого списка. "
                     "Срок снятия ограничений неизвестен.")
    checked.append("Период охлаждения SIM")
    if active_ids & {2207, 2208}:
        return reply("Действует период охлаждения SIM.", guidance=" Для восстановления доступа пройдите "
                     "проверку, если оператор предоставил ссылку.")

    checked.append("Остаток интернет-пакетов")
    gigabytes = [number(pack.get("volume")) for pack in (billing.get("resourcePack") or [])
                 if pack.get("unit_name") == "Гб"]
    exhausted = bool(gigabytes) and all(volume == 0 for volume in gigabytes)
    if exhausted:
        checked.append("Статус роуминга")
        if roaming.get("status_id") in (3, "3"):
            checked.append("Размер абонплаты")
            tariff = roaming.get("tariff") or {}
            fee = number((tariff.get("constructor") or {}).get("abon"))
            if fee is None:
                return reply("Абонплата не списана. Уточнить нужную сумму поможет оператор.")
            checked.append("Баланс")
            return topup("Абонплата не списана. После пополнения включите и выключите авиарежим.",
                         fee - balance(profile) + Decimal("0.01"))
        checked.append("Дата следующего списания")
        date = charge_date(profile)
        timing = f"Дата следующего списания — {date}." if date else "Дата следующего списания в профиле отсутствует."
        return propose("Пакет интернета исчерпан. " + timing, (1249, 1740), "activate")

    checked.append("Баланс")
    current_balance = balance(profile)
    if current_balance < 0:
        return topup("Баланс отрицательный.", -current_balance + Decimal(10))
    checked.append("Услуга «Мобильный интернет»")
    if 1244 not in active_ids:
        return propose("Для номера не подключена услуга «Мобильный интернет».", (1244,), "activate")
    checked.append("Услуга «Доступный интернет»")
    if 2027 in active_ids:
        return propose("Услуга «Доступный интернет» ограничивает список доступных сайтов.", (2027,), "deactivate")
    return reply("По данным профиля ограничений не найдено.",
                 guidance=" Проверьте настройки точки доступа (APN) и перезапустите мобильные данные. "
                 "Если проблема останется, позовите оператора.")
