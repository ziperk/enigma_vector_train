"""Поиск и сборка ответа из фактов базы знаний."""
import re
from html import unescape
from math import log

from .dialogue import KB_DETAILS, OPERATOR_OFFER, TOPIC_QUESTIONS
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
    ("настрой", ("настрой", "настрои", "параметр", "конфигурац")),
    ("раздача", ("раздач", "раздава", "хотспот", "тетеринг")),
    ("смена", ("смен", "перей", "переход")),
    ("включение", ("включ",)),
    ("цена", ("стоим", "расцен", "почем", "цен")),
    ("безлимит", ("безлимит",)),
    ("автоматически", ("автоматич", "автонастр")),
    ("отключение", ("отключ", "выключ")),
    ("покрытие", ("покрыти",)),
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
    r"^(?:(?P<purpose>Для [^.!?]{5,100}?)\s+(?:необходимо|нужно|следует)\s+)?(?P<first>[^.!?]+?)"
    r",?\s+(?:а затем|затем|а после этого|и после этого)\s+(?P<next>[^.!?]+)[.!?]?$", re.I,
)
_OPTION_HEADING = re.compile(r"\b(?:способ\w*|вариант\w*|на выбор|один из|любой из)\b", re.I)
_CONDITION = re.compile(r"^(?:если|при|только|кроме|важно|перед|после|однако|исключени\w*|ограничени\w*|для этого)\b", re.I)
_PRICE_QUESTION = re.compile(
    r"\b(?:сколько (?:сто(?:ит|ят)|(?:за)?пла(?:чу|тить)|спишут|будет стоить|обойд[её]тся)|"
    r"какова плата|цен[ауеы]|стоимость|расценк\w*|поч[её]м)\b", re.I)
_MONEY = re.compile(r"\d[\d\s]*(?:[.,]\d+)?\s*(?:₽|руб(?:лей|ля|ль)?\b|коп(?:еек|ейки|ейку)?\b)", re.I)
_PRICE_UNITS = {
    "internet": re.compile(r"\b(?:интернет\w*|инет\w*|трафик\w*|мб|гб|мегабайт\w*|гигабайт\w*)\b", re.I),
    "voice": re.compile(r"\b(?:звон\w*|позвон\w*|вызов\w*|разговор\w*|минут\w*|мин)\b", re.I),
    "sms": re.compile(r"\b(?:смс|sms|сообщени\w*)\b", re.I),
}
_PLACE_WORD = r"[а-яёa-z][а-яёa-z-]+"
_DESTINATION = re.compile(rf"\b(?:в|во|по|из|на|про|насч[её]т|о|об)\s+({_PLACE_WORD})", re.I)
_BARE_DESTINATION = re.compile(rf"(?:а\s+)?({_PLACE_WORD}(?:\s+{_PLACE_WORD}){{0,2}})\s*[?!.]*", re.I)
_PLACE_REFERENCE = re.compile(r"\b(?:там|здесь|туда|оттуда|(?:этой|той)\s+стране)\b", re.I)
_ADJECTIVE_END = re.compile(r"(?:ая|яя|ою|ую|ой|ом|ого|ых|ые|ый|ий)$", re.I)
_ROAMING_CONTEXT = tuple(
    "национальн международн роуминг поездк путешестви отпуск командировк настройк приложен "
    "стран регион сет телефон интернет личн моем своей друг любой как общ пути абонент кабинет "
    "мотив смартфон руб мегабайт минут день месяц сайт карт передач сим андроид айфон связ счет тариф номер "
    "отличи мобильн устройств пакет офис случа поддержк операто почт стоим цен сумм мор скольк "
    "этой этом эту это той том туда оттуда голос звон sms смс сообщен входящ исходящ покрыти "
    "баланс деньг мегабайт минут руб расценк остаток доступ работа почем".split()
)
_GENERIC_TERMS = _LOW_SIGNAL | frozenset(
    {"мотив", "мобильн", "проверить", "подключить", "поездк", "узнать", "стоимость", "стоит", "сколько", "цен"}
)
_EXPLICIT_SETTINGS = frozenset({"apn", "раздача", "модем", "роутер"})
_MAX_STEPS = 8
_MAX_GUIDE_TEXT = 1600
_SERVICE = r"(?:мобильн(?:ый|ая)\s+)?(роуминг|интернет|связь)"
_AVAILABILITY = r"((?:не\s*)?(?:предоставляется|поддерживается|доступ(?:ен|на)|работает)|отсутствует)"
_SERVICE_FIRST = re.compile(rf"\b{_SERVICE}\s+{_AVAILABILITY}\b", re.I)
_STATUS_FIRST = re.compile(rf"\b{_AVAILABILITY}\s+{_SERVICE}\b", re.I)
_QUALIFIED_APN = re.compile(r"\b([a-z0-9-]+(?:\.[a-z0-9-]+)+)\s*\(([^()]+)\)", re.I)
_SMS_EXAMPLE = re.compile(
    r"\b(?P<medium>sms|смс|сообщени[ея]|уведомлени[ея])(?:[- ](?:сообщени[ея]|следующего содержания|с текстом))?"
    r"\s*[:–-]?\s*(?=[«\"“])", re.I)
