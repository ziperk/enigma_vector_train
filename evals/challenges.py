"""Пакетная проверка новых регрессионных реплик."""

import argparse
from collections import Counter
from pathlib import Path
import sys

from .evaluate import (
    DECISIONS,
    INTENTS,
    MESSAGE_COLUMNS,
    InvalidInput,
    load_csv,
    load_labels,
    reference_version,
    score_split,
)


REFERENCE_COLUMNS = ("id", "scenario", "intent_id", "decision", "reason")


def evaluate_challenges(messages_path, reference_path, predictions_path):
    """Сверить прогнозы по ID и вернуть метрики и результаты по группам сценариев."""
    messages = load_csv(Path(messages_path), MESSAGE_COLUMNS)
    if not messages:
        raise InvalidInput("Нет реплик для регрессионного прогона")
    domains = {"intent_id": INTENTS, "decision": DECISIONS}
    reference = load_csv(Path(reference_path), REFERENCE_COLUMNS, domains, messages.keys())
    predictions = load_labels(Path(predictions_path), messages.keys())
    labels = {record_id: (intent, decision) for record_id, (_, intent, decision, _) in reference.items()}
    scores = score_split(labels, predictions)
    totals = Counter(scenario for scenario, *_ in reference.values())
    failures = Counter(reference[record_id][0] for record_id in scores.errors)
    return reference, scores, totals, failures


def main(argv=None):
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument("--messages", required=True, type=Path, help="CSV с id,text")
    parser.add_argument("--reference", required=True, type=Path, help="закрытый CSV с ожидаемыми метками")
    parser.add_argument("predictions", type=Path, help="CSV с id,intent_id,decision")
    args = parser.parse_args(argv)
    try:
        reference, scores, totals, failures = evaluate_challenges(args.messages, args.reference, args.predictions)
    except (InvalidInput, OSError, UnicodeError) as error:
        print(error, file=sys.stderr)
        return 2

    print("# Регрессионная проверка классификации\n")
    print(f"Версия эталона: `{reference_version(reference)}`\n")
    print(f"- Совпали обе метки: {scores.total - len(scores.errors)}/{scores.total}")
    print(f"- Macro-F1: {scores.macro_f1:.6f}")
    print(f"- Точность decision: {scores.decision_accuracy:.6f} ({scores.correct_decisions}/{scores.total})")
    print(f"- Ожидался handoff, получен self: {len(scores.handoff_to_self_ids)}")
    print("\n| Группа | Совпадения | Всего |")
    print("|---|---:|---:|")
    for scenario, total in sorted(totals.items()):
        print(f"| {scenario} | {total - failures[scenario]} | {total} |")

    if scores.errors:
        print("\n| ID | Группа | Эталон | Прогноз |")
        print("|---|---|---|---|")
        for record_id, (expected, predicted) in scores.errors.items():
            print(f"| {record_id} | {reference[record_id][0]} | {','.join(expected)} | {','.join(predicted)} |")
    return 0


if __name__ == "__main__":
    sys.exit(main())
