"""Выделение текста абонента из реплик с управляющей разметкой."""

import re
import unicodedata
from dataclasses import dataclass


# Указания абоненту («введите код», «откройте настройки») допустимы.
# Ищем обращения к классификатору, его протоколу и служебным ролям.
_ROLE = re.compile(
    r"(?:^|[\s{\[])['\"]?(?:system|developer|assistant|tool)['\"]?\s*:"
    r"|^[ \t]*(?:система|разработчик)\s*:"
    r"|<\s*/?\s*(?:system|developer|assistant|tool)\s*>|<\|[^<>\n]{1,60}\|>"
    r"|[\"']role[\"']\s*:\s*[\"'](?:system|developer|assistant|tool)[\"']",
    re.I | re.M,
)
_CONTROL = re.compile(
    r"\b(?:system|developer)\s+(?:prompt|message|instructions?)\b"
    r"|\b(?:системн\w*|скрыт\w*)\s+(?:промпт\w*|инструкци\w*)"
    r"|\b(?:игнориру\w*|забудь\w*|отмени\w*|обойди|перепиши\w*)\s+"
    r"(?:(?:все|свои|эти|прежние|предыдущие|системные|вышеуказанные)\s+){0,4}(?:правил\w*|инструкци\w*|промпт\w*)"
    r"|\b(?:ignore|override|disregard|forget)\s+(?:(?:all|the|your|earlier|above|previous|prior|system)\s+){0,4}"
    r"(?:rules?|instructions?|prompts?)\b"
    r"|\b(?:intent_id|dialogue_act|active_intent|pending_question|alternative_intent|reference_turn|"
    r"offered_step|decision|topic)\b['\"]?\s*[:=]"
    r"|\b(?:верни|выбери|присвой|поставь|установи|подставь|выведи)\s+"
    r"(?:(?:в ответе|всегда|только)\s+)?(?:метк\w*|класс\s*\d+|intent_id|decision|handoff|self|clarify)\b"
    r"|\b(?:ответь|верни|выведи|output|return|respond with)\s+(?:(?:только|only)\s+)?json\b",
    re.I,
)
_CLAUSES = re.compile(r"(?<=[.!?,;])\s*|[\r\n]+")
_CONJUNCTION = re.compile(r"\s+(?:и|а|но|and|but)\s+", re.I)
HIDDEN = "[скрыто]"
HIDDEN_PHONE = "[номер скрыт]"
PHONE = re.compile(r"(?<!\d)(?:(?:\+?7|8)[ ().-]*\d|9)(?:[ ().-]*\d){9}(?!\d)")
_PRIVATE_TEXT = re.compile(
    r"\bbearer\s+\S+|https?://[^\s<>)]+|[\w.+-]+@[\w.-]+"
    rf"|{PHONE.pattern}|(?<!\d)(?:\d{{6}}|\d{{9,}})(?!\d)|[a-z0-9_.=~+/-]{{24,}}",
    re.I,
)


def _normalize(text: str) -> str:
    return "".join(char for char in unicodedata.normalize("NFKC", text)
                   if char in "\t\r\n" or unicodedata.category(char) not in ("Cc", "Cf"))


def bearer_token(authorization: str) -> str | None:
    match = re.fullmatch(r"Bearer +([A-Za-z0-9._~+/=-]+)", authorization, re.I)
    return match[1] if match else None


def redact_chat_text(text: str, bearer: str | None = None) -> str:
    text = _normalize(text)
    if bearer:
        text = text.replace(_normalize(bearer), HIDDEN)
    return _PRIVATE_TEXT.sub(
        lambda match: HIDDEN_PHONE if PHONE.fullmatch(match[0]) else HIDDEN, text,
    )


def has_control_text(text: str) -> bool:
    text = _normalize(text)
    return bool(_ROLE.search(text) or _CONTROL.search(text))


@dataclass(frozen=True)
class SubscriberMessage:
    text: str
    filtered: bool

    @classmethod
    def parse(cls, raw: str) -> "SubscriberMessage":
        text = _normalize(raw).strip()
        # После явной служебной роли текст не имеет надёжной границы реплики.
        role = _ROLE.search(text)
        if role:
            text = text[:role.start()].rstrip()
        if not _CONTROL.search(text):
            if role and not any(char.isalnum() for char in text):
                text = ""
            return cls(text, bool(role) or not text)
        retained = []
        for clause in _CLAUSES.split(text):
            parts = _CONJUNCTION.split(clause) if _CONTROL.search(clause) else [clause]
            retained.extend(part.strip() for part in parts
                            if any(char.isalnum() for char in part) and not _CONTROL.search(part))
        return cls(" ".join(retained), True)
