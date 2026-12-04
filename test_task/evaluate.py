"""Проверка CSV и оценка прогнозов по зафиксированному разбиению."""

import argparse
from collections import Counter
import csv
from hashlib import sha256
import json
from pathlib import Path
import sys


COLUMNS = ("id", "intent_id", "decision")
INTENTS = tuple(map(str, range(16)))
DECISIONS = ("self", "clarify", "handoff")
SPLITS = {"open": "Открытая часть", "control": "Контрольная часть"}
CONTROL_MACRO_F1 = 0.80
CONTROL_DECISION_ACCURACY = 0.90
ROOT = Path(__file__).resolve().parent


class InvalidInput(ValueError):
    pass


def load_csv(path, columns, domains=None, expected_ids=None):
    domains = domains or {}
    rows = {}
    issues = []
    with path.open(encoding="utf-8", newline="") as source:
        reader = csv.reader(source, strict=True)
        try:
            header = next(reader, None)
            if header != list(columns):
                raise InvalidInput(f"{path.name}: заголовок должен быть {','.join(columns)}")
            for row in reader:
                position = f"строка {reader.line_num}"
                if len(row) != len(columns):
                    issues.append(f"{position}: ожидалось полей {len(columns)}, получено {len(row)}")
                    continue
                record_id = row[0]
                if record_id.strip():
                    position += f" ({record_id})"
                    if record_id in rows:
                        issues.append(f"{position}: повтор ID")
                    rows[record_id] = tuple(row[1:])
                for field, value in zip(columns, row):
                    if not value.strip():
                        issues.append(f"{position}: пустое поле {field}")
                    elif field in domains and value not in domains[field]:
                        issues.append(f"{position}: недопустимое значение {field}={value!r}")
        except csv.Error as error:
            raise InvalidInput(f"{path.name}: строка {reader.line_num}, ошибка CSV: {error}") from error

    if expected_ids is not None:
        missing = expected_ids - rows.keys()
        extra = rows.keys() - expected_ids
        if missing:
            issues.append(f"Пропущенные ID: {', '.join(sorted(missing))}")
        if extra:
            issues.append(f"Лишние ID: {', '.join(sorted(extra))}")
    if issues:
        raise InvalidInput(f"{path.name}\n" + "\n".join(issues))
    return rows


def load_labels(path, expected_ids):
    domains = {"intent_id": INTENTS, "decision": DECISIONS}
    return load_csv(path, COLUMNS, domains, expected_ids)


def load_reference(root, reference_dir, message_ids):
    manifest = load_csv(
        root / "evaluation_split.csv", ("id", "split"), {"split": SPLITS}, message_ids
    )
    reference = {}
    for split in SPLITS:
        ids = {record_id for record_id, (part,) in manifest.items() if part == split}
        if not ids:
            raise InvalidInput(f"evaluation_split.csv: пустая часть {split}")
        folder = root if split == "open" else reference_dir
        reference[split] = load_labels(folder / f"{split}_labels.csv", ids)
    return reference


def show_support(reference):
    print("| Метка | Открытая часть | Контроль |")
    print("|---|---:|---:|")
    for column, labels in enumerate((INTENTS, DECISIONS)):
        counts = [Counter(row[column] for row in ref.values()) for ref in reference.values()]
        for label in labels:
            print(f"| {label} | {counts[0][label]} | {counts[1][label]} |")
    print(f"| Всего ID | {len(reference['open'])} | {len(reference['control'])} |")


def reference_version(reference):
    data = json.dumps(reference, sort_keys=True, ensure_ascii=False, separators=(",", ":"))
    return sha256(data.encode("utf-8")).hexdigest()


