"""Варианты ответа Jev для HTTP-фикстур чата."""

GOALS = {
    1: "mobile_data_outage",
    2: "current_plan",
    3: "voice_or_network",
    4: "billed_charge",
    5: "payment_missing",
    7: "slow_data",
    8: "switch_plan",
    9: "disable_service",
    10: "roaming",
    11: "network_setup_tethering",
    12: "recurring_fee_date",
    13: "remaining_allowance",
    14: "activate_service_or_pack",
    15: "money_balance",
}


def jev_goal(intent, decision):
    if intent == 0:
        return {"clarify": "unclear_goal", "handoff": "unsupported_goal"}[decision]
    if intent == 6:
        return {"self": "standard_number_help", "clarify": "need_block_reason",
                "handoff": "number_manual_review"}[decision]
    return GOALS.get(intent, "unknown_choice")


def jev_choices(topic, intent_id, decision, **extra):
    purpose = "undisclosed"
    if intent_id == 6:
        purpose = {"self": "preserve", "clarify": "undisclosed", "handoff": "retire"}[decision]
    target = {11: "device_function", 14: "account_option"}.get(intent_id, "other")
    return {"topic": topic, "intent_id": jev_goal(intent_id, decision), "decision": decision,
            "number_use": purpose, "authority": "ordinary", "connection_target": target, **extra}
