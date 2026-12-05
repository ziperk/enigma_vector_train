"""Разметить сообщения через классификатор чата и сверить контрольные метки."""

import argparse
import asyncio
from pathlib import Path
import sys

from .evaluate import COLUMNS, ROOT, load_labels, load_manifest, load_messages, score_split, write_records


TEAM_KIT = ROOT.parent / "team-kit"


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

    # Импортируем агент из того же checkout, в котором запускаются evals.
    agent_path = str(TEAM_KIT / "agent-example")
    if sys.path[0] != agent_path:
        sys.path.insert(0, agent_path)
    from support_agent.classification.classifier import classify_messages
    from dotenv import load_dotenv

    load_dotenv(TEAM_KIT / ".env")
    try:
        messages = load_messages(ROOT)
        manifest = load_manifest(ROOT, messages.keys())
        control_ids = {record_id for record_id, (split,) in manifest.items() if split == "control"}
        if not control_ids:
            raise ValueError("Нет контрольных сообщений")
        if args.control_only:
            messages = {record_id: row for record_id, row in messages.items() if record_id in control_ids}
        print(f"Размечаю {len(messages)} сообщений. Сверка по {len(control_ids)} контрольным ID.", flush=True)
        predictions = asyncio.run(classify_messages(
            {record_id: text for record_id, (text,) in messages.items()},
        ))
        write_records(args.output, COLUMNS, predictions)
        print(f"Прогноз сохранён в {args.output}\n")
        reference = load_labels(ROOT / "check_reference" / "control_labels.csv", control_ids)
    except ExceptionGroup as error:
        print(f"Прогон остановлен. {error.exceptions[0]}", file=sys.stderr)
        return 1
    except (OSError, ValueError) as error:
        print(str(error), file=sys.stderr)
        return 1

    report(reference, predictions)
    return 0


if __name__ == "__main__":
    raise SystemExit(main())
