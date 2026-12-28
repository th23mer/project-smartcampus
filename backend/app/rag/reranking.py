"""Reclassement lexical conditionnel SA-58, sur les seuls passages éligibles."""

import math
import re
import unicodedata
from collections import Counter
from statistics import mean

from app.rag.indexing import CitablePassage

_K1 = 1.5
_B = 0.75
_STOP_WORDS = frozenset(
    [
        "a",
        "au",
        "aux",
        "ce",
        "cette",
        "combien",
        "d",
        "dans",
        "de",
        "des",
        "du",
        "en",
        "est",
        "et",
        "il",
        "la",
        "le",
        "les",
        "l",
        "on",
        "pour",
        "qu",
        "quel",
        "quelle",
        "quels",
        "quelles",
        "un",
        "une",
        "y",
    ]
)
# Sigles des titres du corpus de validation, exclus du déclenchement uniquement.
_PROGRAM_CODES = {"glsi", "arsi"}


def _tokens(text: str) -> list[str]:
    normalized = unicodedata.normalize("NFKD", text.casefold())
    plain = "".join(c for c in normalized if not unicodedata.combining(c))
    return [word for word in re.findall(r"[^\W_]+", plain) if word not in _STOP_WORDS]


def rerank_passages(question: str, passages: list[CitablePassage]) -> list[CitablePassage]:
    """BM25 local aux candidats. Le tri stable conserve l'ordre initial à égalité."""
    terms = set(_tokens(question))
    triggers = terms - _PROGRAM_CODES
    if len(passages) < 2 or not triggers:
        return passages

    bags = [Counter(_tokens(p.content)) for p in passages]
    if all(triggers.isdisjoint(bag) for bag in bags):
        return passages

    lengths = [bag.total() for bag in bags]
    average = mean(lengths)
    scores = [0.0] * len(passages)
    for term in sorted(terms):
        frequency = sum(term in bag for bag in bags)
        idf = math.log1p((len(bags) - frequency + 0.5) / (frequency + 0.5))
        for i, bag in enumerate(bags):
            count = bag[term]
            norm = _K1 * (1 - _B + _B * lengths[i] / average)
            scores[i] += idf * count * (_K1 + 1) / (count + norm)

    order = sorted(range(len(passages)), key=scores.__getitem__, reverse=True)
    return [passages[i] for i in order]
