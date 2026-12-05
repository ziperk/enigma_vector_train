"""Доступность услуг и кнопки подтверждения для приложения."""
import re

from ..responses.events import ACTIVATION_LIST_TITLE, DEACTIVATION_LIST_TITLE, message, operator
from .account import number, resources_card, rubles


PROMISED_PAYMENT = re.compile(r"\b(?:обещанн\w*|отложенн?\w*|доверительн\w*) плат[её]ж\w*\b", re.I)
ACTIVATE_PAYMENT = re.compile(r"\b(?:взять|подключ\w*|нуж\w*|оформ\w*|получ\w*)\b", re.I)
_SERVICE_STATUS = r"(?:подключ[её]н[ао]?|актив(?:ен|на|но))"
_SERVICE_OWNER = r"(?:у меня|на мо[её]м номере)"
_STATUS_REQUESTS = tuple(re.compile(pattern, re.I) for pattern in (
    rf"{_SERVICE_STATUS} ли (?:{_SERVICE_OWNER} )?(?P<name>.+?)(?: {_SERVICE_OWNER})?",
    rf"{_SERVICE_OWNER} {_SERVICE_STATUS} (?P<name>.+)",
    rf"(?:есть ли (?:{_SERVICE_OWNER} )?|{_SERVICE_OWNER} есть )(?P<name>(?:услуга|подписка|пакет) .+)",
    r"(?:статус (?:услуги|подписки|пакета)) (?P<name>.+)",
))
_STATUS_QUESTION = re.compile(
    rf"(?:{_SERVICE_OWNER} )?(?P<name>.+?) (?:{_SERVICE_OWNER} )?{_SERVICE_STATUS}(?: {_SERVICE_OWNER})?\?",
    re.I,
)
_PRESENCE_QUESTION = re.compile(rf"(?:есть ли {_SERVICE_OWNER}|{_SERVICE_OWNER} есть) (?P<name>.+)", re.I)


def requests_promised_payment(text: str) -> bool:
    return bool(PROMISED_PAYMENT.search(text) and ACTIVATE_PAYMENT.search(text)
                and not re.search(r"\b(?:отключ\w*|отмен\w*|не (?:хочу|нуж\w*|подключ\w*)|верн\w*)\b", text, re.I))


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


def service_status_name(request: str, *, allow_presence: bool = False) -> str | None:
    """Выделить название из вопроса о текущем статусе услуги."""
    text = " ".join(request.split())
    text = re.sub(r"^(?:(?:пожалуйста|подскажи(?:те)?|проверь(?:те)?|хочу узнать|узнать)[, ]+)+",
                  "", text, flags=re.I)
    if re.match(r"^(?:как(?:ие|ая|ой)|что|сколько)\b", text, re.I):
        return None
    match = _STATUS_QUESTION.fullmatch(text)
    if match is None:
        clean = text.rstrip(" .?!")
        for pattern in _STATUS_REQUESTS:
            if match := pattern.fullmatch(clean):
                break
        if match is None and allow_presence:
            match = _PRESENCE_QUESTION.fullmatch(clean)
    if match is None:
        return None
    name = match["name"].strip(" «»\"'?.!")
    if re.search(r"\bне$", name, re.I) or _words(name).strip() in ("", "услуга", "подписка", "пакет"):
        return None
    return name


def activation_catalogue(services: list[dict], question: str) -> dict:
    rows, buttons = [], {}
    for service in services:
        if service["id"] in buttons or (button := service_button(service, "activate")) is None:
            continue
        price = number(service.get("price_rub"))
        rows.append({"label": service["name"], "value": rubles(price) if price is not None else "Условия по кнопке"})
        buttons[service["id"]] = button
    if not buttons:
        offer = operator(question, 14, "Абонент ищет услугу для подключения.", ["Доступные услуги"], offer=True)
        return message("Сейчас в вашем профиле нет услуг, которые можно подключить самостоятельно. Оператор поможет подобрать вариант.", [offer])
    return {
        "type": "card", "title": ACTIVATION_LIST_TITLE, "rows": rows, "buttons": list(buttons.values()),
        "follow_up": "Выберите услугу, чтобы посмотреть условия и подтвердить подключение в приложении.",
    }


def connected_services(profile: dict, catalogue: list[dict]) -> dict[int, dict]:
    connected = {service["id"]: service for service in catalogue if service.get("is_active") is True}
    billing = (profile.get("billing") or {}).get("services") or {}
    for service in (billing.get("service") or []) + (billing.get("ownTariffService") or []):
        service_id, name = service.get("id"), service.get("fullName")
        if type(service_id) is int and isinstance(name, str) and name.strip():
            connected.setdefault(service_id, {"id": service_id, "name": name})
    return connected


def _service_name_key(name: str) -> str:
    return re.sub(r"^(?:услуга|услуги|услугу|подписка|подписки|подписку|пакет|пакета|пакету) ",
                  "", _words(name).strip())


