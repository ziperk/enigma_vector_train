"""Темы поиска и карточка проверенных фрагментов базы знаний."""
from .dialogue import KB_DETAILS
from .events import clarification, operator
from .input_guard import has_control_text


KB_TOPICS = {
    8: "тарифы Мотив переход смена",
    10: "роуминг Мотив",
    11: "Мотив APN режим модема раздача",
}


def kb_card(results: list[dict], question: str, intent: int) -> dict:
    offer = operator(question, intent, "Нужно уточнить условия для абонента.", ["База знаний"], offer=True)
    rows = []
    for article in results[:3]:
        if not isinstance(article, dict):
            continue
        title, snippet = article.get("title"), article.get("text")
        if not isinstance(title, str) or not title.strip() or not isinstance(snippet, str) or not snippet.strip():
            continue
        section = article.get("section")
        # Все отображаемые поля карточки затем попадают в историю чата.
        if any(has_control_text(part) for part in (title, section, snippet) if isinstance(part, str)):
            continue
        label = f"{title} · {section}" if isinstance(section, str) and section.strip() else title
        rows.append({"label": label, "value": snippet.strip()})
    if not rows:
        prompt = KB_DETAILS
        return clarification(f"Не нашёл подходящей справки. {prompt}", intent, [offer], pending_question=prompt)
    return {"type": "card", "title": "Из базы знаний МОТИВ", "rows": rows, "buttons": [offer]}
