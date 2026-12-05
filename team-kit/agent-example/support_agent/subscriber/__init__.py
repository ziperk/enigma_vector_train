"""Выбор ответа для обращений, которым нужны данные профиля."""
from ..dialogue.state import CONNECTED_SERVICES_INTENT
from .account import balance_card, charge_card, resources_card, tariff_card
from .internet import diagnose_internet
from .operations import charges_card, payments_card
from .services import connected_services_card, matching_service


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
    CONNECTED_SERVICES_INTENT: "Проверяю подключённые услуги…",
}


def profile_event(intent: int, profile: dict, request: str, question: str, *, last_charge: bool = False) -> dict:
    match intent:
        case 1 | 7:
            return diagnose_internet(profile, question, intent)
        case 2:
            return tariff_card(profile)
        case 4:
            return charges_card(profile, question, request)
        case 5:
            return payments_card(profile, question)
        case 12:
            return charge_card(profile, question, last=last_charge)
        case 13:
            return resources_card(profile)
        case 15:
            return balance_card(profile)
        case _ if intent == CONNECTED_SERVICES_INTENT:
            return connected_services_card(profile, request)
        case _:
            return matching_service(profile, request, question, intent)
