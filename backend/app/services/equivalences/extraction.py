"""Lecture structurée d'un relevé ou d'un descriptif par le LLM (SA-70).

Le LLM recopie des extraits ; **le code vérifie** que chaque valeur est écrite dans le texte du
PDF et rejette le reste. Le résultat est une proposition que le candidat corrige et confirme.
"""

from __future__ import annotations

import re
import unicodedata
from collections import Counter
from collections.abc import Sequence
from dataclasses import dataclass, field
from decimal import Decimal
from typing import Any

import httpx
from pydantic import ValidationError

from app.agents.llm import chat_with_tools, json_object
from app.agents.prompts import load_prompt, render_prompt
from app.core.config import Settings
from app.schemas.equivalences import SubjectIn
from app.services.equivalences.pdf_text import segments
from app.services.equivalences.queue import LlmOutputError, llm_settings

PROMPT_VERSION = "equivalence_extraction_v2"
SYSTEM_PROMPT = "equivalence/extraction_v2_system.txt"
USER_PROMPT = "equivalence/extraction_v2_user.txt"

NUMBER_FIELDS = ("hours", "credits", "grade")
TEXT_FIELDS = ("content", "competencies")
#: Refus du formulaire (type d'erreur Pydantic) → raison ; les autres valent « out_of_range ».
FORM_ISSUES = {
    "string_too_long": "too_long",
    "decimal_max_places": "too_many_decimals",
    "int_parsing": "too_many_decimals",
}

_NUMBER = re.compile(r"\d+(?:[.,]\d+)?")
#: Mot ou nombre entier, décimales comprises (« 13,50 » ne se coupe pas à la virgule).
_WORD = re.compile(r"\w+(?:(?<=\d)[.,]\d+)*")
_NULLABLE_STRING = {"type": ["string", "null"]}
RESPONSE_FORMAT: dict[str, Any] = {
    "type": "json_schema",
    "json_schema": {
        "name": "equivalence_extraction",
        "schema": {
            "type": "object",
            "properties": {
                "subjects": {
                    "type": "array",
                    "items": {
                        "type": "object",
                        "properties": {
                            "name": {"type": "string"},
                            **{f: _NULLABLE_STRING for f in (*NUMBER_FIELDS, *TEXT_FIELDS)},
                            "source_excerpt": {"type": "string"},
                        },
                        "required": ["name", *NUMBER_FIELDS, *TEXT_FIELDS, "source_excerpt"],
                        "additionalProperties": False,
                    },
                }
            },
            "required": ["subjects"],
            "additionalProperties": False,
        },
    },
}


@dataclass
class ExtractionResult:
    subjects: list[dict[str, Any]] = field(default_factory=list)
    #: Valeurs absentes du texte ou refusées par le formulaire : jamais proposées.
    rejected: list[dict[str, str]] = field(default_factory=list)
    model: str | None = None

    def to_json(self) -> dict[str, Any]:
        return {"subjects": self.subjects, "rejected": self.rejected}


def normalize(text: str) -> str:
    """Casse, espaces et formes Unicode alignées ; les mots et les chiffres sont inchangés."""
    return " ".join(unicodedata.normalize("NFKC", text).casefold().split())


def _numbers(text: str) -> Counter[Decimal]:
    return Counter(Decimal(n.replace(",", ".")) for n in _NUMBER.findall(text))


def _find_whole(text: str, source: str, token: re.Pattern[str]) -> int:
    """Position de `text` dans `source` sans couper un `token` à ses bords ; -1 sinon."""
    spans = [m.span() for m in token.finditer(source)]
    start = source.find(text)
    while start >= 0:
        edges = (start, start + len(text))
        if not any(a < edge < b for a, b in spans for edge in edges):
            return start
        start = source.find(text, start + 1)
    return -1


def _form_issue(field_name: str, value: str) -> str | None:
    """Raison pour laquelle le formulaire du candidat refuserait la valeur ; `None` sinon."""
    try:
        SubjectIn.model_validate({"name": "x", field_name: value})
    except ValidationError as exc:
        return FORM_ISSUES.get(exc.errors()[0]["type"], "out_of_range")
    return None


