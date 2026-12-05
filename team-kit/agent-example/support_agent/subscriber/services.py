"""Доступность услуг и кнопки подтверждения для приложения."""
import re

from ..dialogue import ONE_SERVICE, SERVICE_NAME
from ..events import clarification, message, operator
from .account import number, rubles


def available(profile: dict) -> list[dict]:
    return [
        service for service in (profile.get("available_services") or [])
        if type(service.get("id")) is int
        and isinstance(service.get("name"), str)
        and service["name"].strip()
    ]


def service_button(service: dict, action: str) -> dict | None:
    allowed = "can_activate" if action == "activate" else "can_deactivate"
    active = service.get("is_active")
    if service.get(allowed) is not True or active is not (action == "deactivate"):
        return None
    verb = "Подключить" if action == "activate" else "Отключить"
    return {"kind": "service", "label": f"{verb} {service['name']}",
            "service_id": service["id"], "action": action}


def _words(text: str) -> str:
    words = re.findall(r"[а-яa-z0-9]+", text.lower().replace("ё", "е"))
    # Пробелы по краям позволяют искать полное название, включая границы запроса.
    return " " + " ".join(words) + " "


def matching_service(profile: dict, request: str, question: str, intent: int) -> dict:
    action = "deactivate" if intent == 9 else "activate"
    normalized = _words(request)
    alias = re.search(r"(?<![\w.,])3\s*(?:гб|gb|гиг\w*)(?!\w)", request, re.I)
    services = [
        service for service in available(profile)
        if _words(service["name"]) in normalized
        or (action == "activate" and service["id"] == 1740 and alias)
    ]
    if len(services) > 1:
        return clarification(ONE_SERVICE, intent)
    if not services:
        offer = operator(question, intent, "Услуга по запросу не определена в профиле.",
                         ["Доступные услуги"], offer=True)
        prompt = SERVICE_NAME
        return clarification(f"{prompt} Если услуги нет в приложении, поможет оператор.",
                             intent, [offer], pending_question=prompt)
    service = services[0]
    button = service_button(service, action)
    if button is None:
        offer = operator(question, intent, "Запрошенное действие недоступно в профиле.",
                         ["Доступные услуги"], offer=True)
        return message("Операция недоступна для этой услуги. Можете обратиться к оператору.", [offer])

    rows = [{"label": "Услуга", "value": service["name"]}]
    price = number(service.get("price_rub"))
    if action == "activate" and price is not None:
        rows.append({"label": "Цена", "value": rubles(price)})
    for field, label in (("period", "Период"), ("conditions", "Условия")):
        if service.get(field):
            rows.append({"label": label, "value": str(service[field])})
    return {"type": "card", "title": "Изменение услуги", "rows": rows, "buttons": [button]}
