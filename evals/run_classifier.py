"""Разметить сообщения через классификатор чата и сверить контрольные метки."""

import argparse
import asyncio
import os
from pathlib import Path
import sys

import httpx
from dotenv import load_dotenv

from jev import classify

from .evaluate import COLUMNS, ROOT, load_labels, load_manifest, load_messages, score_split, write_records


async def predict(messages):
    slots = asyncio.Semaphore(3)
    base_url = os.getenv("JEV_BASE_URL", "").rstrip("/")
    api_key = os.getenv("JEV_API_KEY", "")
    model = os.getenv("JEV_MODEL", "jev-latest")
    if not base_url or not model:
        raise ValueError("Укажите JEV_BASE_URL и JEV_MODEL в team-kit/.env")

    async def predict_one(record_id, text):
        async with slots:
            for attempt in range(3):
                try:
                    route = await classify(base_url, api_key, model, text, [])
                    return record_id, (str(route["intent_id"]), route["decision"])
                except httpx.HTTPStatusError as error:
                    status = error.response.status_code
                    reason = f"HTTP {status}"
                    retryable = status == 429 or status >= 500
                except (httpx.TransportError, TimeoutError) as error:
                    reason = type(error).__name__
                    retryable = True
                except (ValueError, KeyError, TypeError, IndexError, httpx.InvalidURL):
                    reason = "неверная конфигурация или некорректный ответ модели"
                    retryable = False
                if not retryable or attempt == 2:
                    raise RuntimeError(f"{record_id}: {reason}") from None
                await asyncio.sleep(2 ** attempt)

    async with asyncio.TaskGroup() as tasks:
        predictions = [tasks.create_task(predict_one(record_id, text)) for record_id, (text,) in messages.items()]
    return dict(task.result() for task in predictions)


def report(reference, predictions):
    scores = score_split(reference, predictions)
    exact = scores.total - len(scores.errors)
    intents = scores.total - sum(expected[0] != actual[0] for expected, actual in scores.errors.values())
    for label, count in (("Обе метки", exact), ("intent_id", intents), ("decision", scores.correct_decisions)):
        print(f"{label:<12} {count}/{scores.total} ({count / scores.total:.2%})")
    if scores.errors:
        print("\nID     Эталон             Прогноз")
        for record_id, (expected, actual) in scores.errors.items():
            print(f"{record_id:<6} {','.join(expected):<18} {','.join(actual)}")


def main(argv=None):
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument("output", type=Path, help="новый CSV с прогнозами")
    parser.add_argument("--control-only", action="store_true", help="разметить только контрольные сообщения")
    args = parser.parse_args(argv)
    if args.output.exists() or not args.output.parent.is_dir():
        parser.error("укажите новый CSV в существующем каталоге")

    load_dotenv(ROOT.parent / "team-kit" / ".env")
    try:
        messages = load_messages(ROOT)
        manifest = load_manifest(ROOT, messages.keys())
        control_ids = {record_id for record_id, (split,) in manifest.items() if split == "control"}
        if not control_ids:
            raise ValueError("Нет контрольных сообщений")
        reference = load_labels(ROOT / "check_reference" / "control_labels.csv", control_ids)
        if args.control_only:
            messages = {record_id: row for record_id, row in messages.items() if record_id in control_ids}
        print(f"Размечаю {len(messages)} сообщений. Сверка по {len(reference)} контрольным ID.", flush=True)
        predictions = asyncio.run(predict(messages))
        write_records(args.output, COLUMNS, predictions)
    except ExceptionGroup as error:
        print(f"Прогон остановлен. {error.exceptions[0]}", file=sys.stderr)
        return 1
    except (OSError, ValueError) as error:
        print(str(error), file=sys.stderr)
        return 1

    print(f"Прогноз сохранён в {args.output}\n")
    report(reference, predictions)
    return 0


if __name__ == "__main__":
    raise SystemExit(main())
