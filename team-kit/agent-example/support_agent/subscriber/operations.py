"""Объяснение списаний и проверка последних платежей."""
import re
from collections import Counter

from ..responses.events import message, operator
from .account import balance, number, rubles
from .services import available, service_button


LAST_PAYMENT_REQUEST = "Проверьте последнее пополнение счёта"
CHARGE_KINDS = {
    "call": ("Списания за звонки", r"звон(?:ок|ки|ков|ка)|вызов\w*"),
    "sms": ("Списания за SMS", r"смс|sms|сообщени\w*"),
    "fee": ("Плата за услуги и тариф", r"тариф\w*|абонплат\w*|подписк\w*"),
}
SHORT_CHARGE = re.compile(r"(?:за |по )?(?:" + "|".join(pattern for _, pattern in CHARGE_KINDS.values()) + r")[.!?]?", re.I)
OPERATION_DATE = re.compile(r"(?:[0-9]{2}\.[0-9]{2}\.[0-9]{4}|[0-9]{4}-[0-9]{2}-[0-9]{2})"
                            r"(?:[ T][0-9]{2}:[0-9]{2}(?::[0-9]{2}(?:\.[0-9]+)?)?(?:Z|[+-][0-9]{2}:[0-9]{2})?)?")


def charges_card(profile: dict, question: str, request: str) -> dict:
    operations = (profile.get("detalization") or {}).get("operations") or []
    charge_kind = next((kind for kind, (_, pattern) in CHARGE_KINDS.items()
                        if re.search(rf"\b(?:за|по) (?:{pattern})\b", request, re.I)
                        or re.fullmatch(rf"(?:{pattern})[.!?]?", request, re.I)), None)
    if charge_kind:
        operations = [operation for operation in operations if operation.get("type") == charge_kind]
    services = {service["id"]: service for service in available(profile)}
    kinds = {"fee": "Плата за услугу или тариф", "call": "Звонок", "sms": "SMS"}
    displayed, buttons = Counter(), {}
    for index, operation in enumerate(operations[:5]):
        price = number(operation.get("price"))
        if price is None:
            continue
        service = services.get(operation.get("service_id"))
        name = kinds.get(operation.get("type"), "Операция")
        if service and operation.get("type") == "fee":
            name = service["name"]
            if price > 0 and (button := service_button(service, "deactivate")):
                buttons[service["id"]] = button
        date = operation.get("date")
        dated = isinstance(date, str) and OPERATION_DATE.fullmatch(date.strip())
        # Строки без даты показываем с количеством записей, поскольку они могут быть разными операциями.
        label = f"{name} · {date.strip().replace('T', ' ')}" if dated else name
        displayed[label, rubles(price), index if dated else None] += 1
    rows = [
        {"label": f"{label} (×{count}, без дат)" if count > 1 else label, "value": value}
        for (label, value, _), count in displayed.items()
    ]
    offer = operator(question, 4, "Абонент просит уточнить причину списания.",
                     ["Детализация"], offer=True)
    if not rows:
        if charge_kind:
            title = CHARGE_KINDS[charge_kind][0].lower()
            return message(f"В доступной детализации не нашёл операции по запросу «{title}». Если списание было, его сможет проверить оператор.", [offer])
        return message("В профиле нет операций с суммами для объяснения списания.", [offer])
    return {"type": "card", "title": CHARGE_KINDS[charge_kind][0] if charge_kind else "Операции из детализации",
            "rows": rows, "buttons": [*buttons.values(), offer]}


def payments_card(profile: dict, question: str) -> dict:
    billing = profile["billing"]
    payments = billing.get("payment") or []
    rows = [{"label": "Баланс", "value": rubles(balance(profile))}]
    for payment in payments[:5]:
        amount = number(payment.get("sum", payment.get("amount")))
        if amount is not None:
            label = str(payment.get("date") or "Пополнение")
            rows.append({"label": label, "value": rubles(amount)})
    rows.append({"label": "Платежи в профиле", "value": str(len(payments))})
    offer = operator(question, 5, "Абоненту нужна помощь с проверкой зачисления платежа.",
                     ["Баланс", "Последние платежи"], offer=True)
    return {"type": "card", "title": "Платежи по вашему счёту", "rows": rows, "buttons": [offer]}
