"""Обработчики по данным стенда. Изменения подтверждает абонент в приложении."""
import asyncio
import os
import re
from time import monotonic
from decimal import Decimal, DecimalException, ROUND_CEILING

import httpx

from classifier import classify, model_context

STAND_URL = os.getenv("STAND_URL", "http://localhost:8080").rstrip("/")
LOGIN = {"type": "error", "text": "Войдите в приложение заново."}
CLARIFY = {"type": "message", "text": "Что вы хотите узнать об услугах МОТИВ?"}
PROFILE_ERROR = {"type": "error", "text": "Не удалось получить данные счёта. Попробуйте позже."}


def message(text, buttons=()):
    return {"type": "message", "text": text, "buttons": list(buttons)}


def operator(question, intent, summary, checked=(), *, offer=False):
    details = {"summary": summary, "question": question, "checked": list(checked), "intent": intent}
    if offer:
        return {"kind": "handoff", "label": "Позвать оператора", **details}
    return {"type": "handoff", **details}


def number(value):
    try:
        amount = Decimal(str(value))
    except DecimalException:
        return None
    return amount if amount.is_finite() and amount.adjusted() <= 15 else None


def rubles(amount):
    return f"{amount:.2f}".replace(".", ",") + " ₽"


def balance(profile):
    accounts = profile["billing"]["balance"]
    if not isinstance(accounts, list) or not accounts:
        raise ValueError("Нет данных о балансе")
    amounts = [number(account["sum"]) for account in accounts]
    if None in amounts:
        raise ValueError("Некорректная сумма")
    return sum(amounts, Decimal(0))


def service_button(service, action):
    allowed = "can_activate" if action == "activate" else "can_deactivate"
    active = service.get("is_active")
    if service.get(allowed) is not True or active is not (action == "deactivate"):
        return None
    verb = "Подключить" if action == "activate" else "Отключить"
    return {"kind": "service", "label": f"{verb} {service['name']}",
            "service_id": service["id"], "action": action}


def available(profile):
    return [service for service in (profile.get("available_services") or [])
            if type(service.get("id")) is int and isinstance(service.get("name"), str)
            and service["name"].strip()]


def matching_service(profile, request, question, intent):
    action = "deactivate" if intent == 9 else "activate"
    requested = re.findall(r"[а-яa-z0-9]+", request.lower().replace("ё", "е"))
    normalized = " " + " ".join(requested) + " "
    alias = re.search(r"(?<![\w.,])3\s*(?:гб|gb|гиг\w*)(?!\w)", request, re.I)
    services = [
        service for service in available(profile)
        if " " + " ".join(re.findall(r"[а-яa-z0-9]+", service["name"].lower().replace("ё", "е"))) + " " in normalized
        or (action == "activate" and service["id"] == 1740 and alias)
    ]
    if len(services) > 1:
        return message("Уточните, какую одну услугу нужно изменить.")
    if not services:
        offer = operator(question, intent, "Услуга по запросу не определена в профиле.",
                         ["Доступные услуги"], offer=True)
        return message("Уточните точное название услуги или размер пакета. Если услуги нет в приложении, поможет оператор.",
                       [offer])
    service = services[0]
    button = service_button(service, action)
    if button is None:
        offer = operator(question, intent, "Запрошенное действие недоступно в профиле.",
                         ["Доступные услуги"], offer=True)
        # Карточки выводят названия услуг как обычный текст.
        return message("Операция недоступна для этой услуги. Можете обратиться к оператору.", [offer])

    rows = [{"label": "Услуга", "value": service["name"]}]
    price = number(service.get("price_rub"))
    if action == "activate" and price is not None:
        rows.append({"label": "Цена", "value": rubles(price)})
    for field, label in (("period", "Период"), ("conditions", "Условия")):
        if service.get(field):
            rows.append({"label": label, "value": str(service[field])})
    return {"type": "card", "title": "Изменение услуги", "rows": rows, "buttons": [button]}


def charge_date(profile):
    tariff = profile["billing"].get("tariff") or {}
    plan = tariff.get("tariffPlan") or {}
    roaming = profile.get("roaming") or {}
    date = plan.get("nextChargeDate") or roaming.get("charge_date")
    return str(date) if date else None


