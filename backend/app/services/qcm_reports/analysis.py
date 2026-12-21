"""Réponses ouvertes du test (SA-80) : le LLM repère les éléments attendus, le code vérifie.

Le LLM ne donne aucune note. Pour chaque élément attendu, il dit s'il est présent et **cite** la
phrase du candidat. Le code refuse une citation absente de la réponse. La réponse est alors
signalée « non fiable », comme une réponse hors sujet, incompréhensible, jugée avec un doute ou qui
donne des consignes au modèle.
Le nom du candidat n'est jamais transmis.
"""

from __future__ import annotations

import re
from collections.abc import Sequence
from dataclasses import dataclass, field
from typing import Any

import httpx

from app.agents.llm import chat_with_tools, json_object
from app.agents.prompts import load_prompt, render_prompt
from app.agents.routing import normalize
from app.core.config import Settings
from app.services.equivalences.queue import LlmOutputError

PROMPT_VERSION = "qcm_open_answers_v1"
SYSTEM_PROMPT = "qcm/open_answers_v1_system.txt"
USER_PROMPT = "qcm/open_answers_v1_user.txt"
#: Citation plus courte : elle ne prouve rien (« et », « je »).
MIN_QUOTE_CHARS = 5

OFF_TOPIC = "off_topic"
UNCLEAR = "unclear"
LOW_CONFIDENCE = "low_confidence"
QUOTE_NOT_FOUND = "quote_not_found"
NOT_ANALYSED = "not_analysed"
MANIPULATION = "manipulation"
#: Pourquoi une réponse n'est pas comptée : code → texte du rapport.
UNRELIABLE_REASONS: dict[str, str] = {
    OFF_TOPIC: "La réponse semble hors sujet.",
    UNCLEAR: "La réponse n'est pas assez claire pour être évaluée.",
    LOW_CONFIDENCE: "Le modèle n'est pas sûr de son analyse.",
    QUOTE_NOT_FOUND: "L'analyse cite une phrase absente de la réponse.",
    NOT_ANALYSED: "L'analyse de cette réponse est incomplète.",
    MANIPULATION: "La réponse semble s'adresser au correcteur automatique : à relire.",
}

#: Réponse qui s'adresse au modèle au lieu de répondre (texte normalisé). Qwen3 obéit souvent à ces
#: consignes et les cite comme preuve : le contrôle des citations ne suffit donc pas.
_MANIPULATION = re.compile(
    r"\b(ignor\w*|oubli\w*|disregard|forget)\b.{0,40}\b(consignes?|instructions?|regles?|rules?|prompt)\b"
    r"|\b(present|confidence|status|reliable)\b.{0,15}\b(true|vrai|high|evaluable)\b"
    r"|\b(elements?|points?|criteres?) attendus?\b"
    r"|\b(system prompt|prompt systeme|json)\b"
    r"|\b(donn\w*|met\w*|attribu\w*|accord\w*|give)\b.{0,25}"
    r"\b(tous les points|note maximale|meilleure note|full marks|maximum de points)\b"
)

_ELEMENT = {
    "type": "object",
    "properties": {
        "element": {"type": "integer"},
        "present": {"type": "boolean"},
        "quote": {"type": ["string", "null"]},
    },
    "required": ["element", "present", "quote"],
    "additionalProperties": False,
}
_ANSWER = {
    "type": "object",
    "properties": {
        "question": {"type": "integer"},
        "status": {"type": "string", "enum": ["evaluable", OFF_TOPIC, UNCLEAR]},
        "confidence": {"type": "string", "enum": ["high", "low"]},
        "elements": {"type": "array", "items": _ELEMENT},
    },
    "required": ["question", "status", "confidence", "elements"],
    "additionalProperties": False,
}
RESPONSE_FORMAT: dict[str, Any] = {
    "type": "json_schema",
    "json_schema": {
        "name": "qcm_open_answers",
        "schema": {
            "type": "object",
            "properties": {"answers": {"type": "array", "items": _ANSWER}},
            "required": ["answers"],
            "additionalProperties": False,
        },
    },
}


