"""Объяснение списаний и проверка последних платежей."""
import re

from ..events import message, operator
from .account import balance, number, rubles
from .services import available, service_button


LAST_PAYMENT_REQUEST = "Проверьте последнее пополнение счёта"
CHARGE_KINDS = {
    "call": ("Списания за звонки", r"звон(?:ок|ки|ков|ка)|вызов\w*"),
    "sms": ("Списания за SMS", r"смс|sms|сообщени\w*"),
    "fee": ("Плата за услуги и тариф", r"тариф\w*|абонплат\w*|подписк\w*"),
}
SHORT_CHARGE = re.compile(r"(?:за |по )?(?:звон(?:ок|ки|ков|ка)|вызов\w*|смс|sms|сообщени\w*|тариф\w*|абонплат\w*|подписк\w*)[.!?]?", re.I)


def charges_card(profile: dict, question: str, request: str) -> dict:
    operations = (profile.get("detalization") or {}).get("operations") or []
    charge_kind = next((kind for kind, (_, pattern) in CHARGE_KINDS.items()
                        if re.search(rf"\b(?:за|по) (?:{pattern})\b", request, re.I)
                        or re.fullmatch(rf"(?:{pattern})[.!?]?", request, re.I)), None)
    if charge_kind:
        operations = [operation for operation in operations if operation.get("type") == charge_kind]
    services = {service["id"]: service for service in available(profile)}
    kinds = {"fee": "Плата за услугу или тариф", "call": "Звонок", "sms": "SMS"}
    rows, buttons = [], {}
    for operation in operations[:5]:
        price = number(operation.get("price"))
        if price is None:
            continue
        service = services.get(operation.get("service_id"))
        name = kinds.get(operation.get("type"), "Операция")
        if service and operation.get("type") == "fee":
            name = service["name"]
            if price > 0 and (button := service_button(service, "deactivate")):
                buttons[service["id"]] = button
        rows.append({"label": name, "value": rubles(price)})
    offer = operator(question, 4, "Абонент просит уточнить причину списания.",
                     ["Детализация"], offer=True)
    if not rows:
        if charge_kind:
            title = CHARGE_KINDS[charge_kind][0].lower()
            return message(f"В доступной детализации не нашёл операции по запросу «{title}». Если списание было, его сможет проверить оператор.", [offer])
        return message("В профиле нет операций с суммами для объяснения списания.", [offer])
    if charge_kind:
        return {"type": "card", "title": CHARGE_KINDS[charge_kind][0], "rows": rows,
                "buttons": [*buttons.values(), offer],
                "follow_up": "Если нужно выяснить причину конкретного списания из списка, позовите оператора."}
    return {"type": "card", "title": "Операции из детализации", "rows": rows,
            "buttons": [*buttons.values(), offer]}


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
