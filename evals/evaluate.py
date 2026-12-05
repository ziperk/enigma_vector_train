"""Проверка CSV и оценка прогнозов по зафиксированному разбиению."""

import argparse
from collections import Counter
import csv
from dataclasses import dataclass
from hashlib import sha256
import json
from pathlib import Path
import sys
from tempfile import TemporaryDirectory


COLUMNS = ("id", "intent_id", "decision")
MESSAGE_COLUMNS = ("id", "text")
SPLIT_COLUMNS = ("id", "split")
INTENTS = tuple(map(str, range(16)))
DECISIONS = ("self", "clarify", "handoff")
LABEL_DOMAINS = {"intent_id": INTENTS, "decision": DECISIONS}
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
    return load_csv(path, COLUMNS, LABEL_DOMAINS, expected_ids)


def load_messages(data_dir):
    path = Path(data_dir) / "messages.csv"
    if path.parent.resolve() == ROOT:
        path = ROOT.parent / "test_task" / "messages.csv"
    messages = load_csv(path, MESSAGE_COLUMNS)
    if not messages:
        raise InvalidInput("messages.csv: нет исходных сообщений")
    return messages


def load_manifest(data_dir, message_ids):
    return load_csv(Path(data_dir) / "evaluation_split.csv", SPLIT_COLUMNS, {"split": SPLITS}, message_ids)


def load_reference(root, reference_dir, message_ids):
    manifest = load_manifest(root, message_ids)
    reference = {}
    for split in SPLITS:
        ids = {record_id for record_id, (part,) in manifest.items() if part == split}
        if not ids:
            raise InvalidInput(f"evaluation_split.csv: пустая часть {split}")
        folder = root if split == "open" else reference_dir
        reference[split] = load_labels(folder / f"{split}_labels.csv", ids)
    return reference


def write_csv(path, columns, rows):
    with path.open("x", encoding="utf-8", newline="") as output:
        writer = csv.writer(output, lineterminator="\n")
        writer.writerow(columns)
        writer.writerows(rows)


def write_records(path, columns, records):
    write_csv(path, columns, ((record_id, *values) for record_id, values in records.items()))


def write_blind_review(output_path, *, data_dir=ROOT):
    """Создать CSV контрольных текстов с пустыми полями для разметчика."""
    messages = load_messages(data_dir)
    manifest = load_manifest(data_dir, messages.keys())
    ids = [record_id for record_id, (part,) in manifest.items() if part == "control"]
    write_csv(
        Path(output_path),
        ("id", "text", "intent_id", "decision", "reason"),
        ((record_id, *messages[record_id], "", "", "") for record_id in ids),
    )
    return len(ids)


def add_control_example(record_id, text, intent_id, decision, *, output_dir,
                        data_dir=ROOT, reference_dir=None):
    """Сохранить новую версию корпуса с одним дополнительным контрольным примером."""
    if not record_id or record_id != record_id.strip() or not text.strip():
        raise InvalidInput("Укажите непустой ID без пробелов по краям и текст сообщения")
    intent_id = str(intent_id)
    if intent_id not in INTENTS or decision not in DECISIONS:
        raise InvalidInput("intent_id должен быть от 0 до 15, decision — self, clarify или handoff")

    data_dir = Path(data_dir)
    output_dir = Path(output_dir)
    if output_dir.exists():
        raise FileExistsError(f"Каталог версии уже существует: {output_dir}")
    reference_dir = Path(reference_dir) if reference_dir is not None else data_dir / "check_reference"
    messages = load_messages(data_dir)
    if record_id in messages:
        raise InvalidInput(f"Повтор ID: {record_id}")
    manifest = load_manifest(data_dir, messages.keys())
    reference = load_reference(data_dir, reference_dir, messages.keys())
    messages[record_id] = (text,)
    manifest[record_id] = ("control",)
    reference["control"][record_id] = (intent_id, decision)

    with TemporaryDirectory(prefix=".evals-", dir=output_dir.parent) as workspace:
        stage = Path(workspace) / "dataset"
        private = stage / "check_reference"
        private.mkdir(mode=0o700, parents=True)
        stage.chmod(0o700)
        write_records(stage / "messages.csv", MESSAGE_COLUMNS, messages)
        write_records(stage / "evaluation_split.csv", SPLIT_COLUMNS, manifest)
        write_records(stage / "open_labels.csv", COLUMNS, reference["open"])
        write_records(private / "control_labels.csv", COLUMNS, reference["control"])
        stage.rename(output_dir)

    return output_dir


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


@dataclass(frozen=True)
class SplitScores:
    total: int
    macro_f1: float
    decision_accuracy: float
    correct_decisions: int
    intent_support: dict
    intent_f1: dict
    decision_counts: dict
    errors: dict

    @property
    def handoff_to_self_ids(self):
        return tuple(
            record_id for record_id, (gold, guess) in self.errors.items()
            if gold[1] == "handoff" and guess[1] == "self"
        )


@dataclass(frozen=True)
class EvaluationResult:
    reference_version: str
    splits: dict

    @property
    def passes_control(self):
        control = self.splits["control"]
        return (
            control.macro_f1 >= CONTROL_MACRO_F1
            and control.decision_accuracy >= CONTROL_DECISION_ACCURACY
        )