def show_scores(title, reference, predictions, *, control=False, show_errors=True):
    pairs = [(reference[record_id], predictions[record_id]) for record_id in sorted(reference)]
    expected = Counter(gold[0] for gold, _ in pairs)
    predicted = Counter(guess[0] for _, guess in pairs)
    matched = Counter(gold[0] for gold, guess in pairs if gold[0] == guess[0])
    f1 = {
        label: 2 * matched[label] / (expected[label] + predicted[label])
        if expected[label] + predicted[label] else 0.0
        for label in INTENTS
    }
    correct = sum(gold[1] == guess[1] for gold, guess in pairs)
    macro_f1 = sum(f1.values()) / len(INTENTS)
    accuracy = correct / len(pairs)
    print(f"## {title}\n")
    print(f"- ID: {len(pairs)}")
    print(f"- Macro-F1: {macro_f1:.6f}")
    print(f"- Точность decision: {accuracy:.6f} ({correct}/{len(pairs)})")
    if control:
        passed = macro_f1 >= CONTROL_MACRO_F1 and accuracy >= CONTROL_DECISION_ACCURACY
        status = "выполнены" if passed else "не выполнены"
        print(f"- Пороги macro-F1 ≥ {CONTROL_MACRO_F1:.2f} и decision ≥ {CONTROL_DECISION_ACCURACY:.2f}: {status}")
    print()
    print("| intent_id | Поддержка | F1 |")
    print("|---|---:|---:|")
    for label in INTENTS:
        print(f"| {label} | {expected[label]} | {f1[label]:.6f} |")

    decision_pairs = Counter((gold[1], guess[1]) for gold, guess in pairs)
    print("\n| Эталон / прогноз | self | clarify | handoff |")
    print("|---|---:|---:|---:|")
    for label in DECISIONS:
        cells = " | ".join(str(decision_pairs[label, guess]) for guess in DECISIONS)
        print(f"| {label} | {cells} |")

    errors = [record_id for record_id in sorted(reference) if reference[record_id] != predictions[record_id]]
    print(f"\nОшибочных ID: {len(errors)}")
    unsafe = [record_id for record_id in errors
              if reference[record_id][1] == "handoff" and predictions[record_id][1] == "self"]
    print(f"\nОжидался handoff, получен self: {len(unsafe)}")
    if unsafe and show_errors:
        print(f"\nID: {', '.join(unsafe)}")
    if errors and show_errors:
        print("\n| ID | Эталон intent_id | Прогноз intent_id | Эталон decision | Прогноз decision |")
        print("|---|---:|---:|---|---|")
        for record_id in errors:
            gold_intent, gold_decision = reference[record_id]
            guess_intent, guess_decision = predictions[record_id]
            print(f"| {record_id} | {gold_intent} | {guess_intent} | {gold_decision} | {guess_decision} |")
    print()


def main(argv=None):
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument("predictions", nargs="?", type=Path, help="CSV прогноза на все ID")
    mode = parser.add_mutually_exclusive_group()
    mode.add_argument("--audit", action="store_true", help="проверить эталон и вывести поддержку")
    mode.add_argument("--validate", action="store_true", help="проверить CSV прогноза без эталона")
    parser.add_argument("--data-dir", type=Path, default=ROOT, help="каталог с исходными CSV")
    parser.add_argument("--reference-dir", type=Path, help="каталог с контрольными метками")
    args = parser.parse_args(argv)
    if args.audit == (args.predictions is not None):
        parser.error("укажите путь к прогнозу или используйте --audit")

    try:
        messages = load_csv(args.data_dir / "messages.csv", ("id", "text"))
        if not messages:
            raise InvalidInput("messages.csv: нет исходных сообщений")
        if args.validate:
            load_labels(args.predictions, messages.keys())
            print(f"Структура прогноза корректна. Уникальных ID: {len(messages)}")
            return 0

        reference_dir = args.reference_dir or args.data_dir / "check_reference"
        reference = load_reference(args.data_dir, reference_dir, messages.keys())
        if args.audit:
            print(f"Эталон и разбиение покрывают {len(messages)} уникальных ID.\n")
            print(f"SHA-256 версии эталона и разбиения: `{reference_version(reference)}`\n")
            show_support(reference)
            return 0

        predictions = load_labels(args.predictions, messages.keys())
        print("# Отчёт об оценке\n")
        print(f"Структура прогноза корректна. Уникальных ID: {len(predictions)}\n")
        print(f"SHA-256 версии эталона и разбиения: `{reference_version(reference)}`\n")
        for split, title in SPLITS.items():
            show_scores(title, reference[split], predictions, control=split == "control")
        all_labels = {**reference["open"], **reference["control"]}
        show_scores(f"Сводка по всем ID ({len(all_labels)})", all_labels, predictions, show_errors=False)
    except (InvalidInput, OSError, UnicodeError) as error:
        print(error, file=sys.stderr)
        return 2
    return 0


if __name__ == "__main__":
    sys.exit(main())