_INTERNAL_CODES = re.compile(r"^(?:Спец\w*\s+)?(?:[А-ЯЁ]{2,3}\s*[,/]\s*)+[А-ЯЁ]{2,3}(?:[.\s–—:-]|$)")
_DISPLAY_FORMS = (
    (re.compile(r"\bв\s+т\.\s*ч\.", re.I), "в том числе"),
    (re.compile(r"\bискл\.\s*:?\s*", re.I), "исключение — "),
    (re.compile(r"\bв\s+МП\b", re.I), "в мобильном приложении"),
    (re.compile(r"\bиз\s+МП\b", re.I), "из мобильного приложения"),
    (re.compile(r"\bМП\b"), "мобильное приложение"),
)
_GENERIC_HEADINGS = {"проверить", "проверка", "важно", "внимание", "особенности"}
_CHANNELS = (
    (re.compile(r"\b(?:моб\.?\s*|мобильн\w*\s+)приложени", re.I), "В мобильном приложении"),
    (re.compile(r"\bличн\w*\s+кабинет", re.I), "В личном кабинете"),
)
_CAUSE = re.compile(r"\b(?:из-за|потому|поскольку|причин\w*|при |если |запрещ\w*|огранич\w*|"
                    r"недоступ\w*|отключен\w*|сбо\w*|не (?:поддерж\w*|разреш\w*|хватает))\b", re.I)
_CHANNEL = re.compile(r"\b(?:в |через |из |на |по |с помощью |с )(?:(?:личн|мобильн|люб|официальн)\w*\s+)?"
                      r"(?:приложени\w*|кабинет\w*|офис\w*|салон\w*|сайт\w*|ссылк\w*|форм\w*|меню|"
                      r"настройк\w*|команд\w*|кнопк\w*|карт\w*|чат\w*|поддерж\w*)\b|\*\d+[\d*]*#", re.I)
