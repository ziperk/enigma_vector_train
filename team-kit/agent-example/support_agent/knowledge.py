"""Темы поиска и карточка проверенных фрагментов базы знаний."""
from .dialogue import KB_DETAILS
from .events import clarification, operator
from .input_guard import has_control_text


KB_TOPICS = {
    8: "тарифы Мотив переход смена",
    10: "роуминг Мотив",
    11: "Мотив APN режим модема раздача",
}


def validated_articles(results: list[dict]) -> list[dict]:
    articles = []
    for article in results[:5]:
        if not isinstance(article, dict):
            continue
        title, snippet = article.get("title"), article.get("text")
        if not isinstance(title, str) or not title.strip() or not isinstance(snippet, str) or not snippet.strip():
            continue
        section = article.get("section")
        # Все отображаемые поля карточки затем попадают в историю чата.
        if any(has_control_text(part) for part in (title, section, snippet) if isinstance(part, str)):
            continue
        source = {"title": title.strip(), "text": snippet.strip()}
        if isinstance(section, str) and section.strip():
            source["section"] = section.strip()
        if type(article.get("article_id")) in (str, int):
            source["article_id"] = article["article_id"]
        articles.append(source)
    return articles


def kb_card(articles: list[dict], question: str, intent: int) -> dict:
    """Собрать ответ из фрагментов, прошедших validated_articles."""
    offer = operator(question, intent, "Нужно уточнить условия для абонента.", ["База знаний"], offer=True)
    rows = [{"label": " · ".join(filter(None, (article["title"], article.get("section")))),
             "value": article["text"]} for article in articles[:3]]
    if not rows:
        prompt = KB_DETAILS
        return clarification(f"Не нашёл подходящей справки. {prompt}", intent, [offer], pending_question=prompt)
    return {"type": "card", "title": "Из базы знаний МОТИВ", "rows": rows, "buttons": [offer]}
