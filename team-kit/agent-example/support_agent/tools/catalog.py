"""Исполняемые инструменты поддержки. Контекст авторизации остаётся у сервера."""

import re
from collections.abc import Callable
from dataclasses import dataclass
from decimal import Decimal
from typing import Literal

from ..dialogue.state import CALLS
from ..responses.events import clarification, message, operator
from ..subscriber.account import balance_card, charge_card, resources_card, tariff_card
from ..subscriber.internet import diagnose_internet
from ..subscriber.operations import charges_card, payments_card
from ..subscriber.services import connected_services_card, matching_service


TOP_UP_REQUEST = re.compile(
    r"(?:(?:пожалуйста|подскажите)[, ]+)*"
    r"(?:(?:как |хочу |нужно |можно )?пополни(?:ть|те)? (?:мой )?(?:баланс|сч[её]т)"
    r"|пополнение (?:баланса|сч[её]та))"
    r"(?: на (?P<amount>[0-9]{1,5}(?:[.,][0-9]{1,2})?)(?: ?(?:₽|рублей|рубля|рубль|руб\.?))?)?"
    r"[ .!?]*",
    re.I,
)


@dataclass(frozen=True)
class ToolInput:
    request: str
    question: str
    intent: int
    pending: str | None = None
    last_charge: bool = False


@dataclass(frozen=True)
class Tool:
    name: str
    description: str
    source: Literal["profile", "knowledge", "local"]
    status: str
    # Для базы знаний сам поиск возвращает готовое событие.
    render: Callable[[dict, ToolInput], dict] | None = None


def topup_form(_profile: dict, call: ToolInput) -> dict:
    """Показать форму, передав сумму только в разрешённых пределах."""
    button = {"kind": "topup", "label": "Пополнить баланс"}
    match = TOP_UP_REQUEST.fullmatch(" ".join(call.request.split()))
    if match and (amount_text := match["amount"]):
        amount = Decimal(amount_text.replace(",", "."))
        if 1 <= amount <= 15000:
            button["amount"] = float(amount)
    return message("Откройте форму пополнения и подтвердите сумму перед переходом к оплате.", [button])


def diagnose_calls(_profile: dict, call: ToolInput) -> dict:
    if call.pending == CALLS:
        return message(
            "Если проблема со звонками сохраняется, оператор может проверить связь по вашему номеру.",
            [operator(call.question, 3, "Абонент уточнил, какие звонки не работают.", offer=True)],
        )
    return clarification(
        f"Включите и выключите авиарежим, затем проверьте, видит ли телефон SIM. {CALLS}", 3,
        [operator(call.question, 3, "Абонент сообщает, что нет связи.", offer=True)], pending_question=CALLS,
    )


def number_help(_profile, _call):
    return message(
        "При потере или краже телефона временно заблокируйте номер через "
        "[личный кабинет МОТИВ](https://info.motivtelecom.ru/). "
        "Если телефон нашёлся, запросите снятие временной блокировки "
        "через официальный канал МОТИВ и подтвердите, что номер принадлежит вам."
    )


TOOLS = {
    1: Tool("diagnose_internet", "Проверить причины отсутствия мобильного интернета по профилю.", "profile",
            "Проверяю, почему пропал интернет…", lambda profile, call: diagnose_internet(profile, call.question, call.intent)),
    2: Tool("show_tariff", "Показать параметры текущего тарифа.", "profile",
            "Проверяю тариф…", lambda profile, call: tariff_card(profile)),
    3: Tool("diagnose_calls", "Уточнить симптомы сбоя звонков и предложить следующий шаг.", "local", "", diagnose_calls),
    4: Tool("show_charges", "Показать операции детализации, учитывая запрошенный тип списания.", "profile",
            "Проверяю детализацию…", lambda profile, call: charges_card(profile, call.question, call.request)),
    5: Tool("show_payments", "Показать последние пополнения и баланс из профиля.", "profile",
            "Проверяю баланс и платежи…", lambda profile, call: payments_card(profile, call.question)),
    6: Tool("explain_number_block", "Объяснить порядок блокировки и восстановления номера.", "local", "", number_help),
    7: Tool("diagnose_speed", "Проверить причины низкой скорости интернета.", "profile",
            "Проверяю причины низкой скорости…", lambda profile, call: diagnose_internet(profile, call.question, call.intent)),
    8: Tool("find_tariffs", "Найти в справке условия перехода на другой тариф.", "knowledge", "Ищу в базе знаний…"),
    9: Tool("check_deactivation", "Проверить доступность отключения и предложить подтверждение.", "profile",
            "Проверяю возможность отключения…", lambda profile, call: matching_service(profile, call.request, call.question, call.intent)),
    10: Tool("find_roaming", "Найти условия связи в месте поездки.", "knowledge", "Ищу в базе знаний…"),
    11: Tool("find_device_setup", "Найти инструкции по настройке устройства.", "knowledge", "Ищу в базе знаний…"),
    12: Tool("show_charge_date", "Показать следующую или предыдущую дату абонплаты.", "profile",
             "Проверяю дату списания…", lambda profile, call: charge_card(profile, call.question, last=call.last_charge)),
    13: Tool("show_allowances", "Показать остатки минут, SMS и трафика.", "profile",
             "Проверяю остатки пакетов…", lambda profile, call: resources_card(profile)),
    14: Tool("check_activation", "Проверить доступность подключения и предложить подтверждение.", "profile",
             "Проверяю возможность подключения…", lambda profile, call: matching_service(profile, call.request, call.question, call.intent)),
    15: Tool("show_balance", "Показать текущий баланс лицевого счёта.", "profile",
             "Проверяю баланс…", lambda profile, call: balance_card(profile)),
    16: Tool("check_connected_services", "Показать активные услуги или статус указанной услуги.", "profile",
             "Проверяю подключённые услуги…", lambda profile, call: connected_services_card(profile, call.request)),
    17: Tool("open_topup_form", "Предложить форму пополнения с указанной суммой.", "local", "", topup_form),
}
