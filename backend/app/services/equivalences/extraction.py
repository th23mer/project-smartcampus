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

from app.agents.llm import chat_with_tools, json_object
from app.agents.prompts import load_prompt, render_prompt
from app.core.config import Settings
from app.services.equivalences.pdf_text import segments
from app.services.equivalences.queue import LlmOutputError

PROMPT_VERSION = "equivalence_extraction_v1"
SYSTEM_PROMPT = "equivalence/extraction_v1_system.txt"
USER_PROMPT = "equivalence/extraction_v1_user.txt"

NUMBER_FIELDS = ("hours", "credits", "grade")
TEXT_FIELDS = ("content", "competencies")
#: Plus grande valeur acceptée par champ (bornes des colonnes et note sur 20).
MAX_VALUES = {"hours": Decimal(2000), "credits": Decimal(60), "grade": Decimal(20)}

_NUMBER = re.compile(r"\d+(?:[.,]\d+)?")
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
    #: Valeurs du LLM absentes du texte source : jamais proposées comme des données.
    rejected: list[dict[str, str]] = field(default_factory=list)
    model: str | None = None

    def to_json(self) -> dict[str, Any]:
        return {"subjects": self.subjects, "rejected": self.rejected}


def normalize(text: str) -> str:
    """Casse, espaces et formes Unicode alignées ; les mots et les chiffres sont inchangés."""
    return " ".join(unicodedata.normalize("NFKC", text).casefold().split())


def _numbers(text: str) -> Counter[Decimal]:
    return Counter(Decimal(n.replace(",", ".")) for n in _NUMBER.findall(text))


def verify_subject(raw: Any, source: str) -> tuple[dict[str, Any] | None, list[dict[str, str]]]:
    """Garde seulement ce qui est écrit dans `source` (texte normalisé).

    L'intitulé doit figurer dans l'extrait cité, et l'extrait dans le texte ; chaque nombre doit
    figurer dans l'extrait, hors intitulé (« Algorithmique 1 » ne donne pas 1 crédit).
    """
    if not isinstance(raw, dict) or not isinstance(raw.get("name"), str):
        return None, [{"field": "subject", "reason": "invalid"}]
    name = " ".join(raw["name"].split())
    excerpt = normalize(str(raw.get("source_excerpt") or ""))
    key = normalize(name)
    if not key or not excerpt or excerpt not in source or key not in excerpt:
        return None, [{"subject": name[:200], "field": "name", "reason": "not_in_source"}]

    subject: dict[str, Any] = {"name": name, "source_excerpt": excerpt}
    rejected: list[dict[str, str]] = []
    available = _numbers(excerpt.replace(key, " ", 1))
    for field_name in NUMBER_FIELDS:
        subject[field_name] = None
        value = raw.get(field_name)
        if value is None or not str(value).strip():
            continue
        found = _NUMBER.search(str(value))
        number = Decimal(found.group().replace(",", ".")) if found else None
        if number is None or available[number] < 1:
            reason = "not_in_source"
        elif number > MAX_VALUES[field_name] or (
            field_name == "hours" and number != number.to_integral_value()
        ):
            reason = "out_of_range"
        else:
            available[number] -= 1
            subject[field_name] = str(number)
            continue
        rejected.append({"subject": name, "field": field_name, "reason": reason})
    for field_name in TEXT_FIELDS:
        value = raw.get(field_name)
        subject[field_name] = None
        if not isinstance(value, str) or not value.strip():
            continue
        if normalize(value) in source:
            subject[field_name] = " ".join(value.split())
        else:
            rejected.append({"subject": name, "field": field_name, "reason": "not_in_source"})
    return subject, rejected


async def extract_subjects(
    settings: Settings, http: httpx.AsyncClient, pages: Sequence[str], document_label: str
) -> ExtractionResult:
    """Un appel au LLM par extrait de page ; lève `AppError` (LLM) ou `LlmOutputError`."""
    result = ExtractionResult()
    system = load_prompt(SYSTEM_PROMPT)
    for page in pages:
        for segment in segments(page, settings.equivalence.llm_segment_max_chars):
            user = render_prompt(USER_PROMPT, {"document_label": document_label, "text": segment})
            answer = await chat_with_tools(
                settings,
                [{"role": "system", "content": system}, {"role": "user", "content": user}],
                http,
                response_format=RESPONSE_FORMAT,
            )
            data = json_object(answer.text or "")
            if data is None or not isinstance(data.get("subjects"), list):
                raise LlmOutputError("Réponse du LLM hors du format demandé (extraction).")
            result.model = answer.model
            source = normalize(segment)
            for raw in data["subjects"]:
                subject, rejected = verify_subject(raw, source)
                if subject is not None:
                    result.subjects.append(subject)
                result.rejected.extend(rejected)
    return result