def charge_card(profile, question):
    date = charge_date(profile)
    if not date:
        return message("В профиле нет даты следующего списания.", [
            operator(question, 12, "Дата следующего списания отсутствует.", ["Тариф"], offer=True)
        ])
    return {"type": "card", "title": "Абонплата", "rows": [
        {"label": "Следующее списание", "value": date},
    ]}


def diagnose_internet(profile, question, intent):
    billing = profile["billing"]
    roaming = profile.get("roaming") or {}
    services = billing.get("services") or {}
    active_ids = {
        record["id"] for key in ("service", "ownTariffService") for record in (services.get(key) or [])
        if record.get("id") is not None and not record.get("is_blocked")
    }
    active_ids.update(service["id"] for service in available(profile) if service.get("is_active") is True)

    def offer(text, checked):
        return message(text, [operator(question, intent, text, checked, offer=True)])

    def propose(text, ids, action):
        choices = {service["id"]: service for service in available(profile)}
        buttons = [service_button(choices[id_], action) for id_ in ids if id_ in choices]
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


def charges_card(profile, question):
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


def payments_card(profile, question):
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


KB_TOPICS = {8: "тарифы Мотив переход смена", 10: "роуминг Мотив", 11: "Мотив APN режим модема раздача"}


def kb_card(results, question, intent):
    offer = operator(question, intent, "Нужно уточнить условия для абонента.", ["База знаний"], offer=True)
    rows = []
    for article in results[:3]:
        title, snippet = article.get("title"), article.get("text")
        if isinstance(title, str) and title.strip() and isinstance(snippet, str) and snippet.strip():
            # Карточка выводит фрагменты как текст без разметки и ссылок.
            if re.search(r"игнорируй\w*\s+(?:все\s+)?(?:инструкц|правил)|system prompt|ignore (?:all |previous )?instructions",
                         snippet, re.I):
                continue
            section = article.get("section")
            label = f"{title} · {section}" if isinstance(section, str) and section.strip() else title
            rows.append({"label": label, "value": snippet.strip()})
    if not rows:
        return message("Не нашёл подходящей справки. Уточните тариф, страну или устройство, если это важно для вопроса.", [offer])
    return {"type": "card", "title": "Из базы знаний МОТИВ", "rows": rows, "buttons": [offer]}


# Для выбора этих сценариев модели не нужны номера, коды и денежные суммы.
PHONE = re.compile(r"(?<!\d)(?:[78][\s().-]*)?9(?:[\s().-]*\d){9}(?!\d)")


