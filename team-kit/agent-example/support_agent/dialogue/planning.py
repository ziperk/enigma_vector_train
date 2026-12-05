"""Переход между ходами после семантической классификации реплики."""

from dataclasses import dataclass

from ..classification.prompts import Classification, ContextualClassification
from .state import CONNECTED_SERVICES_INTENT, READ_OFFERS, TOPIC_NAMES, choice_question
from ..responses.events import CLARIFY, message
from ..knowledge.articles import KB_TOPICS


ACCOUNT_TOPIC_IDS = {2, 4, 5, 12, 13, 15, CONNECTED_SERVICES_INTENT}
READ_TOPIC_IDS = ACCOUNT_TOPIC_IDS | KB_TOPICS.keys()
OPTION_LABELS = ({"1", "первое", "первый вариант"}, {"2", "второе", "второй вариант"})


@dataclass(frozen=True)
class TurnPlan:
    route: Classification
    state: dict | None = None
    reply: dict | None = None
    reference_turn: int = 0


def choose_topic(first: int, second: int) -> TurnPlan:
    question = choice_question(first, second)
    state = {"active_intent": first, "alternative_intent": second, "pending_question": question}
    buttons = [{"kind": "reply", "label": TOPIC_NAMES[intent]} for intent in (first, second)]
    return TurnPlan(Classification(topic="motif", intent_id=0, decision="clarify"),
                    reply={**message(question, buttons), "dialogue_state": state})


def selected_read_topic(text: str, context: dict) -> ContextualClassification | None:
    """Выбор из показанного меню однозначен даже при недоступности модели."""
    state = context.get("dialogue_state", {})
    if not state.get("alternative_intent"):
        return None
    answer = text.strip().casefold().rstrip(".!")
    question = state["pending_question"]
    options = [state["active_intent"], state["alternative_intent"]]
    for intent, ordinals in zip(options, OPTION_LABELS):
        if intent not in READ_TOPIC_IDS or (answer != TOPIC_NAMES[intent] and answer not in ordinals):
            continue
        # При повторном показе меню условия содержатся в исходном вопросе.
        reference = 0
        for turn in reversed(context["history"]):
            if turn["role"] == "user":
                reference += 1
            elif turn.get("offered_topics") != options and turn["content"] != question:
                break
        return ContextualClassification(topic="motif", intent_id=intent, decision="self",
                                        dialogue_act="followup", reference_turn=min(reference, 20))
    return None


def resolve_turn(route: Classification, state: dict | None) -> TurnPlan:
    if not isinstance(route, ContextualClassification):
        return TurnPlan(route, state)
    act = route.dialogue_act
    if act == "ambiguous" and route.alternative_intent:
        return choose_topic(route.intent_id, route.alternative_intent)
    if act == "accept_offer":
        offer = READ_OFFERS.get(state["active_intent"]) if state else None
        if offer and offer[1] == state.get("offered_step"):
            result = Classification(topic="motif", intent_id=offer[2], decision="self")
            if offer[1] == "charge_terms":
                return TurnPlan(result, reply={
                    **message("Чтобы абонплата списалась, к дате списания на балансе должно хватать денег на тариф. "
                              "Размер абонплаты можно посмотреть в карточке тарифа, а текущий баланс — на главном экране."),
                    "dialogue_state": {"active_intent": result.intent_id},
                })
            return TurnPlan(result)
        # Ответ на нераспознанное предложение сам по себе не разрешает никакого действия.
        if not state:
            return TurnPlan(Classification(topic="unclear", intent_id=0, decision="clarify"), reply=CLARIFY)
        act = "unanswered"
    if act == "close":
        return TurnPlan(Classification(topic="unclear", intent_id=0, decision="clarify"),
                        reply=message("Хорошо, закроем этот вопрос."))
    if act == "unanswered" and state and (route.decision != "handoff" or route.dialogue_act == "accept_offer"):
        if state.get("alternative_intent"):
            return choose_topic(state["active_intent"], state["alternative_intent"])
        return TurnPlan(Classification(topic="motif", intent_id=state["active_intent"], decision="clarify"), state)
    if not state or state.get("alternative_intent") or act in ("correction", "new_request"):
        return TurnPlan(route, reference_turn=route.reference_turn)
    # Продолжение справочного ответа может уточнять лишь один его аспект. Указание
    # модели, что это followup, ещё не является сообщением абонента о новой неисправности.
    if (act == "followup" and route.topic == "motif" and route.decision != "handoff"
            and state["active_intent"] in KB_TOPICS and route.intent_id != state["active_intent"]):
        return TurnPlan(Classification(topic="motif", intent_id=state["active_intent"], decision="self"),
                        state, reference_turn=route.reference_turn or 1)
    return TurnPlan(route, state if route.intent_id == state["active_intent"] else None,
                    reference_turn=route.reference_turn)
