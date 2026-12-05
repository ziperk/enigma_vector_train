"""Парное сравнение классификаторов на отдельных диалогах."""

import argparse
import asyncio
import hashlib
import json
import math
import os
import random
import sys
from datetime import datetime, timezone
from pathlib import Path
from time import monotonic

from .comparison_report import VARIANTS, render, summarize
from .comparison_usage import load_prices, official_prices

ROOT = Path(__file__).resolve().parents[1]
DATA = ROOT / "evals/data/classifier_comparison"


def read_records(path):
    records = {}
    with path.open(encoding="utf-8") as file:
        for line_number, line in enumerate(file, 1):
            row = json.loads(line)
            if not isinstance(row, dict) or not isinstance(row.get("id"), str) or not row["id"]:
                raise ValueError(f"{path.name}, строка {line_number}: нужен непустой id")
            if row["id"] in records:
                raise ValueError(f"{path.name}, строка {line_number}: повтор id")
            records[row["id"]] = row
    if not records:
        raise ValueError(f"{path.name}: нет записей")
    return records


def routes_for(variants):
    from support_agent.classification.providers import ModelProvider, fallback_provider, primary_provider

    routes = {}
    if "deepseek" in variants:
        key = os.getenv("DEEPSEEK_API_KEY", "").strip()
        if not key:
            raise ValueError("Добавьте DEEPSEEK_API_KEY в team-kit/.env")
        model = os.getenv("DEEPSEEK_MODEL") or "deepseek-flash"
        url = os.getenv("DEEPSEEK_BASE_URL") or "https://api.deepseek.com"
        effort = os.getenv("DEEPSEEK_REASONING_EFFORT") or None
        routes["deepseek"] = (ModelProvider("deepseek", url.rstrip("/"), model, key, effort), None)
    if "jev_gpt" in variants:
        primary = primary_provider()
        backup = fallback_provider(primary)
        if primary.source != "jev" or not primary.base_url or backup is None or backup.source == "deepseek":
            raise ValueError("Для jev_gpt настройте Jev и FALLBACK_LLM в team-kit/.env")
        routes["jev_gpt"] = (primary, backup)
    return routes


async def measure(context, providers, budget=None):
    import httpx
    from support_agent.classification import classifier

    primary, fallback = providers
    attempts = []
    started = monotonic()
    budget_exceeded = False
    async with httpx.AsyncClient(timeout=classifier.MODEL_REQUEST_TIMEOUT) as client:
        try:
            async with asyncio.timeout(budget):
                route = await classifier.classify_with_providers(client, context, primary, fallback, attempts=attempts)
        except TimeoutError:
            budget_exceeded = True
            prediction = None
        except classifier.ClassificationUnavailable:
            prediction = None
        else:
            prediction = route.model_dump()
            if hasattr(route, "dialogue_act"):
                prediction["dialogue_act"] = route.dialogue_act
    return {"elapsed_ms": (monotonic() - started) * 1000, "prediction": prediction, "attempts": attempts,
            "budget_exceeded": budget_exceeded}


async def collect(contexts, routes, repeats, seed, output, budget=None):
    rng = random.Random(seed)
    rows = []
    with output.open("x", encoding="utf-8") as file:
        for repeat in range(1, repeats + 1):
            ids = list(contexts)
            rng.shuffle(ids)
            for position, case_id in enumerate(ids):
                variants = list(routes)
                if (position + repeat) % 2:
                    variants.reverse()
                for variant in variants:
                    result = await measure(contexts[case_id], routes[variant], budget)
                    row = {"id": case_id, "variant": variant, "repeat": repeat, **result}
                    rows.append(row)
                    file.write(json.dumps(row, ensure_ascii=False) + "\n")
                    file.flush()
                    # Ошибки авторизации, оплаты или модели требуют изменения настроек.
                    if result["prediction"] is None and result["attempts"] and all(
                        a["http_status"] in (401, 402, 403, 404) for a in result["attempts"]
                    ):
                        code = result["attempts"][-1]["http_status"]
                        raise ValueError(f"{variant}: API вернул HTTP {code}. Проверьте ключ, баланс и имя модели. "
                                         f"Частичные результаты сохранены в {output}.")
                print(f"Прогон {repeat}/{repeats}: {position + 1}/{len(ids)}", flush=True)
    return rows