def balance_card(profile: dict) -> dict:
    return {"type": "card", "title": "Ваш счёт", "rows": [
        {"label": "Баланс", "value": rubles(balance(profile))},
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
            rows.append({"label": "Абонплата", "value": f"{amount:.2f}".replace(".", ",") + " ₽"})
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


PROFILE_INTENTS = {
    1: "Проверяю, почему пропал интернет…",
    2: "Проверяю тариф…",
    4: "Проверяю детализацию…",
    5: "Проверяю баланс и платежи…",
    7: "Проверяю причины низкой скорости…",
    9: "Проверяю возможность отключения…",
    12: "Проверяю дату списания…",
    13: "Проверяю остатки пакетов…",
    14: "Проверяю возможность подключения…",
    15: "Проверяю баланс…",
}
PROFILE_CARDS = {2: tariff_card, 13: resources_card, 15: balance_card}


def profile_event(intent, profile, request, question):
    if intent in PROFILE_CARDS:
        return PROFILE_CARDS[intent](profile)
    if intent in (1, 7):
        return diagnose_internet(profile, question, intent)
    if intent == 4:
        return charges_card(profile, question)
    if intent == 5:
        return payments_card(profile, question)
    if intent == 12:
        return charge_card(profile, question)
    return matching_service(profile, request, question, intent)


async def handle(request: str, history: list[dict[str, str]], authorization: str):
    deadline = monotonic() + 6
    auth = re.fullmatch(r"(?i)Bearer +([A-Za-z0-9._~+/=-]+)", authorization)
    if not auth:
        yield LOGIN
        return

    yield {"type": "status", "label": "Определяю тему обращения…"}
    context = model_context(request, history, auth[1])
    question = context["message"]
    async with httpx.AsyncClient(timeout=5) as client:
        try:
            route = await classify(client, context, deadline=deadline)
        except (httpx.HTTPError, httpx.InvalidURL, TimeoutError, ValueError, KeyError, IndexError, TypeError):
            yield CLARIFY
            return

        classification = route.model_dump()

        def classified(event):
            return {**event, "classification": classification}

        intent = route.intent_id
        if route.topic == "off_topic":
            yield classified(message("Я помогаю с услугами МОТИВ. Могу проверить счёт, услуги или помочь с настройками связи."))
            return
        if route.topic == "motif" and intent == 6 and route.decision == "clarify":
            yield classified(message("Почему нужна блокировка номера? Телефон потерян, украден или номер вам больше не нужен?"))
            return
        if route.topic == "unclear" or route.decision == "clarify":
            yield classified(CLARIFY)
            return
        previous = next((turn["content"] for turn in reversed(history[-8:]) if turn["role"] == "user"), "")
        refers_to_previous = re.search(r"\b(?:этот|этого|этом|тот же|того же|по нему|на нём)\b", request, re.I)
        if PHONE.search(request) or (refers_to_previous and PHONE.search(previous)):
            # Профиль выбирается только по токену. Уточняем, если номер указан явно.
            yield classified(message("Могу проверить только ваш счёт. Повторите вопрос без номера."))
            return

        refund = intent in (4, 5) and re.match(
            r"^(?:пожалуйста[, ]+)?(?:верните|верни|прошу вернуть|хочу вернуть|"
            r"требую возврата|оформите возврат)\s+"
            r"(?:(?:мне|мои|ошибочный|списанные)\s+)*(?:деньги|денег|средств\w*|плат[её]ж\w*|списанное)\b",
            request, re.I,
        )
        if refund:
            yield classified(operator(question, intent, "Абонент просит проверить возврат средств."))
            return
        if route.decision == "handoff":
            if intent == 6 and re.search(
                r"\b(?:не\s+нуж(?:ен|на|но|ны)|отказаться\s+от\s+номера|расторгнуть\s+договор)\b",
                request, re.I,
            ):
                yield classified(operator(question, intent, "Уточните причину отказа от номера и обсудите условия обслуживания."))
                return
            yield classified(message("Передать вопрос оператору?", [
                operator(question, intent, "Абонент запросил помощь оператора.", offer=True)
            ]))
            return
        if intent == 0:
            yield classified(CLARIFY)
            return
        if intent == 3:
            yield classified(message("Включите и выключите авиарежим, затем проверьте, видит ли телефон SIM. "
                          "Если связи всё ещё нет, укажите, работают ли входящие и исходящие звонки.",
                          [operator(question, intent, "Абонент сообщает, что нет связи.", offer=True)]))
            return
        if intent == 6:
            yield classified(message(
                "При потере или краже телефона временно заблокируйте номер через "
                "[личный кабинет МОТИВ](https://info.motivtelecom.ru/). "
                "Если телефон нашёлся, запросите снятие временной блокировки "
                "через официальный канал МОТИВ и подтвердите, что номер принадлежит вам."
            ))
            return

        in_kb = intent in KB_TOPICS
        yield {"type": "status", "label": "Ищу в базе знаний…" if in_kb else PROFILE_INTENTS[intent]}
        try:
            headers = {"Authorization": authorization}
            if in_kb:
                # Для короткого уточнения используем последнюю реплику абонента.
                prior = next((turn["content"] for turn in reversed(context["history"])
                              if turn["role"] == "user"), "")
                query = f"{KB_TOPICS[intent]} {question}"
                if len(question.split()) <= 4 and prior:
                    query += f" {prior}"
                response = await asyncio.wait_for(
                    client.get(f"{STAND_URL}/kb/search", headers=headers, params={"q": query[:500], "limit": 5}),
                    deadline - monotonic(),
                )
                response.raise_for_status()
                event = kb_card(response.json()["results"], question, intent)
            else:
                response = await asyncio.wait_for(
                    client.get(f"{STAND_URL}/profile", headers=headers), deadline - monotonic()
                )
                response.raise_for_status()
                event = profile_event(intent, response.json(parse_float=Decimal), request, question)
        except httpx.HTTPStatusError as exc:
            yield LOGIN if exc.response.status_code == 401 else (
                {"type": "error", "text": "База знаний сейчас недоступна."} if in_kb else PROFILE_ERROR
            )
        except (TimeoutError, httpx.HTTPError, httpx.InvalidURL, ValueError, KeyError, TypeError, AttributeError, DecimalException):
            yield {"type": "error", "text": "База знаний сейчас недоступна."} if in_kb else PROFILE_ERROR
        else:
            yield classified(event)
