"""Ограниченный по размеру и времени векторный индекс фрагментов справки в RAM."""

import hashlib
import math
import re
from collections import Counter, OrderedDict
from dataclasses import dataclass
from threading import Lock
from time import monotonic


_WORD = re.compile(r"[^\W_]+", re.UNICODE)
_ENDING = re.compile(r"(иями|ями|ами|ого|его|ому|ему|ыми|ими|ой|ый|ий|ая|яя|ое|ее|ом|ем|ам|ям|ах|ях|ов|ев|ы|и|а|я|е|у|ю|й)$")
_STOP = frozenset("а и в во на для про с со из по к от у об о это я вы мне меня мой как какой какая какие "
                  "какие-нибудь что че за ли там здесь подскажите пожалуйста узнать хочу можно условия".split())
_GENERIC = frozenset("мотив интернет мобильн тариф роуминг связь связ услуг опци настройк "
                     "стоимость скорост скорость звонк звонок смс sms границ".split())
# Основа существительного после удаления падежного окончания.
_SYNONYMS = {"инет": "интернет", "цен": "стоимость", "цена": "стоимость", "стоимост": "стоимость"}
_EXACT_ONLY = re.compile(r"\d|\b(?:не|нет|без|кроме|только|или|вместо|исключая)\b")


def search_terms(text: str) -> list[str]:
    terms = []
    for word in _WORD.findall(text.casefold().replace("ё", "е")):
        if word in _STOP:
            continue
        stem = _ENDING.sub("", word) if len(word) >= 5 else word
        terms.append(_SYNONYMS.get(stem, stem))
    return terms


def _vector(terms: list[str]) -> dict[str, float]:
    # Логарифмический TF и нормировка L2 для косинусного сходства.
    weights = {term: 1 + math.log(count) for term, count in Counter(terms).items()}
    norm = math.sqrt(sum(weight * weight for weight in weights.values()))
    return {term: weight / norm for term, weight in weights.items()}


@dataclass
class _Fragment:
    article: dict
    vector: dict[str, float]


@dataclass
class _ResultSet:
    expires: float
    fragments: list[_Fragment]


class KnowledgeIndex:
    def __init__(self, *, capacity: int = 64, ttl: float = 900):
        if capacity < 1 or ttl <= 0:
            raise ValueError("Ёмкость индекса и срок хранения должны быть положительными")
        self._capacity = capacity
        self._ttl = ttl
        self._lock = Lock()
        self._entries: OrderedDict[tuple[str, int, bytes], _ResultSet] = OrderedDict()
        self._generation = 0

    @property
    def generation(self) -> int:
        with self._lock:
            return self._generation

    @staticmethod
    def _key(scope: str, intent: int, query: str) -> tuple[str, int, bytes]:
        normalized = " ".join(query.casefold().split())
        return scope, intent, hashlib.sha256(normalized.encode()).digest()

    def _purge(self) -> None:
        now = monotonic()
        for key in [key for key, entry in self._entries.items() if entry.expires <= now]:
            del self._entries[key]

    def invalidate(self, scope: str) -> None:
        """Удалить справку данного сеанса при отказе в авторизации."""
        with self._lock:
            # Запоздавшие результаты уже начатых поисков пропускают запись после отказа.
            self._generation += 1
            for key in [key for key in self._entries if key[0] == scope]:
                del self._entries[key]

    def store(self, scope: str, intent: int, query: str, articles: list[dict], *, generation: int | None = None) -> None:
        """Сохранить проверенную выдачу стенда и проиндексировать её фрагменты."""
        if not query.strip() or "[скрыто]" in query.casefold():
            return
        fragments = []
        for source in articles[:5]:
            article = {k: source[k] for k in ("title", "section", "text") if k in source}
            article_id = source.get("article_id")
            if type(article_id) is int or (isinstance(article_id, str) and len(article_id) <= 256):
                article["article_id"] = article_id
            title, section, body = article["title"], article.get("section") or "", article["text"]
            # Не сопоставляем запрос с неполной выдачей, если она превышает бюджет кэша.
            if len(title) + len(section) + len(body) > 4096 or len(str(article.get("article_id", ""))) > 256:
                return
            terms = search_terms(title + " " + section) * 2 + search_terms(body)
            fragments.append(_Fragment(article, _vector(terms)))
        if not fragments:
            return

        key = self._key(scope, intent, query)
        with self._lock:
            if generation is not None and generation != self._generation:
                return
            self._purge()
            self._entries[key] = _ResultSet(monotonic() + self._ttl, fragments)
            self._entries.move_to_end(key)
            while len(self._entries) > self._capacity:
                self._entries.popitem(last=False)

    def search(self, scope: str, intent: int, query: str) -> list[dict]:
        if not query.strip() or "[скрыто]" in query.casefold():
            return []
        key = self._key(scope, intent, query)
        with self._lock:
            self._purge()
            entry = self._entries.get(key)
            if entry is not None:
                self._entries.move_to_end(key)
                return [fragment.article.copy() for fragment in entry.fragments]
            batches = [entry for (owner, topic, _), entry in self._entries.items()
                       if owner == scope and topic == intent]

        if not batches or _EXACT_ONLY.search(query.casefold()):
            return []
        query_vector = _vector(search_terms(query))
        if len(query_vector) < 2 or not (query_vector.keys() - _GENERIC):
            return []
        matches = {}
        for batch in batches:
            for fragment in batch.fragments:
                vector = fragment.vector
                if not query_vector.keys() <= vector.keys():
                    continue
                similarity = sum(weight * vector[term] for term, weight in query_vector.items())
                if similarity < 0.16:
                    continue
                article = fragment.article
                identity = (article["title"], article.get("section"), article["text"])
                matches[identity] = (similarity, article)
        ranked = sorted(matches.values(), key=lambda item: item[0], reverse=True)
        return [article.copy() for _, article in ranked[:5]]