def verify_subject(
    raw: Any, source: str, *, continued: bool = False
) -> tuple[dict[str, Any] | None, list[dict[str, str]]]:
    """Garde seulement ce qui est écrit dans `source` (texte normalisé) et saisissable tel quel.

    L'intitulé doit figurer dans l'extrait cité, et l'extrait dans le texte ; chaque nombre doit
    figurer dans l'extrait, hors intitulé (« Algorithmique 1 » ne donne pas 1 crédit).
    `continued` : suite d'une matière déjà lue, l'intitulé peut être absent de l'extrait.
    """
    if not isinstance(raw, dict) or not isinstance(raw.get("name"), str):
        return None, [{"field": "subject", "reason": "invalid"}]
    name = " ".join(raw["name"].split())
    excerpt = normalize(str(raw.get("source_excerpt") or ""))
    key = normalize(name)
    if not key or not excerpt or _find_whole(excerpt, source, _WORD) < 0:
        return None, [{"subject": name[:200], "field": "name", "reason": "not_in_source"}]
    at = _find_whole(key, excerpt, _NUMBER)
    if at < 0 and not continued:
        return None, [{"subject": name[:200], "field": "name", "reason": "not_in_source"}]
    issue = _form_issue("name", name)
    if issue is not None:
        return None, [{"subject": name[:200], "field": "name", "reason": issue}]

    subject: dict[str, Any] = {"name": name, "source_excerpt": excerpt}
    rejected: list[dict[str, str]] = []
    available = _numbers(excerpt if at < 0 else f"{excerpt[:at]} {excerpt[at + len(key) :]}")
    for field_name in NUMBER_FIELDS:
        subject[field_name] = None
        value = raw.get(field_name)
        if value is None or not str(value).strip():
            continue
        found = _NUMBER.search(str(value))
        number = Decimal(found.group().replace(",", ".")) if found else None
        if number is None or available[number] < 1:
            reason = "not_in_source"
        else:
            # Zéros finaux retirés (« 13,50 » = 13.5) : la valeur reste exactement la même.
            text = f"{number.normalize():f}"
            reason = _form_issue(field_name, text)
            if reason is None:
                available[number] -= 1
                subject[field_name] = text
                continue
        rejected.append({"subject": name, "field": field_name, "reason": reason})
    for field_name in TEXT_FIELDS:
        value = raw.get(field_name)
        subject[field_name] = None
        if not isinstance(value, str) or not value.strip():
            continue
        text = " ".join(value.split())
        reason = _form_issue(field_name, text) if normalize(value) in source else "not_in_source"
        if reason is None:
            subject[field_name] = text
        else:
            rejected.append({"subject": name, "field": field_name, "reason": reason})
    return subject, rejected


def _same_name(raw: Any, subject: dict[str, Any]) -> bool:
    name = raw.get("name") if isinstance(raw, dict) else None
    return isinstance(name, str) and normalize(name) == normalize(subject["name"])


def merge_continuation(subject: dict[str, Any], part: dict[str, Any]) -> list[dict[str, str]]:
    """Complète une matière avec sa suite déjà vérifiée ; renvoie les valeurs écartées."""
    rejected: list[dict[str, str]] = []
    for field_name in TEXT_FIELDS:
        if part[field_name] is None:
            continue
        text = " ".join(t for t in (subject[field_name], part[field_name]) if t)
        reason = _form_issue(field_name, text)
        if reason is None:
            subject[field_name] = text
        else:
            rejected.append({"subject": subject["name"], "field": field_name, "reason": reason})
    for field_name in NUMBER_FIELDS:
        if subject[field_name] is None:
            subject[field_name] = part[field_name]
        elif part[field_name] not in (None, subject[field_name]):
            rejected.append(
                {"subject": subject["name"], "field": field_name, "reason": "already_read"}
            )
    subject["source_excerpt"] += f" […] {part['source_excerpt']}"
    return rejected


async def extract_subjects(
    settings: Settings,
    http: httpx.AsyncClient,
    pages: Sequence[str],
    document_label: str,
    *,
    spans_pages: bool = False,
) -> ExtractionResult:
    """Un appel au LLM par extrait de page ; lève `AppError` (LLM) ou `LlmOutputError`.

    `spans_pages` (descriptif) : le début d'un extrait peut être la suite de la dernière matière.
    """
    result = ExtractionResult()
    llm = llm_settings(settings)
    system = load_prompt(SYSTEM_PROMPT)
    for page in pages:
        for segment in segments(page, settings.equivalence.llm_segment_max_chars):
            current = result.subjects[-1] if spans_pages and result.subjects else None
            user = render_prompt(
                USER_PROMPT,
                {
                    "document_label": document_label,
                    "current_subject": current["name"] if current else "aucune",
                    "text": segment,
                },
            )
            answer = await chat_with_tools(
                llm,
                [{"role": "system", "content": system}, {"role": "user", "content": user}],
                http,
                response_format=RESPONSE_FORMAT,
            )
            data = json_object(answer.text or "")
            if data is None or not isinstance(data.get("subjects"), list):
                raise LlmOutputError("Réponse du LLM hors du format demandé (extraction).")
            result.model = answer.model
            source = normalize(segment)
            for index, raw in enumerate(data["subjects"]):
                continued = current is not None and index == 0 and _same_name(raw, current)
                subject, rejected = verify_subject(raw, source, continued=continued)
                result.rejected.extend(rejected)
                if subject is None:
                    continue
                if continued:
                    result.rejected.extend(merge_continuation(current, subject))
                else:
                    result.subjects.append(subject)
    return result
