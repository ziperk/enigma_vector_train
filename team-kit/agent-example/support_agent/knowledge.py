"""Поиск и сборка ответа из фактов базы знаний."""
import re
from html import unescape
from math import log

from .dialogue import KB_DETAILS
from .events import clarification, message, operator
from .input_guard import has_control_text
from .kb_index import search_terms


KB_TOPICS = {
    8: "тарифы Мотив переход смена",
    10: "роуминг Мотив",
    11: "Мотив APN режим модема раздача",
}
_ACRONYM = re.compile(r"\b[A-Z]{2,6}\b")
_APN_SETTING = re.compile(r"\bAPN\b\s*\)?\s*[:=–-]\s*[a-z][a-z0-9-]*(?:\.[a-z][a-z0-9-]*)+\b", re.I)
_STANDARD_APN = re.compile(
    r"Для доступа в Интернет используются точки доступа \(APN\)\s*:\s*"
    r"(?P<standard>[\w.-]+),\s*(?P<extra>[\w.-]+)\s*"
    r"\(при заказанной услуге (?P<condition>[^()\n]+)\)\.?",
    re.I,
)
_AUTO_SETTINGS = re.compile(
    r"^\s*[-•]\s*автоматически при установке новой SIM-карты в телефон,\s*"
    r"отправка настроек сопровождается SMS\b", re.I | re.M,
)
_MANUAL_SETTINGS_CHAT = re.compile(
    r"^\s*[-•]\s*отправка запроса через Чат поддержки[^\n]*"
    r"настройки будут отправлены в SMS-сообщении или на e-mail\b", re.I | re.M,
)
_LOW_SIGNAL = frozenset({"не", "нужен", "нужн", "получит", "работает", "телефон"})
_WORD_FORMS = (
    ("настрой", ("настрой", "настрои")),
    ("раздача", ("раздач", "раздава")),
    ("смена", ("смен", "перей", "переход")),
    ("включение", ("включ",)),
    ("безлимит", ("безлимит",)),
)
_SENTENCE_BOUNDARY = re.compile(r"(?<=[.!?])\s+(?=[А-ЯЁA-Z«])")
_ABBREVIATION = re.compile(r"\b(?:искл|т\s*\.\s*е|т\s*\.\s*ч|аб|руб|коп|г|см|др|моб)\.$", re.I)
_STEP = re.compile(r"^(\d{1,2})[.)]\s+(.+)$")
_BULLET = re.compile(r"^[-–—•·]\s+")
_ACTION = re.compile(
    r"^(?:(?:сначала|затем|далее|после этого)\s+)?(?:открыть|откройте|перейти|перейдите|"
    r"выбрать|выберите|нажать|нажмите|ввести|введите|указать|укажите|проверьте|"
    r"(?:включ|выключ|сохран|провер|перезапуст|подключ|пополн|отправ|запрос)(?:ить|ите)|"
    r"(?:убед|обрат)(?:иться|итесь)|дождаться|дождитесь)\b", re.I,
)
_PROSE_SEQUENCE = re.compile(
    r"^(?P<purpose>Для [^.!?]{5,100}?)\s+необходимо\s+(?P<first>[^.!?]+?)"
    r"\s+(?:а затем|затем|и(?= вручную\b))\s+(?P<next>[^.!?]+)[.!?]?$", re.I,
)
_OPTION_HEADING = re.compile(r"\b(?:способы|варианты|на выбор|любым способом)\b", re.I)
_CONDITION = re.compile(r"^(?:если|при|только|кроме|важно|перед|после|для этого)\b", re.I)
_PRICE_QUESTION = re.compile(r"\b(?:сколько стоит|цена|цену|стоимость|расценки|поч[её]м)\b", re.I)
_MONEY = re.compile(r"\d[\d\s]*(?:[.,]\d+)?\s*(?:₽|руб(?:лей|ля)?\b|коп(?:еек|ейки)?\b)", re.I)
_DESTINATION = re.compile(r"\b(?:в|во|по)\s+([а-яёa-z][а-яёa-z-]+)", re.I)
_ROAMING_CONTEXT = frozenset(
    "национальн международн роуминг поездк путешестви отпуск командировк настройк приложен "
    "стран регион сет телефон интернет личн моем своей друг любой как общ".split()
)
_GENERIC_TERMS = _LOW_SIGNAL | frozenset(
    {"мотив", "мобильн", "проверить", "подключить", "поездк", "узнать", "стоимость", "стоит", "сколько", "цен"}
)
_EXPLICIT_SETTINGS = frozenset({"apn", "раздача", "модем", "роутер"})
_WHERE_TO_LOOK = re.compile(r"\b(?:карт\w*|посмотр\w*|провер\w*|ознаком\w*|найт\w*)\b", re.I)
_SWITCH_TO = re.compile(r"\b(?:перей\w*\s+на|переход\s+на|выбор\s+и\s+переход\s+на)\b", re.I)
_TETHERING_PROBLEM = re.compile(r"\b(?:не\s+работает|недоступ\w*|невозмож\w*|запрещ\w*|огранич\w*)\b", re.I)
_GENERIC_HEADINGS = frozenset({"важно", "внимание", "особенности", "проверить", "проверка"})
_MAX_STEPS = 8
_MAX_GUIDE_TEXT = 1600
_ROAMING_AVAILABILITY = re.compile(
    r"\b(?:роуминг|интернет)\s+(?P<negative>не\s+)?(?:предоставляется|доступен|работает)\b", re.I,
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


def _plain(text: str) -> str:
    # В сообщениях чата квадратные скобки могут создать активную Markdown-ссылку.
    return " ".join(text.replace("[", "(").replace("]", ")").split())


def _sentences(line: str) -> list[str]:
    sentences = []
    start = 0
    for boundary in _SENTENCE_BOUNDARY.finditer(line):
        sentence = line[start:boundary.start()]
        if (_ABBREVIATION.search(sentence) or sentence.count("(") != sentence.count(")")
                or sentence.count("«") != sentence.count("»") or sentence.count('"') % 2):
            continue
        sentences.append(sentence)
        start = boundary.end()
    sentences.append(line[start:])
    return sentences


def _passages(text: str) -> list[tuple[str, tuple[str, ...]]]:
    """Сохранить фразы и связные инструкции в порядке статьи."""
    passages = []
    steps = []
    heading = ""
    numbered = False

    def flush(*, complete=True):
        if complete and steps and len(steps) <= _MAX_STEPS and sum(map(len, steps)) <= _MAX_GUIDE_TEXT:
            passages.append((heading, tuple(steps)))
        steps.clear()

    for raw_line in unescape(text).splitlines():
        line = raw_line.strip()
        if not line:
            continue
        is_prose = "|" not in line and "<" not in line
        step = _STEP.fullmatch(line)
        if step and is_prose and numbered and int(step[1]) == len(steps) + 1:
            steps.append(_plain(step[2]))
            continue
        if step and step[1] == "1" and is_prose:
            flush()
            numbered = True
            steps.append(_plain(step[2]))
            continue
        bullet = _BULLET.match(line)
        if bullet and is_prose and _ACTION.match(line[bullet.end():]) and not _OPTION_HEADING.search(heading):
            if numbered:
                flush()
                numbered = False
            steps.append(_plain(line[bullet.end():]))
            continue
        flush(complete=not step)
        numbered = False
        if step or not is_prose:
            continue
        if len(line) < 100 and (line.endswith(":") or line.isupper()):
            heading = _plain(line.rstrip(":"))
            continue
        sentences = _sentences(_BULLET.sub("", line))
        facts = []
        for sentence in sentences:
            fact = _plain(sentence)
            apn = _APN_SETTING.match(fact) or _STANDARD_APN.fullmatch(fact)
            if ((len(fact.split()) >= 3 or apn) and len(fact) <= 420
                    and (fact.endswith((".", "!", "?")) or bullet or apn)
                    and fact.count("(") == fact.count(")") and fact.count("«") == fact.count("»")
                    and fact.count('"') % 2 == 0 and not has_control_text(fact)):
                facts.append(fact)
        if (1 < len(facts) <= _MAX_STEPS and sum(map(len, facts)) <= _MAX_GUIDE_TEXT
                and not _OPTION_HEADING.search(heading) and all(_ACTION.match(fact) for fact in facts)):
            passages.append((heading, tuple(facts)))
        else:
            passages.extend((heading, (fact,)) for fact in facts)
    flush()
    return passages


def _destinations(question: str) -> set[str]:
    return {
        term for match in _DESTINATION.finditer(question)
        for term in _ranking_terms(match[1])
        if len(term) >= 3 and not any(term.startswith(prefix) for prefix in _ROAMING_CONTEXT)
    }


def _answer_parts(article: dict, question: str, query: str, intent: int) -> list[str]:
    terms = _ranking_terms(query) - _GENERIC_TERMS
    places = (_destinations(question) or _destinations(query)) if intent == 10 else set()
    needs_price = bool(_PRICE_QUESTION.search(question))
    settings = terms & _EXPLICIT_SETTINGS if intent == 11 else set()
    needs_apn = "apn" in settings
    needs_enable = "включение" in _ranking_terms(question)
    needs_coverage = "покрыти" in terms
    needs_switch = intent == 8 and "смена" in terms and "свой" in terms
    needs_unlimited = intent == 8 and "безлимит" in terms
    needs_tethering_diagnosis = "раздача" in settings and bool(re.search(r"\bпочему\b", question, re.I))
    label_terms = _ranking_terms(f"{article['title']} {article.get('section', '')}")
    if intent == 11 and not needs_price and "настрой" in terms and re.search(r"автоматическ\w+", query, re.I):
        if _AUTO_SETTINGS.search(article["text"]):
            answer = [
                "**При установке новой SIM-карты**",
                "1. Установите новую SIM-карту в телефон.",
                "2. Дождитесь SMS с автоматическими настройками.",
            ]
            if _MANUAL_SETTINGS_CHAT.search(article["text"]):
                answer += [
                    "",
                    "**Если SMS не пришло или SIM-карта уже установлена**",
                    "Запросите ручные настройки в чате поддержки. Их отправят по SMS или на электронную почту.",
                ]
            return answer
    if intent == 8 and not needs_price and "смена" in terms and "свой" not in terms:
        if article.get("section") == "Заказ" and "смена" in label_terms and re.search(
            r"(?im)^Личный кабинет, Моб\.приложение \(искл\. Вторая СИМ-карта\)$",
            article["text"],
        ):
            return [
                "Сменить тариф можно в личном кабинете или мобильном приложении.",
                "Исключение — «Вторая СИМ-карта».",
            ]
    candidates = []
    for heading, passage in _passages(article["text"]):
        text = " ".join(passage)
        if has_control_text(text):
            continue
        if "после поездки" in heading.casefold() and "после поездки" not in query.casefold():
            continue
        found = _ranking_terms(text)
        if not places <= found | label_terms | _ranking_terms(heading):
            continue
        if (needs_price and not _MONEY.search(text)) or not settings <= found:
            continue
        if needs_enable and "включение" not in found:
            continue
        if needs_coverage and ("покрыти" not in found or not _WHERE_TO_LOOK.search(text)):
            continue
        if needs_switch and ("свой" not in found or not _SWITCH_TO.search(text)):
            continue
        if needs_unlimited and not {"безлимит", "смена"} <= found:
            continue
        if needs_tethering_diagnosis and not _TETHERING_PROBLEM.search(text):
            continue
        overlap = terms & found
        if overlap:
            candidates.append((len(overlap) + 2 * len(places & found), heading, passage))
    if not candidates:
        return []
    _, heading, best = max(candidates, key=lambda item: (item[0], len(item[2])))
    details = [
        passage[0] for _, other_heading, passage in candidates
        if other_heading == heading and len(passage) == 1 and passage != best
        and _CONDITION.match(passage[0]) and not any(passage[0] in fact for fact in best)
    ]
    if heading.casefold() in _GENERIC_HEADINGS or heading.casefold() == article["title"].casefold():
        heading = ""
    if len(best) > 1:
        if _OPTION_HEADING.search(heading):
            return [f"**{heading}**", *(f"• {option}" for option in best)]
        answer = [f"**{heading or 'Что сделать'}**", *(f"{i}. {step}" for i, step in enumerate(best, 1))]
        if details and not needs_price:
            answer += ["", "**Что учесть**", *dict.fromkeys(details[:2])]
        return answer
    if needs_apn and (match := _STANDARD_APN.fullmatch(best[0])):
        extra = f"При подключённой услуге «{match['condition']}» укажите в поле APN **{match['extra']}**."
        if "ip" in terms:
            return [extra]
        return [
            "**Что сделать**",
            "1. Откройте настройки точки доступа (APN) для мобильного интернета.",
            f"2. Укажите в поле APN **{match['standard']}**.",
            "",
            "**Если подключён статический IP**",
            extra,
        ]
    if not needs_price and (sequence := _PROSE_SEQUENCE.fullmatch(best[0])):
        first = sequence["first"].rstrip(", ")
        next_step = sequence["next"]
        answer = [f"**{sequence['purpose']}**", f"1. {first[0].upper() + first[1:]}.",
                  f"2. {next_step[0].upper() + next_step[1:]}."]
        if details:
            answer += ["", "**Что учесть**", *dict.fromkeys(details[:2])]
        return answer
    answer = [f"**{heading}**", best[0]] if heading else [best[0]]
    if details and not needs_price:
        answer += ["", "**Что учесть**", *dict.fromkeys(details[:2])]
    return answer


def _conflicting_availability(articles: list[dict], destinations: set[str]) -> bool:
    for destination in destinations:
        by_service = {}
        for article in articles:
            for _, passage in _passages(article["text"]):
                for fact in passage:
                    if destination not in _ranking_terms(fact) or re.search(r"\b(?:если|при|кроме|только)\b", fact, re.I):
                        continue
                    for match in _ROAMING_AVAILABILITY.finditer(fact):
                        service = match[0].split()[0].casefold()
                        by_service.setdefault(service, set()).add(bool(match["negative"]))
        if any(len(values) > 1 for values in by_service.values()):
            return True
    return False


def kb_answer(articles: list[dict], question: str, intent: int, *, query: str) -> dict:
    """Собрать одно сообщение из подтверждённых действий и условий."""
    offer = operator(question, intent, "Нужно уточнить условия для абонента.", ["База знаний"], offer=True)
    if intent == 10 and _conflicting_availability(articles, _destinations(question) or _destinations(query)):
        return clarification(f"В базе знаний указаны разные условия. {KB_DETAILS}", intent, [offer],
                             pending_question=KB_DETAILS)
    remaining = list(articles)
    while remaining:
        article = most_relevant_article(remaining, query)
        parts = _answer_parts(article, question, query, intent)
        if parts:
            source = " · ".join(_plain(value) for value in (article["title"], article.get("section", "")) if value)
            return message("\n".join([*parts, "", f"**Источник** — {source}"]), [offer])
        remaining.remove(article)
    return clarification(f"В базе знаний нет подтверждённого ответа на этот вопрос. {KB_DETAILS}",
                         intent, [offer], pending_question=KB_DETAILS)