_CAN_ACT = re.compile(r"\b(?:можно|нельзя|разреш\w*|запрещ\w*|(?:не\s*)?доступ\w*|"
                      r"архивн\w*|закрыт\w*|прекращ\w*|невозмож\w*|"
                      r"не\s+(?:предусмотр\w*|возмож\w*|действ\w*|предоставл\w*))\b", re.I)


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
        if any(has_control_text(unescape(part)) for part in (title, section, snippet) if isinstance(part, str)):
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
        # Цитата уведомления и рабочие обозначения подразделений нужны только в полном источнике.
        if _INTERNAL_CODES.match(_BULLET.sub("", line)):
            continue
        sms = _SMS_EXAMPLE.search(line)
        if sms:
            line = line[:sms.end("medium")] + "."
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
        if bullet and is_prose and (_ACTION.match(line[bullet.end():]) or _OPTION_HEADING.search(heading)):
            if numbered:
                flush()
                numbered = False
            item = _plain(line[bullet.end():])
            if item.count("(") == item.count(")") and item.count("«") == item.count("»") and not item.count('"') % 2:
                steps.append(item)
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
            apn = _APN_SETTING.search(fact) or ("apn" in fact.casefold() and "." in fact)
            if ((len(fact.split()) >= 2 or apn) and len(fact) <= 420
                    and (fact.endswith((".", "!", "?", ")", "»")) or bullet or apn or len(sentences) == 1)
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


def _place_terms(text: str) -> set[str]:
    # У названий с беглой гласной основа в косвенном падеже короче именительной.
    return {re.sub(r"(?<=[бвгджзклмнпрстфхцчшщ])[ео](?=[бвгджзклмнпрстфхцчшщ]$)", "", term)
            for term in _ranking_terms(text)}


def explicit_places(text: str) -> set[str]:
    places = set()
    for match in _DESTINATION.finditer(text):
        first = match[1]
        stems = _ranking_terms(first)
        if not stems or any(len(term) < 3 or term.startswith(_ROAMING_CONTEXT) for term in stems):
            continue
        terms = _place_terms(first)
        if _ADJECTIVE_END.search(first) and (tail := re.match(rf"\s+({_PLACE_WORD})", text[match.end():], re.I)):
            terms.update(_place_terms(tail[1]))
        places.update(terms)
    return places


def requested_places(articles: list[dict], question: str, query: str = "") -> set[str]:
    if places := explicit_places(question):
        return places
    # Название может стоять без предлога и со строчной буквы. Сопоставляем его с географией выдачи.
    in_sources = set()
    for article in articles:
        for field in ("title", "section", "text"):
            in_sources.update(explicit_places(article.get(field, "")))
    if places := _place_terms(question) & in_sources:
        return places
    bare = _BARE_DESTINATION.fullmatch(question.strip())
    if bare and not _PLACE_REFERENCE.search(question):
        words = bare[1].split()
        names = [word for word in words if (stems := _ranking_terms(word))
                 and not any(term.startswith(_ROAMING_CONTEXT) for term in stems)]
        if len(names) == 1 or (len(names) == 2 and _ADJECTIVE_END.search(names[0])):
            return _place_terms(" ".join(names))
    return explicit_places(query) or (_place_terms(query) & in_sources)


def _passage_locations(passages, label_terms, requested):
    scopes = []
    last_heading = None
    locations = label_terms
    for heading, passage in passages:
        if heading != last_heading:
            locations = explicit_places(heading) or (label_terms | (requested & _place_terms(heading)))
            last_heading = heading
        locations = explicit_places(" ".join(passage)) or locations
        scopes.append(locations)
    return scopes


def _answer_parts(article: dict, question: str, query: str, intent: int, places: set[str]) -> list[str]:
    terms = _ranking_terms(query) - _GENERIC_TERMS
    needs_price = bool(_PRICE_QUESTION.search(question))
    price_units = {unit for unit, regex in _PRICE_UNITS.items() if regex.search(question)} if needs_price else set()
    settings = terms & _EXPLICIT_SETTINGS if intent == 11 else set()
    label = f"{article['title']} {article.get('section', '')}"
    label_terms = _ranking_terms(label)
    asks_cause = bool(re.search(r"\b(?:почему|из-за чего|по какой причине)\b", question, re.I))
    asks_channel = bool(re.search(r"\b(?:где|каким способом|куда обратиться)\b", question, re.I))
    if not needs_price:
        asks_channel |= bool(re.search(r"\bкак (?:проверить|узнать|посмотреть|найти)\b", question, re.I))
        asks_channel |= intent == 8 and "смена" in terms and bool(re.search(r"\bкак\b", question, re.I))
    asks_permission = bool(re.search(r"\b(?:можно (?:ли|подключ\w*|перей\w*|смен\w*)|"
                                     r"могу ли|получится ли|доступ\w* ли)\b", question, re.I))
    passages = _passages(article["text"])
    candidates = []
    if intent == 10:
        # Заголовок без предлога также может называть запрошенную страну.
        scopes = _passage_locations(passages, explicit_places(label) or (places & _place_terms(label)), places)
    else:
        scopes = [set()] * len(passages)
    for pos, (heading, passage) in enumerate(passages):
        text = " ".join(passage)
        if has_control_text(text):
            continue
        found = _ranking_terms(text)
        heading_terms = _ranking_terms(heading)
        if places and not places <= scopes[pos] | _place_terms(text):
            continue
        if not places and scopes[pos]:
            continue  # Условия конкретной территории требуют подтверждения этой территории в диалоге.
        if asks_cause and not _CAUSE.search(text):
            continue
        if asks_channel:
            has_method = (_CHANNEL.search(text) or _ACTION.match(text) or _CHANNEL.search(heading)
                          or ("смена" in found and any(pattern.search(label) for pattern, _ in _CHANNELS)))
            if not has_method:
                continue
        if asks_permission and not (_CAN_ACT.search(text) or _ACTION.match(text) or _CHANNEL.search(text)):
            continue
        if needs_price:
            statuses = {service for service, negative in _availability(text) if negative}
            found_units = {unit for unit, regex in _PRICE_UNITS.items() if regex.search(text)}
            if not found_units:
                found_units = {unit for unit, regex in _PRICE_UNITS.items() if regex.search(heading or label)}
            general_outage = bool(statuses & {"роуминг", "связь"})
            has_cost = _MONEY.search(text) or re.search(r"\bбесплатн", text, re.I)
            if not general_outage and (not price_units <= found_units or not (statuses or has_cost)):
                continue
        if not settings <= found | heading_terms | label_terms:
            continue
        overlap = terms & found
        topic = terms & (heading_terms | label_terms)
        facets = terms & {"безлимит", "покрытие", "автоматически", "отключение", "включение"}
        if facets <= found | heading_terms | label_terms and (overlap or topic or places):
            candidates.append((2 * len(overlap) + len(topic) + 3 * len(places & found), len(passage), pos))
    if not candidates:
        return []
    _, _, pos = max(candidates, key=lambda item: item[:2])
    return _render_passage(article["title"], question, passages, scopes, pos, terms)


def _render_passage(title, question, passages, scopes, pos, terms) -> list[str]:
    heading, best = passages[pos]
    # Сохраняем непосредственно следующие оговорки из этой же части статьи.
    details = []
    for index, (next_heading, part) in enumerate(passages[pos + 1:], pos + 1):
        if scopes[index] != scopes[pos] or next_heading != heading or len(part) != 1 or not _CONDITION.match(part[0]):
            break
        details.append(part[0])
    if "apn" in terms and len(best) == 1:
        # У таблиц точек доступа исключение часто указано рядом со значением в скобках.
        matches = [match for match in _QUALIFIED_APN.finditer(best[0])
                   if (_ranking_terms(question) - {"apn", "настрой"}) & _ranking_terms(match[2])]
        if len(matches) == 1:
            best = (f"APN: {matches[0][1]} ({matches[0][2]}).",)
        elif (standard := _APN_SETTING.search(best[0])) and _QUALIFIED_APN.search(best[0]):
            qualified = list(_QUALIFIED_APN.finditer(best[0]))
            default = standard[0].split(":")[-1].strip()
            if re.fullmatch(r"[a-z0-9-]+(?:\.[a-z0-9-]+)+", default, re.I) and all(
                    match[1] != default for match in qualified):
                return [f"В поле APN укажите **{default}**.", "",
                        *(f"• **{match[1]}** — {match[2]}." for match in qualified)]
    if heading.casefold() in _GENERIC_HEADINGS:
        heading = ""
    if not heading:
        heading = next((name for pattern, name in _CHANNELS if pattern.search(title)), "")
    if len(best) > 1:
        if _OPTION_HEADING.search(heading):
            answer = [f"**{heading}**", *(f"• {option}" for option in best)]
        else:
            answer = [f"**{heading or 'Что сделать'}**", *(f"{i}. {step}" for i, step in enumerate(best, 1))]
    elif ((sequence := _PROSE_SEQUENCE.fullmatch(best[0]))
            and (_ACTION.match(sequence["first"]) or sequence["purpose"])):
        first = sequence["first"].rstrip(", ")
        next_step = sequence["next"]
        answer = [f"**{sequence['purpose'] or heading or 'Что сделать'}**", f"1. {first[0].upper() + first[1:]}.",
                  f"2. {next_step[0].upper() + next_step[1:]}."]
    else:
        answer = [f"**{heading}**", best[0]] if heading else [best[0]]
    if details:
        answer += ["", "**Что учесть**", *dict.fromkeys(details)]
    if "автоматически" in terms and _OPTION_HEADING.search(heading):
        for alternative, options in passages:
            if _OPTION_HEADING.search(alternative) and re.search(r"\bручн", alternative, re.I):
                answer += ["", f"**{alternative}**", *(f"• {option}" for option in options)]
                break
    return answer


def _availability(text: str):
    for regex in (_SERVICE_FIRST, _STATUS_FIRST):
        for match in regex.finditer(text.casefold()):
            service, status = match.groups() if regex is _SERVICE_FIRST else match.groups()[::-1]
            yield service, status.startswith(("не", "отсутств"))


def _conflicting_availability(articles: list[dict], destinations: set[str]) -> bool:
    for destination in destinations:
        by_service = {}
        for article in articles:
            label = _place_terms(f"{article['title']} {article.get('section', '')}")
            passages = _passages(article["text"])
            for (_, passage), locations in zip(passages, _passage_locations(passages, label, destinations)):
                for fact in passage:
                    if (destination not in locations | _place_terms(fact)
                            or re.search(r"\b(?:если|при|кроме|только)\b", fact, re.I)):
                        continue
                    for service, negative in _availability(fact):
                        by_service.setdefault(service, set()).add(negative)
        if any(len(values) > 1 for values in by_service.values()):
            return True
    return False


def kb_card(articles: list[dict], question: str, intent: int, *, query: str | None = None,
            turns: tuple[tuple[int, str], ...] = ()) -> dict:
    """Собрать одно сообщение из подтверждённых действий и условий."""
    offer = operator(question, intent, "Нужно уточнить условия для абонента.", ["База знаний"], offer=True)
    query = query or question
    places = set()
    anchor = turns[-1][0] if turns else 0
    if intent == 10:
        if turns:
            for position, text in turns:
                if places := requested_places(articles, text):
                    anchor = position
                    break
        else:
            places = requested_places(articles, question, query)
    conflict = bool(places and _conflicting_availability(articles, places))
    remaining = [] if conflict else list(articles)
    state = {"active_intent": intent, "knowledge_turn": anchor + 1} if 0 < anchor < 20 else {}
    while remaining:
        article = most_relevant_article(remaining, query)
        parts = _answer_parts(article, question, query, intent, places)
        if parts:
            source = " · ".join(_plain(value) for value in (article["title"], article.get("section", "")) if value)
            summary = "\n".join(parts)
            for pattern, replacement in _DISPLAY_FORMS:
                summary = pattern.sub(replacement, summary)
            return {"type": "card", "title": "Из базы знаний МОТИВ", "text": summary,
                    "collapsible_sources": True, "rows": [{"label": source, "value": article["text"]}],
                    "buttons": [offer], **({"dialogue_state": state} if state else {})}
        remaining.remove(article)
    if places:
        detail = ("В справке для этой страны указаны разные условия роуминга." if conflict else
                  "В справке нет подтверждённых условий роуминга для этой страны по вашему вопросу.")
        event = clarification(f"{detail} {OPERATOR_OFFER}", intent, [offer], pending_question=OPERATOR_OFFER)
        event["dialogue_state"].update(state)
        return event
    prompt = TOPIC_QUESTIONS[10] if intent == 10 else KB_DETAILS
    return clarification(f"В базе знаний нет подтверждённого ответа на этот вопрос. {prompt}",
                         intent, [offer], pending_question=prompt)
