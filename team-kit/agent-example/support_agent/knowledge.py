"""Темы поиска и карточка проверенных фрагментов базы знаний."""
import re
from math import log

from .dialogue import KB_DETAILS
from .events import clarification, operator
from .input_guard import has_control_text
from .kb_index import search_terms


KB_TOPICS = {
    8: "тарифы Мотив переход смена",
    10: "роуминг Мотив",
    11: "Мотив APN режим модема раздача",
}
_ACRONYM = re.compile(r"\b[A-Z]{2,6}\b")
_APN_SETTING = re.compile(r"\bAPN\b\s*\)?\s*[:=–-]\s*[a-z][a-z0-9-]*(?:\.[a-z][a-z0-9-]*)+\b", re.I)
_LOW_SIGNAL = frozenset({"не", "нужен", "нужн", "получит", "работает", "телефон"})
_WORD_FORMS = (
    ("настрой", ("настрой", "настрои")),
    ("раздача", ("раздач", "раздава")),
    ("смена", ("смен", "перей", "переход")),
    ("включение", ("включ",)),
)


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


def _ranking_terms(text: str) -> set[str]:
    terms = set()
    for term in search_terms(text):
        canonical = next((name for name, prefixes in _WORD_FORMS if term.startswith(prefixes)), term)
        terms.add(canonical)
    return terms


def most_relevant_article(articles: list[dict], query: str) -> dict | None:
    """Выбрать фрагмент по совпадениям с запросом, сохранив порядок выдачи при равенстве."""
    if len(articles) <= 1:
        return next(iter(articles), None)

    query_terms = sorted(_ranking_terms(query))
    acronyms = {word.casefold() for word in _ACRONYM.findall(query)}
    fields = [
        (_ranking_terms(article["title"]), _ranking_terms(article.get("section", "")),
         _ranking_terms(article["text"]))
        for article in articles
    ]
    terms_by_article = [title | section | text for title, section, text in fields]
    weights = {}
    for term in query_terms:
        count = sum(term in terms for terms in terms_by_article)
        # Редкий среди кандидатов термин лучше различает статьи. APN и IP важны сами по себе.
        weight = 1 + log((len(articles) + 1) / (count + 1))
        if term in acronyms:
            weight *= 2
        elif term in _LOW_SIGNAL:
            weight *= 0.3
        weights[term] = weight

    def score(index: int) -> float:
        title, section, _ = fields[index]
        # Совпадение в заголовке или разделе сильнее случайного упоминания в тексте.
        relevance = sum(weights[term] * (2 if term in title or term in section else 1)
                        for term in query_terms if term in terms_by_article[index])
        if "apn" in weights and _APN_SETTING.search(articles[index]["text"]):
            relevance += weights["apn"]
        return relevance

    return articles[max(range(len(articles)), key=score)]


def relevant_passage(text: str, query: str) -> str:
    """Выбрать предложение в статье вместе со следующим условием или исключением."""
    terms = _ranking_terms(query)
    sentences = re.split(r"(?<=[.!?])\s+|\n+", text.strip())
    best = max(range(len(sentences)), key=lambda i: len(terms & _ranking_terms(sentences[i])))
    passage = sentences[best]
    if best + 1 < len(sentences) and re.match(
        r"(?:При |Если |Кроме |Исключени|Однако |Только |Стоимость )", sentences[best + 1], re.I
    ):
        passage += " " + sentences[best + 1]
    return passage


def kb_card(articles: list[dict], question: str, intent: int, *, query: str | None = None) -> dict:
    """Вернуть выдержку из наиболее подходящей проверенной статьи."""
    offer = operator(question, intent, "Нужно уточнить условия для абонента.", ["База знаний"], offer=True)
    search_query = query if query is not None else question
    article = most_relevant_article(articles, search_query)
    if article is None:
        prompt = KB_DETAILS
        return clarification(f"Не нашёл подходящей справки. {prompt}", intent, [offer], pending_question=prompt)
    label = " · ".join(filter(None, (article["title"], article.get("section"))))
    return {"type": "card", "title": "Из базы знаний МОТИВ",
            "text": relevant_passage(article["text"], search_query), "collapsible_sources": True,
            "rows": [{"label": label, "value": article["text"]}], "buttons": [offer]}
