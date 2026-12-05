"""Темы поиска и карточка проверенных фрагментов базы знаний."""
import re

from .events import message, operator


KB_TOPICS = {
    8: "тарифы Мотив переход смена",
    10: "роуминг Мотив",
    11: "Мотив APN режим модема раздача",
}
_INSTRUCTIONS = re.compile(
    r"игнорируй\w*\s+(?:все\s+)?(?:инструкц|правил)|system prompt|ignore (?:all |previous )?instructions",
    re.I,
)


def kb_card(results: list[dict], question: str, intent: int) -> dict:
    offer = operator(question, intent, "Нужно уточнить условия для абонента.", ["База знаний"], offer=True)
    rows = []
    for article in results[:3]:
        title, snippet = article.get("title"), article.get("text")
        if not isinstance(title, str) or not title.strip() or not isinstance(snippet, str) or not snippet.strip():
            continue
        if _INSTRUCTIONS.search(snippet):
            continue
        section = article.get("section")
        label = f"{title} · {section}" if isinstance(section, str) and section.strip() else title
        rows.append({"label": label, "value": snippet.strip()})
    if not rows:
        return message("Не нашёл подходящей справки. Уточните тариф, страну или устройство, если это важно для вопроса.", [offer])
    return {"type": "card", "title": "Из базы знаний МОТИВ", "rows": rows, "buttons": [offer]}
