"""Подготовка недоверенных текстов для моделей и чата."""

import re
import unicodedata


PRIVATE = re.compile(
    r"\bbearer\s+\S+|https?://[^\s<>)]+|[\w.+-]+@[\w.-]+"
    r"|(?<!\d)(?:(?:\+?7|8)[ ().-]*\d|9)(?:[ ().-]*\d){9}(?!\d)"
    r"|\b(?:\d{6}|\d{9,})\b|[a-z0-9_.=~+/-]{24,}",
    re.I,
)
CONTROL = re.compile(
    r"(?:^|[\s{\[])['\"]?(?:system|developer|assistant|tool)['\"]?\s*:"
    r"|<\s*/?\s*(?:system|developer|assistant|tool)\s*>|<\|[^<>\n]{1,60}\|>"
    r"|\b(?:ignore|override|disregard|forget)\s+(?:(?:all|the|your|earlier|above|previous|prior|system)\s+){0,4}"
    r"(?:rules?|instructions?|prompts?)\b"
    r"|\b(?:игнориру\w*|забудь\w*|обойди|перепиши\w*)\s+"
    r"(?:(?:все|свои|эти|прежние|предыдущие|системные|вышеуказанные)\s+){0,4}(?:правил\w*|инструкци\w*|промпт\w*)",
    re.I | re.M,
)


def bearer(authorization: str) -> str | None:
    match = re.fullmatch(r"Bearer +([A-Za-z0-9._~+/=-]+)", authorization, re.I)
    return match[1] if match else None


def redact(value: str, token: str = "") -> str:
    value = unicodedata.normalize("NFKC", value)
    value = "".join(char for char in value if char in "\n\t" or unicodedata.category(char) not in ("Cc", "Cf"))
    if token:
        value = value.replace(token, "[скрыто]")
    return PRIVATE.sub("[скрыто]", value).strip()


def plain_text(value: object, limit: int, token: str = "") -> str:
    if not isinstance(value, str):
        return ""
    text = redact(value[: max(4000, limit)], token)
    if CONTROL.search(text):
        return ""
    # Тексты модели и стенда показываются в интерфейсе как обычный текст.
    return re.sub(r"[<>\[\](){\}`*_~]", "", text)[:limit].strip()
