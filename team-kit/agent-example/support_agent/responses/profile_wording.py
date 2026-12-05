"""Подстановка авторизованных значений в сформулированную моделью реплику о профиле."""

import re


# У каждого поля свой маркер и лексика: дату списания нельзя представить как цену.
FIELDS = {
    "Баланс": ("{баланс}", ("баланс", "счёт", "счет", "средств", "денег")),
    "Тариф": ("{тариф}", ("тариф", "назван", "называ", "имену")),
    "Абонплата": ("{абонплата}", ("абонплат", "абонентск", "плат", "тариф", "стоимост")),
    "Следующее списание": ("{дата}", ("дат", "следующ", "ближайш", "списан", "абонплат", "тариф", "запланир")),
    "Последнее списание": ("{прошлая_дата}", ("дат", "последн", "предыдущ", "прошл", "списан", "абонплат", "тариф")),
    "Звонки": ("{звонки}", ("минут", "звонк", "звонок", "разговор", "остал", "оста", "тариф", "пакет")),
    "Сообщения": ("{сообщения}", ("сообщен", "смс", "sms", "остал", "оста", "тариф", "пакет")),
    "Интернет": ("{интернет}", ("интернет", "трафик", "гигабайт", "остал", "оста", "тариф", "пакет")),
}
COMMON_WORDS = set("а в во на для по у из и это он она сейчас ваш ваша ваше ваши вашем вашей "
                   "вашего вас вы всего составляет составляют текущий текущая текущее текущие "
                   "доступно доступен доступна доступны вот ещё еще осталось указан указана "
                   "указано указаны профиле профилю данным счёте счете счёту счету".split())


def profile_markers(rows: list[dict], intent: int) -> dict[str, str]:
    if intent not in (2, 13) or len(rows) < 2:
        return {}
    labels = [row["label"] for row in rows]
    if len(set(labels)) != len(rows) or any(label not in FIELDS for label in labels):
        return {}
    return {label: FIELDS[label][0] for label in labels}


def fill_profile_marker(text: str, rows: list[dict], markers: dict[str, str]) -> str | None:
    """Модель выбирает главное поле по диалогу, остальные видны в карточке."""
    used = [label for label, marker in markers.items() if marker in text]
    if len(used) != 1:
        return None
    label = used[0]
    marker = markers[label]
    wording = text.replace(marker, " ")
    if text.count(marker) != 1 or len(wording) > 160 or not re.fullmatch(r"[а-яёa-z\s.,:—–]+", wording, re.I):
        return None
    # Тире между словами допустимо, знак перед значением не может менять смысл показателя.
    if re.search(r"[—–]" + re.escape(marker), text):
        return None
    words = re.findall(r"[а-яёa-z]+", wording.casefold())
    if not words or any(word not in COMMON_WORDS and not word.startswith(FIELDS[label][1]) for word in words):
        return None
    value = next(row["value"] for row in rows if row["label"] == label)
    return text.replace(marker, value)