def _service_status_card(profile: dict, name: str, catalogue: list[dict]) -> dict:
    billed = connected_services(profile, [])
    wanted = _service_name_key(name)
    matches = {service["id"]: service for service in [*catalogue, *billed.values()]
               if _service_name_key(service["name"]) == wanted}
    if not matches:
        return message("Не удалось подтвердить статус этой услуги по профилю. Проверьте её название в приложении.")
    if len(matches) > 1:
        return message("В профиле несколько услуг с таким названием. Уточните, какую услугу нужно проверить.")
    service_id, service = next(iter(matches.items()))
    statuses = {item["is_active"] for item in catalogue
                if item["id"] == service_id and type(item.get("is_active")) is bool}
    if service_id in billed:
        statuses.add(True)
    if len(statuses) != 1:
        return message("Не удалось однозначно определить статус этой услуги по профилю.")
    return {"type": "card", "title": "Статус услуги", "rows": [
        {"label": service["name"], "value": "Подключено" if True in statuses else "Не подключено"},
    ]}


def connected_services_card(profile: dict, request: str) -> dict:
    catalogue = available(profile)
    if name := service_status_name(request, allow_presence=True):
        return _service_status_card(profile, name, catalogue)
    connected = connected_services(profile, catalogue)
    rows = [{"label": service["name"], "value": "Подключено"} for service in connected.values()]
    title = "Ваши подключённые услуги"
    if re.search(r"\bпакет(?:ы|ов|ам|ами|ах)?\b", request, re.I):
        title = "Подключённые пакеты и услуги"
        if (profile.get("billing") or {}).get("resourcePack"):
            rows.extend(resources_card(profile)["rows"])
    if not rows:
        return message("В профиле нет данных о подключённых услугах и пакетах.")
    return {"type": "card", "title": title, "rows": rows}


def deactivation_catalogue(profile: dict, catalogue: list[dict], question: str) -> dict:
    connected = connected_services(profile, catalogue)

    offer = operator(question, 9, "Абонент хочет отключить одну из подключённых услуг.", ["Доступные услуги"], offer=True)
    if not connected:
        return message("В профиле не вижу подключённых услуг, которые можно проверить. Если услуга отображается у вас в приложении, поможет оператор.", [offer])

    rows, buttons = [], []
    for service in connected.values():
        button = service_button(service, "deactivate")
        if button:
            rows.append({"label": service["name"], "value": "Можно отключить"})
            buttons.append(button)
        else:
            rows.append({"label": service["name"], "value": "Через оператора", "requires_operator": True})
    if len(buttons) < len(rows):
        buttons.append(offer)
    return {
        "type": "card", "title": DEACTIVATION_LIST_TITLE, "rows": rows, "buttons": buttons,
        "follow_up": "Выберите услугу и укажите причину отключения. Затем приложение попросит подтвердить действие по SMS."
        if any(button["kind"] == "service" for button in buttons)
        else "Чтобы проверить возможность отключения, позовите оператора.",
    }


def matching_service(profile: dict, request: str, question: str, intent: int) -> dict:
    action = "deactivate" if intent == 9 else "activate"
    catalogue = available(profile)
    normalized = _words(request)
    promised_payment = action == "activate" and PROMISED_PAYMENT.search(request)
    alias = re.search(r"(?<![\w.,])3\s*(?:гб|gb|гиг\w*)(?!\w)", request, re.I)
    services = [
        service for service in catalogue
        if _words(service["name"]) in normalized
        or (action == "activate" and service["id"] == 1740 and alias)
        or (promised_payment and PROMISED_PAYMENT.search(service["name"]))
    ]
    if len(services) != 1:
        if promised_payment and not services:
            offer = operator(question, 14, "Абонент хочет подключить обещанный платёж.",
                             ["Доступные услуги"], offer=True)
            return message("Понял, вам нужен обещанный платёж. В списке доступных услуг по вашему номеру его сейчас нет. Оператор сможет проверить условия подключения и доступную сумму.", [offer])
        if action == "activate":
            return activation_catalogue(services if promised_payment else catalogue, question)
        return deactivation_catalogue(profile, catalogue, question)
    service = services[0]
    button = service_button(service, action)
    if button is None:
        offer = operator(question, intent, "Запрошенное действие недоступно в профиле.",
                         ["Доступные услуги"], offer=True)
        if promised_payment:
            if service.get("is_active") is True:
                return message("Обещанный платёж уже подключён. Если нужно уточнить условия или доступную сумму, позовите оператора.", [offer])
            return message("Для вашего номера сейчас недоступно самостоятельное подключение обещанного платежа. Оператор поможет проверить, какие варианты доступны.", [offer])
        return message("Операция недоступна для этой услуги. Можете обратиться к оператору.", [offer])

    rows = [{"label": "Услуга", "value": service["name"]}]
    price = number(service.get("price_rub"))
    if action == "activate" and price is not None:
        rows.append({"label": "Цена", "value": rubles(price)})
    for field, label in (("period", "Период"), ("conditions", "Условия")):
        if service.get(field):
            rows.append({"label": label, "value": str(service[field])})
    card = {"type": "card", "title": "Изменение услуги", "rows": rows, "buttons": [button]}
    if promised_payment:
        card["follow_up"] = "Нажмите кнопку, чтобы посмотреть доступную сумму и условия перед подтверждением."
    elif action == "deactivate":
        card["follow_up"] = "Нажмите «Отключить», укажите причину и подтвердите действие по SMS."
    return card
