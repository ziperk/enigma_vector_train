"""Учёт токенов и стоимости всех попыток при сравнении классификаторов."""

import json
from collections import defaultdict
from datetime import datetime, timezone
from decimal import Decimal, InvalidOperation
from pathlib import Path
from urllib.parse import urlsplit


INPUT = "input_per_million_usd"
CACHED = "cached_input_per_million_usd"
OUTPUT = "output_per_million_usd"
MILLION = Decimal(1_000_000)
PRICE_SNAPSHOT = "2026-12-05"

# Официальные интервалы праздничных дней, включая переносы.
# https://english.www.gov.cn/policies/featured/202511/04/content_WS6909c915c6d00ca5f9a074f7.html
# https://english.www.gov.cn/policies/latestreleases/202611/06/content_WS6aed74dcc6d00ca5f9a0e22e.html
CN_HOLIDAYS = {
    2026: [(101, 103), (215, 223), (404, 406), (501, 505), (619, 621), (925, 927), (1001, 1007)],
    2027: [(101, 103), (205, 213), (403, 405), (501, 505), (609, 609), (915, 915), (1001, 1007)],
}


def official_prices(providers):
    """Тарифы прямых API для настроенных моделей. Сохраняются в отчёте вместе с источником."""
    prices = {}
    for provider in providers:
        url = urlsplit(provider.base_url)
        if url.scheme != "https":
            continue
        model = provider.model
        if url.hostname == "api.typesafe.ai" and model == "jev-latest":
            rates = {INPUT: "0.042", CACHED: "0.042", OUTPUT: "0", "source": "https://typesafe.ai/pricing"}
        elif url.hostname == "api.openai.com" and model in {"gpt-5.4-mini", "gpt-5.4-mini-2026-03-17"}:
            rates = {INPUT: "0.75", CACHED: "0.075", OUTPUT: "4.50",
                     "source": "https://developers.openai.com/api/docs/models/gpt-5.4-mini"}
        elif url.hostname == "api.deepseek.com" and model in {"deepseek-flash", "deepseek-v4-flash", "deepseek-v4-pro"}:
            if model == "deepseek-v4-pro":
                base, cached, output = "0.66", "0.022", "1.98"
            else:
                base, cached, output = "0.15", "0.003", "0.60"
            rates = {INPUT: base, CACHED: cached, OUTPUT: output, "schedule": "deepseek_peak_double",
                     "source": "https://api-docs.deepseek.com/quick_start/pricing/"}
        else:
            continue
        prices.setdefault(provider.source, {})[model] = {**rates, "as_of": PRICE_SNAPSHOT}
    return prices


def _amount(value):
    if type(value) not in (int, float, str, Decimal):
        return None
    try:
        number = Decimal(str(value))
    except InvalidOperation:
        return None
    if number.is_finite() and 0 <= number < 10**15:
        return number
    return None


def load_prices(path: Path | None):
    """Прочитать фиксированные USD-ставки за 1 млн токенов для заданной пары провайдер/модель."""
    if path is None:
        return {}
    with Path(path).open(encoding="utf-8") as file:
        prices = json.load(file, parse_float=Decimal)
    if not isinstance(prices, dict):
        raise ValueError("Тарифы должны быть JSON-объектом с ключами провайдеров")
    for provider, models in prices.items():
        if not isinstance(models, dict) or not provider.strip():
            raise ValueError("Укажите провайдера и объект с тарифами моделей")
        for model, rates in models.items():
            if (not model.strip() or not isinstance(rates, dict) or set(rates) != {INPUT, CACHED, OUTPUT}
                    or any(_amount(value) is None for value in rates.values())):
                raise ValueError(f"{provider}/{model}: нужны три неотрицательные USD-ставки "
                                 f"{INPUT}, {CACHED}, {OUTPUT}")
            models[model] = {key: str(_amount(value)) for key, value in rates.items()}
    return prices


def _deepseek_multiplier(timestamp):
    if type(timestamp) not in (float, int):
        return None
    try:
        at = datetime.fromtimestamp(timestamp, timezone.utc)
    except (ValueError, OverflowError, OSError):
        return None
    if at.weekday() >= 5 or not (1 <= at.hour < 4 or 6 <= at.hour < 10):
        return 1
    # В этих окнах в Пекине тот же календарный день. Для ещё не внесённого
    # года в будний день оценку можно получить, указав свой фиксированный тариф.
    if at.year not in CN_HOLIDAYS:
        return None
    day = 100 * at.month + at.day
    return 1 if any(first <= day <= last for first, last in CN_HOLIDAYS[at.year]) else 2


def _count(usage, name):
    count = usage.get(name)
    return count if type(count) is int and count >= 0 else None


def attempt_cost(attempt, prices):
    """Стоимость попытки в USD и основание: reported, estimated или unknown."""
    usage = attempt["usage"]
    reported = _amount(usage.get("cost"))
    if reported is not None:
        return reported, "reported"
    rates = prices.get(attempt["provider"], {}).get(attempt["model"])
    if rates is None:
        return None, "unknown"
    input_rate, cached_rate, output_rate = (Decimal(str(rates[key])) for key in (INPUT, CACHED, OUTPUT))
    prompt = _count(usage, "prompt_tokens")
    completion = _count(usage, "completion_tokens")
    cached = _count(usage, "cached_tokens")
    if prompt is None or (output_rate and completion is None):
        return None, "unknown"
    if cached is None and input_rate != cached_rate and prompt:
        return None, "unknown"
    if cached is not None and cached > prompt:
        return None, "unknown"
    multiplier = 1
    if rates.get("schedule") == "deepseek_peak_double":
        multiplier = _deepseek_multiplier(attempt.get("started_at"))
        if multiplier is None:
            return None, "unknown"
    cached = cached or 0
    tokens_usd = (prompt - cached) * input_rate + cached * cached_rate + (completion or 0) * output_rate
    return multiplier * tokens_usd / MILLION, "estimated"


def _totals(attempts, prices):
    tokens = {"prompt_tokens": 0, "completion_tokens": 0, "cached_tokens": 0}
    missing = {key: 0 for key in tokens}
    costs = {"reported": Decimal(0), "estimated": Decimal(0)}
    unknown_cost = 0
    for attempt in attempts:
        for key in tokens:
            count = _count(attempt["usage"], key)
            if count is None:
                missing[key] += 1
            else:
                tokens[key] += count
        amount, source = attempt_cost(attempt, prices)
        if amount is None:
            unknown_cost += 1
        else:
            costs[source] += amount
    return {
        "attempts": len(attempts),
        **{f"known_{key}": count for key, count in tokens.items()},
        "tokens_complete": not (missing["prompt_tokens"] or missing["completion_tokens"]),
        "missing_token_fields": missing,
        "billed_usd_known": format(costs["reported"], "f"),
        "estimated_usd_known": format(costs["estimated"], "f"),
        "known_usd": format(sum(costs.values()), "f"),
        "cost_complete": unknown_cost == 0,
        "unknown_cost_attempts": unknown_cost,
    }


def summarize_usage(attempts, prices):
    """Учитываем все вызовы, даже повторные и отменённые, в том числе без usage."""
    attempts = list(attempts)
    per_provider = defaultdict(list)
    for attempt in attempts:
        per_provider[attempt["provider"]].append(attempt)
    return {
        **_totals(attempts, prices),
        "per_provider": {name: _totals(rows, prices) for name, rows in per_provider.items()},
    }
