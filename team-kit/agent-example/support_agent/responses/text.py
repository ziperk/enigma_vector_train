"""Факты карточки и возможный следующий шаг до генерации текста."""

import re

from ..dialogue.state import BALANCE_OFFER, CHARGE_TERMS_OFFER, CONNECTED_SERVICES_INTENT, TARIFF_OFFER


CARD_FOLLOWUPS = {
    2: TARIFF_OFFER,
    4: "Если хотите оспорить списание, позовите оператора.",
    5: "Какое пополнение вы хотите проверить подробнее?",
    15: BALANCE_OFFER,
}
TARIFF_DISPLAY = re.compile(r"не\s+(?:отображ|показы|видн|виж|тот)|(?:друг|неверн)\w*\s+тариф", re.I)


def prepare_card(event: dict, intent: int, question: str) -> dict:
    if event["type"] != "card" or event.get("collapsible_sources"):
        return event
    rows = event.get("rows", [])
    if len(rows) == 1 and not event.get("text") and intent not in (9, 14, CONNECTED_SERVICES_INTENT):
        event = {**event, "text": f"{rows[0]['label']}: {rows[0]['value']}."}
    if "follow_up" in event or (event.get("dialogue_state") or {}).get("pending_question"):
        return event
    follow_up = CARD_FOLLOWUPS.get(intent)
    if intent == 12 and any(row["label"] == "Следующее списание" for row in rows):
        follow_up = CHARGE_TERMS_OFFER
    if intent == 2 and TARIFF_DISPLAY.search(question):
        follow_up = ("Здесь указан тариф из профиля. Подскажите, где именно тариф не отображается: "
                     "на главном экране или в разделе «Тариф»?")
    return {**event, "follow_up": follow_up} if follow_up else event