def run(args):
    from dotenv import load_dotenv

    from support_agent.api.schemas import ChatIn
    from support_agent.classification.classifier import FALLBACK_DELAY, MODEL_REQUEST_TIMEOUT, _min_confidence
    from support_agent.classification.prompts import history_user_limit, model_context

    load_dotenv(ROOT / "team-kit/.env")
    variants = VARIANTS if args.variant == "both" else (args.variant,)
    routes = routes_for(variants)
    prices = official_prices(p for route in routes.values() for p in route if p is not None)
    for provider, models in load_prices(args.prices).items():
        prices.setdefault(provider, {}).update(models)

    cases_path, reference_path = DATA / "cases.jsonl", DATA / "reference.jsonl"
    cases = read_records(cases_path)
    contexts = {}
    for case_id, row in list(cases.items())[:args.limit]:
        request = ChatIn.model_validate({k: v for k, v in row.items() if k != "id"})
        history = [t.model_dump() for t in request.history]
        contexts[case_id] = model_context(request.message, history)
    args.output.mkdir(parents=True, exist_ok=False)
    metadata = {
        "started_utc": datetime.now(timezone.utc).isoformat(), "seed": args.seed, "repeats": args.repeats,
        "cases_sha256": hashlib.sha256(cases_path.read_bytes()).hexdigest(),
        "models": {v: {p.source: p.model for p in chain if p is not None} for v, chain in routes.items()},
        "model_request_timeout_s": MODEL_REQUEST_TIMEOUT, "classification_budget_s": args.classification_budget,
        "fallback_delay_s": FALLBACK_DELAY, "jev_min_confidence": _min_confidence(),
        "history_max_users": history_user_limit(), "prices": prices,
    }
    rows = asyncio.run(collect(contexts, routes, args.repeats, args.seed, args.output / "predictions.jsonl",
                               args.classification_budget))
    # Эталон открывается после сохранения прогнозов всех выбранных вариантов.
    reference = read_records(reference_path)
    if cases.keys() != reference.keys():
        raise ValueError("Состав ID в корпусе и эталоне различается")
    metadata["reference_sha256"] = hashlib.sha256(reference_path.read_bytes()).hexdigest()
    summary = summarize(rows, {i: reference[i] for i in contexts}, prices)
    report = render(summary)
    (args.output / "summary.json").write_text(json.dumps({"run": metadata, **summary}, ensure_ascii=False,
                                                         indent=2) + "\n", encoding="utf-8")
    (args.output / "report.md").write_text(report.rstrip() + "\n", encoding="utf-8")
    print(report)


def main(argv=None):
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument("--output", required=True, type=Path, help="новый каталог для прогнозов и отчёта")
    parser.add_argument("--variant", choices=("both", *VARIANTS), default="both")
    parser.add_argument("--repeats", type=int, default=1, help="сколько раз проверить каждый вариант на каждой реплике")
    parser.add_argument("--limit", type=int, help="первые N примеров для короткой проверки")
    parser.add_argument("--seed", type=int, default=15, help="порядок предъявления примеров")
    parser.add_argument("--classification-budget", type=float, metavar="SECONDS",
                        help="ограничить время классификации реплики только в этом эксперименте")
    parser.add_argument("--prices", type=Path, help="JSON с пользовательскими ставками USD за миллион токенов")
    args = parser.parse_args(argv)
    if args.repeats < 1 or (args.limit is not None and args.limit < 1):
        parser.error("--limit и --repeats должны быть положительными")
    if args.classification_budget is not None and (not math.isfinite(args.classification_budget) or args.classification_budget <= 0):
        parser.error("--classification-budget должен быть положительным конечным числом")
    agent_path = str(ROOT / "team-kit/agent-example")
    if agent_path not in sys.path:
        sys.path.insert(0, agent_path)
    try:
        run(args)
    except (OSError, ValueError, ImportError) as error:
        print(error, file=sys.stderr)
        return 1
    return 0


if __name__ == "__main__":
    raise SystemExit(main())
