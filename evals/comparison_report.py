"""Оценка слепых прогнозов и отчёт о работе классификатора."""

from collections import Counter, defaultdict
from math import ceil, isfinite
from statistics import median

from .comparison_usage import summarize_usage


VARIANTS = {"deepseek": "DeepSeek", "jev_gpt": "Jev + GPT"}
ROUTE_FIELDS = ("topic", "intent_id", "decision")
ACT = "dialogue_act"


def _variant_metrics(rows, reference, prices):
    correct = Counter()
    successful = contextual = correct_route = correct_all = 0
    attempts = []
    elapsed = []
    for row in rows:
        expected = reference[row["id"]]
        prediction = row["prediction"] or {}
        successful += bool(prediction)
        matches = {field: prediction.get(field) == expected[field] for field in ROUTE_FIELDS}
        correct_route += all(matches.values())
        if ACT in expected:
            contextual += 1
            matches[ACT] = prediction.get(ACT) == expected[ACT]
        correct_all += all(matches.values())
        correct.update(matches)
        duration = row["elapsed_ms"]
        if not isfinite(duration) or duration < 0:
            raise ValueError(f"{row['id']}: некорректная длительность")
        elapsed.append(duration)
        attempts.extend(row["attempts"])

    elapsed.sort()
    return {
        "total": len(rows), "successful": successful, "contextual": contextual,
        "correct_fields": {key: correct[key] for key in (*ROUTE_FIELDS, ACT)},
        "correct_route": correct_route, "correct_all": correct_all,
        "latency_ms": {"p50": median(elapsed), "p95": elapsed[ceil(len(elapsed) * 0.95) - 1], "max": elapsed[-1]},
        "usage": summarize_usage(attempts, prices),
    }


def summarize(rows, reference, prices):
    """Сверить результаты по ID и повтору. Каждая попытка классификации входит в знаменатель."""
    by_variant = defaultdict(dict)
    for row in rows:
        variant, case_id = row["variant"], row["id"]
        if variant not in VARIANTS or case_id not in reference:
            raise ValueError(f"Неизвестный вариант или ID: {variant}/{case_id}")
        key = (case_id, row["repeat"])
        if key in by_variant[variant]:
            raise ValueError(f"Повтор результата для {variant}/{case_id}/{row['repeat']}")
        by_variant[variant][key] = row
    if not by_variant:
        raise ValueError("Нет результатов для сравнения")
    keys = next(iter(by_variant.values())).keys()
    if any(part.keys() != keys for part in by_variant.values()):
        raise ValueError("Наборы ID и повторов различаются между вариантами")

    variants = {name: _variant_metrics(by_variant[name].values(), reference, prices)
                for name in VARIANTS if name in by_variant}
    differences = []
    for case_id, repeat in sorted(keys):
        label = reference[case_id]
        expected = {field: label[field] for field in (*ROUTE_FIELDS, ACT) if field in label}
        actual = {name: by_variant[name][case_id, repeat]["prediction"] for name in variants}
        if any(route is None or any(route.get(key) != value for key, value in expected.items())
               for route in actual.values()):
            differences.append({"id": case_id, "repeat": repeat, "group": label["group"],
                                "expected": expected, "actual": actual})
    return {"variants": variants, "differences": differences}


def _ratio(count, total):
    return f"{count}/{total} ({count / total:.1%})" if total else "—"


def _labels(route):
    if route is None:
        return "нет результата"
    return " / ".join(str(route[field]) for field in (*ROUTE_FIELDS, ACT) if field in route)


def _usage_row(name, usage):
    calls = usage["attempts"]
    def tokens(field):
        missing = usage["missing_token_fields"][field]
        if calls and missing == calls:
            return "неизвестно"
        count = usage[f"known_{field}"]
        return f"≥ {count}" if missing else str(count)

    if calls and usage["unknown_cost_attempts"] == calls:
        cost = "неизвестно"
    else:
        prefix = "" if usage["cost_complete"] else "≥ "
        cost = f"{prefix}{usage['known_usd']}"
    return (f"| {name} | {calls} | {tokens('prompt_tokens')} | {tokens('cached_tokens')} | "
            f"{tokens('completion_tokens')} | {cost} | {usage['unknown_cost_attempts']} |")


def render(summary):
    variants = summary["variants"]
    lines = ["# Сравнение классификаторов", "", "## Точность", "",
             "| Вариант | Получен прогноз | Тема | Класс | Решение | Связь с историей | Тема, класс и решение | Все поля |",
             "|---|---:|---:|---:|---:|---:|---:|---:|"]
    for name, result in variants.items():
        total, fields = result["total"], result["correct_fields"]
        cells = [_ratio(result["successful"], total), *(_ratio(fields[k], total) for k in ROUTE_FIELDS),
                 _ratio(fields[ACT], result["contextual"]), _ratio(result["correct_route"], total),
                 _ratio(result["correct_all"], total)]
        lines.append(f"| {VARIANTS[name]} | " + " | ".join(cells) + " |")
    lines.extend(["", "Таймауты и ошибки входят в число проверок. Связь с историей оценивается на репликах с активной темой.",
                  "", "## Время классификации", "",
                  "| Вариант | Медиана, мс | p95, мс | Максимум, мс |", "|---|---:|---:|---:|"])
    for name, result in variants.items():
        times = result["latency_ms"]
        lines.append(f"| {VARIANTS[name]} | {times['p50']:.1f} | {times['p95']:.1f} | {times['max']:.1f} |")
    lines.extend(["", "Замер охватывает все вызовы моделей до результата или ошибки по реплике, включая повторы и ожидание резерва. "
                  "Чтение профиля, поиск статей и доставка ответа в чат измеряются отдельно.",
                  "", "## Расход за прогон", "",
                  "| Вариант или провайдер | Вызовы | Входные токены | Из них из кэша | Выходные токены | Сумма, USD | Вызовы без цены |",
                  "|---|---:|---:|---:|---:|---:|---:|"])
    for name, result in variants.items():
        usage = result["usage"]
        lines.append(_usage_row(VARIANTS[name], usage))
        if name == "jev_gpt":
            for provider, breakdown in usage["per_provider"].items():
                lines.append(_usage_row(f"↳ {provider}", breakdown))
    lines.extend(["", "Сумма включает стоимость, возвращённую API, и оценку по тарифам. "
                  "Знак ≥ обозначает известную часть расхода. Неизвестные списания возможны в том числе по отменённым вызовам.",
                  "", "## Расхождения с эталоном", ""])
    if not summary["differences"]:
        lines.append("Все проверенные поля совпали с эталоном.")
    else:
        lines.extend(["Порядок полей в прогнозе — тема, класс, решение и связь с историей, когда она задана.", "",
                      "| ID | Повтор | Группа | Эталон | " + " | ".join(VARIANTS[name] for name in variants) + " |",
                      "|---|---:|---|---|" + "---|" * len(variants)])
        for row in summary["differences"]:
            cells = [row["id"], str(row["repeat"]), row["group"], _labels(row["expected"]),
                     *(_labels(row["actual"][name]) for name in variants)]
            lines.append("| " + " | ".join(cells) + " |")
    return "\n".join(lines) + "\n"