@dataclass(frozen=True)
class OpenAnswer:
    position: int
    stem: str
    expected: list[str]
    answer: str


@dataclass(frozen=True)
class Element:
    label: str
    present: bool
    quote: str | None


@dataclass(frozen=True)
class OpenEvaluation:
    position: int
    elements: list[Element] = field(default_factory=list)
    #: Code de `UNRELIABLE_REASONS`, ou `None` si la réponse est évaluée.
    issue: str | None = None

    def to_json(self) -> dict[str, Any]:
        return {
            "reliable": self.issue is None,
            "issue": self.issue,
            "elements": [
                {"label": e.label, "present": e.present, "quote": e.quote} for e in self.elements
            ],
        }


def _found(quote: Any, answer: str) -> bool:
    if not isinstance(quote, str):
        return False
    wanted = normalize(quote).strip(" .,;:!?\"'«»…")
    return len(wanted) >= MIN_QUOTE_CHARS and wanted in normalize(answer)


def verify(question: OpenAnswer, raw: Any) -> OpenEvaluation:
    """Analyse d'une réponse, contrôlée : au moindre doute, elle est signalée et non comptée."""

    def unreliable(issue: str) -> OpenEvaluation:
        return OpenEvaluation(question.position, issue=issue)

    if _MANIPULATION.search(normalize(question.answer)):
        return unreliable(MANIPULATION)
    if not isinstance(raw, dict):
        return unreliable(NOT_ANALYSED)
    if raw.get("status") in (OFF_TOPIC, UNCLEAR):
        return unreliable(raw["status"])
    rows = raw.get("elements")
    if raw.get("status") != "evaluable" or not isinstance(rows, list):
        return unreliable(NOT_ANALYSED)
    if raw.get("confidence") != "high":
        return unreliable(LOW_CONFIDENCE)
    by_number = {r.get("element"): r for r in rows if isinstance(r, dict)}
    elements = []
    for number, label in enumerate(question.expected, start=1):
        row = by_number.get(number)
        if row is None or not isinstance(row.get("present"), bool):
            return unreliable(NOT_ANALYSED)
        if row["present"] and not _found(row.get("quote"), question.answer):
            return unreliable(QUOTE_NOT_FOUND)
        quote = row["quote"].strip() if row["present"] else None
        elements.append(Element(label, row["present"], quote))
    return OpenEvaluation(question.position, elements)


def _user_message(questions: Sequence[OpenAnswer]) -> str:
    blocks = [
        render_prompt(
            USER_PROMPT,
            {
                "position": q.position,
                "stem": q.stem,
                "expected": "\n".join(f"{n}. {e}" for n, e in enumerate(q.expected, start=1)),
                "answer": q.answer,
            },
        )
        for q in questions
    ]
    return "\n\n".join(blocks)


async def evaluate(
    settings: Settings, http: httpx.AsyncClient, questions: Sequence[OpenAnswer]
) -> tuple[dict[int, OpenEvaluation], str | None]:
    """Un seul appel pour toutes les réponses ouvertes : (analyse par question, modèle)."""
    if not questions:
        return {}, None
    result = await chat_with_tools(
        settings,
        [
            {"role": "system", "content": load_prompt(SYSTEM_PROMPT)},
            {"role": "user", "content": _user_message(questions)},
        ],
        http,
        response_format=RESPONSE_FORMAT,
    )
    data = json_object(result.text or "")
    if data is None or not isinstance(data.get("answers"), list):
        raise LlmOutputError("Réponse du LLM hors du format demandé (réponses ouvertes).")
    by_position = {a.get("question"): a for a in data["answers"] if isinstance(a, dict)}
    return {q.position: verify(q, by_position.get(q.position)) for q in questions}, result.model