def score_split(reference, predictions):
    expected, predicted, matched = Counter(), Counter(), Counter()
    decision_counts = Counter()
    errors = {}
    for record_id, gold in sorted(reference.items()):
        guess = predictions[record_id]
        expected[gold[0]] += 1
        predicted[guess[0]] += 1
        if gold[0] == guess[0]:
            matched[gold[0]] += 1
        decision_counts[gold[1], guess[1]] += 1
        if gold != guess:
            errors[record_id] = (gold, guess)
    f1 = {
        label: 2 * matched[label] / (expected[label] + predicted[label])
        if expected[label] + predicted[label] else 0.0
        for label in INTENTS
    }
    correct = sum(count for (gold, guess), count in decision_counts.items() if gold == guess)
    return SplitScores(
        total=len(reference),
        macro_f1=sum(f1.values()) / len(INTENTS),
        decision_accuracy=correct / len(reference),
        correct_decisions=correct,
        intent_support={label: expected[label] for label in INTENTS},
        intent_f1=f1,
        decision_counts=decision_counts,
        errors=errors,
    )


def evaluate_predictions(predictions_path, *, data_dir=ROOT, reference_dir=None):
    """Проверить прогноз и вернуть метрики open, control и all без вывода в консоль."""
    data_dir = Path(data_dir)
    reference_dir = Path(reference_dir) if reference_dir is not None else data_dir / "check_reference"
    messages = load_messages(data_dir)
    predictions = load_labels(Path(predictions_path), messages.keys())
    reference = load_reference(data_dir, reference_dir, messages.keys())
    all_labels = {**reference["open"], **reference["control"]}
    splits = {part: score_split(labels, predictions) for part, labels in reference.items()}
    splits["all"] = score_split(all_labels, predictions)
    return EvaluationResult(reference_version(reference), splits)


def show_scores(title, scores, *, passed=None, show_errors=True):
    print(f"## {title}\n")
    print(f"- ID: {scores.total}")
    print(f"- Macro-F1: {scores.macro_f1:.6f}")
    print(f"- Точность decision: {scores.decision_accuracy:.6f} ({scores.correct_decisions}/{scores.total})")
    if passed is not None:
        status = "выполнены" if passed else "не выполнены"
        print(f"- Пороги macro-F1 ≥ {CONTROL_MACRO_F1:.2f} и decision ≥ {CONTROL_DECISION_ACCURACY:.2f}: {status}")
    print()
    print("| intent_id | Поддержка | F1 |")
    print("|---|---:|---:|")
    for label in INTENTS:
        print(f"| {label} | {scores.intent_support[label]} | {scores.intent_f1[label]:.6f} |")

    print("\n| Эталон / прогноз | self | clarify | handoff |")
    print("|---|---:|---:|---:|")
    for label in DECISIONS:
        cells = " | ".join(str(scores.decision_counts.get((label, guess), 0)) for guess in DECISIONS)
        print(f"| {label} | {cells} |")

    print(f"\nОшибочных ID: {len(scores.errors)}")
    unsafe = scores.handoff_to_self_ids
    print(f"\nОжидался handoff, получен self: {len(unsafe)}")
    if unsafe and show_errors:
        print(f"\nID: {', '.join(unsafe)}")
    if scores.errors and show_errors:
        print("\n| ID | Эталон intent_id | Прогноз intent_id | Эталон decision | Прогноз decision |")
        print("|---|---:|---:|---|---|")
        for record_id, (gold, guess) in scores.errors.items():
            gold_intent, gold_decision = gold
            guess_intent, guess_decision = guess
            print(f"| {record_id} | {gold_intent} | {guess_intent} | {gold_decision} | {guess_decision} |")
    print()


def show_report(result):
    total_scores = result.splits["all"]
    print("# Отчёт об оценке\n")
    print(f"Структура прогноза корректна. Уникальных ID: {total_scores.total}\n")
    print(f"SHA-256 версии эталона и разбиения: `{result.reference_version}`\n")
    show_scores(SPLITS["open"], result.splits["open"])
    show_scores(SPLITS["control"], result.splits["control"], passed=result.passes_control)
    show_scores(f"Сводка по всем ID ({total_scores.total})", total_scores, show_errors=False)


def main(argv=None):
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument("predictions", nargs="?", type=Path, help="CSV прогноза на все ID")
    mode = parser.add_mutually_exclusive_group()
    mode.add_argument("--audit", action="store_true", help="проверить эталон и вывести поддержку")
    mode.add_argument("--validate", action="store_true", help="проверить CSV прогноза без эталона")
    mode.add_argument("--review-csv", type=Path, help="экспортировать контрольные тексты для слепой разметки")
    parser.add_argument("--data-dir", type=Path, default=ROOT, help="каталог с исходными CSV")
    parser.add_argument("--reference-dir", type=Path, help="каталог с контрольными метками")
    args = parser.parse_args(argv)
    without_predictions = args.audit or args.review_csv is not None
    if without_predictions == (args.predictions is not None):
        parser.error("укажите путь к прогнозу либо используйте --audit или --review-csv")

    try:
        if args.review_csv is not None:
            count = write_blind_review(args.review_csv, data_dir=args.data_dir)
            print(f"Строк для независимой разметки: {count}")
        elif args.validate:
            messages = load_messages(args.data_dir)
            load_labels(args.predictions, messages.keys())
            print(f"Структура прогноза корректна. Уникальных ID: {len(messages)}")
        elif args.audit:
            messages = load_messages(args.data_dir)
            reference_dir = args.reference_dir or args.data_dir / "check_reference"
            reference = load_reference(args.data_dir, reference_dir, messages.keys())
            print(f"Эталон и разбиение покрывают {len(messages)} уникальных ID.\n")
            print(f"SHA-256 версии эталона и разбиения: `{reference_version(reference)}`\n")
            show_support(reference)
        else:
            show_report(evaluate_predictions(
                args.predictions, data_dir=args.data_dir, reference_dir=args.reference_dir,
            ))
    except (InvalidInput, OSError, UnicodeError) as error:
        print(error, file=sys.stderr)
        return 2
    return 0


if __name__ == "__main__":
    sys.exit(main())
