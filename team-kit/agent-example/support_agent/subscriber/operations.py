"""Объяснение списаний и проверка последних платежей."""
from ..events import message, operator
from .account import balance, number, rubles
from .services import available, service_button


def charges_card(profile: dict, question: str) -> dict:
    operations = ((profile.get("detalization") or {}).get("operations") or [])[:5]
    services = {service["id"]: service for service in available(profile)}
    kinds = {"fee": "Плата за услугу или тариф", "call": "Звонок", "sms": "SMS"}
    rows, buttons = [], {}
    for operation in operations:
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
        return message("В профиле нет операций с суммами для объяснения списания.", [offer])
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
    offer = operator(question, 5, "Абонент сообщает, что платёж не зачислился.",
                     ["Баланс", "Последние платежи"], offer=True)
    return {"type": "card", "title": "Платёж не зачислился", "rows": rows, "buttons": [offer]}
