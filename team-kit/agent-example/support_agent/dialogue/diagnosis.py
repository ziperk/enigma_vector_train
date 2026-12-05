"""Сохраняет итог диагностики между репликами чата."""

import hmac
import json
import re
from base64 import urlsafe_b64decode, urlsafe_b64encode
from secrets import token_bytes

from ..responses.events import operator
from ..subscriber.internet import DIAGNOSIS_HANDOFF_TEXT


_KEY = token_bytes(32)
OPERATOR_REQUEST = re.compile(
    r"(?:(?:пожалуйста|тогда)[, ]+)*(?:(?:позови(?:те)?|вызови(?:те)?|подключи(?:те)?|хочу|можно) (?:мне )?оператора"
    r"|(?:переведи(?:те)?|соедини(?:те)?)(?: меня)? (?:на|с) оператор(?:а|ом)"
    r"|передай(?:те)? (?:вопрос )?оператору|(?:мне )?нужен оператор|оператора|оператор)(?:[, ]+пожалуйста)?",
    re.I,
)
STILL_BROKEN = re.compile(
    r"(?:(?:проверил[аи]? (?:APN|настройки(?: APN)?|точку доступа)|сделал[аи]?)[,. ]+)?"
    r"(?:(?:это |ничего |вс[её] равно )?не помогло|(?:интернет )?"
    r"(?:вс[её] ещ[её]|по-прежнему|так и) не (?:работает|заработал)|проблема (?:осталась|сохраняется))",
    re.I,
)


def _signature(payload: str, token: str) -> str:
    return hmac.digest(_KEY, f"{token}\0{payload}".encode(), "sha256").hex()


def seal_diagnosis(button: dict, token: str) -> str:
    details = {key: button[key] for key in ("question", "intent", "summary", "checked")}
    payload = urlsafe_b64encode(json.dumps(details, ensure_ascii=False).encode()).decode()
    return f"{payload}.{_signature(payload, token)}"


def previous_diagnosis(history: list[dict], token: str) -> dict | None:
    if not history or history[-1]["role"] != "assistant" or not (value := history[-1].get("diagnosis_ref")):
        return None
    payload, _, signature = value.partition(".")
    # Проверяем подпись до чтения данных, которые вернул клиент.
    if hmac.compare_digest(signature, _signature(payload, token)):
        return json.loads(urlsafe_b64decode(payload))
    return None


def diagnosis_handoff(diagnosis: dict, *, still_broken: bool = False) -> dict:
    details = dict(diagnosis)
    if still_broken:
        details["summary"] += " Абонент сообщает, что проблема сохраняется."
    return {**operator(**details), "text": DIAGNOSIS_HANDOFF_TEXT}
