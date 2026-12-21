"""Synthèse du test (SA-80) : le code choisit les constats, le LLM les rédige.

Le code tire des résultats les points forts, les difficultés et les points à aborder pendant
l'entretien, chacun avec un identifiant. Le LLM écrit une phrase ou une question **par
identifiant** : il ne peut ni en ajouter, ni changer la note. Un texte douteux (nombre absent des
résultats, avis sur l'admission, question personnelle) est écarté ; le constat du code reste.
"""

from __future__ import annotations

import re
from collections.abc import Sequence
from dataclasses import dataclass
from decimal import Decimal
from typing import Any

import httpx

from app.agents.llm import chat_with_tools, json_object
from app.agents.prompts import load_prompt, render_prompt
from app.agents.routing import normalize
from app.core.config import Settings
from app.services.equivalences.queue import LlmOutputError
from app.services.equivalences.rationale import grounded
from app.services.qcm_reports.analysis import UNRELIABLE_REASONS, OpenEvaluation
from app.services.qcm_reports.scoring import LEVEL_LABELS, CriterionResult, Level

PROMPT_VERSION = "qcm_report_v1"
SYSTEM_PROMPT = "qcm/report_v1_system.txt"
USER_PROMPT = "qcm/report_v1_user.txt"

MAX_FACTS = 5
MAX_WEAK_CRITERIA = 2
#: En dessous, la liste est complétée par des éléments cités par le candidat, à approfondir.
MIN_INTERVIEW_POINTS = 3
MAX_OVERVIEW_CHARS = 800
MAX_TEXT_CHARS = 300

#: Avis sur l'admission : la décision est humaine (texte normalisé).
_DECISION = re.compile(r"\b(admis\w*|admettre|admission|refus\w*|rejet\w*|recal\w*|eliminat\w*)\b")
#: Sujets personnels à ne pas aborder en entretien.
_PERSONAL = re.compile(
    r"\b(famill\w*|parents?|religi\w*|marie\w*|enceinte|enfants?|handicap\w*|salaires?|revenus?"
    r"|(ta|votre) sante|origine ethnique|opinions? politiques?)\b"
)
#: Le candidat ne reçoit ni note, ni nombre de bonnes réponses.
_GRADE = re.compile(r"\d|\b(scores?|notes?|bonnes? reponses?|pour ?cent)\b")

_TEXTS = {
    "type": "array",
    "items": {
        "type": "object",
        "properties": {"id": {"type": "string"}, "text": {"type": "string"}},
        "required": ["id", "text"],
        "additionalProperties": False,
    },
}
_FIELDS = {
    "overview": {"type": "string"},
    "strengths": _TEXTS,
    "difficulties": _TEXTS,
    "interview_questions": _TEXTS,
    "candidate_feedback": {"type": "string"},
}
RESPONSE_FORMAT: dict[str, Any] = {
    "type": "json_schema",
    "json_schema": {
        "name": "qcm_report",
        "schema": {
            "type": "object",
            "properties": _FIELDS,
            "required": list(_FIELDS),
            "additionalProperties": False,
        },
    },
}


@dataclass(frozen=True)
class Fact:
    """Constat établi par le code. `context` aide le LLM à rédiger, sans être affiché."""

    id: str
    topic: str
    reason: str
    context: str = ""


@dataclass(frozen=True)
class QuestionFacts:
    """Ce que la synthèse utilise d'une question."""

    position: int
    criterion_key: str
    stem: str
    missed: bool = False
    evaluation: OpenEvaluation | None = None


@dataclass(frozen=True)
class Findings:
    strengths: list[Fact]
    difficulties: list[Fact]
    interview_points: list[Fact]


def _points(result: CriterionResult) -> str:
    return f"{result.earned} point{'s' if result.earned > 1 else ''} sur {result.possible}"


def find(
    results: Sequence[CriterionResult],
    questions: Sequence[QuestionFacts],
    *,
    solid_min: float,
    satisfactory_min: float,
) -> Findings:
    """Constats tirés des résultats ; aucune faiblesse n'est ajoutée si le test n'en montre pas."""
    measured = sorted((r for r in results if r.measured), key=lambda r: (r.ratio, -r.weight))
    missed: dict[str, str] = {}
    for result in measured:
        stems = [q.stem for q in questions if q.missed and q.criterion_key == result.key]
        if stems:
            missed[result.key] = "Questions manquées : " + " / ".join(stems)
    strong = [r for r in reversed(measured) if (r.percent or 0) >= solid_min]
    weak = [r for r in measured if (r.percent or 0) < satisfactory_min]
    below_solid = [r for r in measured if (r.percent or 0) < solid_min]

    present, absent, unreliable = [], [], []
    for question in questions:
        evaluation = question.evaluation
        if evaluation is None:
            continue
        where = f"question {question.position}"
        if evaluation.issue is not None:
            reason = f"Réponse à la {where} non évaluée. {UNRELIABLE_REASONS[evaluation.issue]}"
            unreliable.append((question.stem, reason, ""))
            continue
        for element in evaluation.elements:
            if element.present:
                present.append((element.label, f"Cité à la {where} : « {element.quote} »", ""))
            else:
                absent.append((element.label, f"Absent de la réponse à la {where}", question.stem))

    def criteria(rows: Sequence[CriterionResult]) -> list[tuple[str, str, str]]:
        return [(r.label, _points(r), missed.get(r.key, "")) for r in rows]

    def facts(prefix: str, rows: Sequence[tuple[str, str, str]]) -> list[Fact]:
        return [Fact(f"{prefix}{n}", *row) for n, row in enumerate(rows[:MAX_FACTS], start=1)]

    points = [*criteria(below_solid[:MAX_WEAK_CRITERIA]), *unreliable, *absent]
    if len(points) < MIN_INTERVIEW_POINTS:
        points += present[: MIN_INTERVIEW_POINTS - len(points)]
    return Findings(
        strengths=facts("F", [*criteria(strong), *present]),
        difficulties=facts("D", [*criteria(weak), *absent]),
        interview_points=facts("E", points),
    )


def _list(facts: Sequence[Fact]) -> str:
    lines = [
        f"- {f.id} | {f.topic} | {f.reason}" + (f" | {f.context}" if f.context else "")
        for f in facts
    ]
    return "\n".join(lines) or "aucun"


def _clean(value: Any, source: str, limit: int, *forbidden: re.Pattern[str]) -> str | None:
    """Texte du LLM contrôlé, ou `None` : trop long, nombre inventé ou sujet interdit."""
    if not isinstance(value, str):
        return None
    text = " ".join(value.split())
    if not text or len(text) > limit or not grounded(text, source):
        return None
    norm = normalize(text)
    return None if any(p.search(norm) for p in (_DECISION, *forbidden)) else text


def _by_id(rows: Any) -> dict[str, Any]:
    if not isinstance(rows, list):
        return {}
    return {r["id"]: r.get("text") for r in rows if isinstance(r, dict) and "id" in r}


@dataclass(frozen=True)
class Synthesis:
    overview: str | None
    strengths: list[dict[str, Any]]
    difficulties: list[dict[str, Any]]
    interview_points: list[dict[str, Any]]
    candidate_feedback: str | None
    model: str


async def write(
    settings: Settings,
    http: httpx.AsyncClient,
    *,
    programme: str,
    score: Decimal,
    level: Level,
    results: Sequence[CriterionResult],
    findings: Findings,
) -> Synthesis:
    source = render_prompt(
        USER_PROMPT,
        {
            "programme": programme,
            "score": f"{score.normalize():f}",
            "level": LEVEL_LABELS[level],
            "criteria": "\n".join(
                f"- {r.label} (poids {r.weight} %) : "
                + (_points(r) if r.measured else "non mesuré")
                for r in results
            ),
            "strengths": _list(findings.strengths),
            "difficulties": _list(findings.difficulties),
            "interview_points": _list(findings.interview_points),
        },
    )
    answer = await chat_with_tools(
        settings,
        [
            {"role": "system", "content": load_prompt(SYSTEM_PROMPT)},
            {"role": "user", "content": source},
        ],
        http,
        response_format=RESPONSE_FORMAT,
    )
    data = json_object(answer.text or "")
    if data is None or not set(_FIELDS) <= set(data):
        raise LlmOutputError("Réponse du LLM hors du format demandé (synthèse du test).")

    def texts(facts: Sequence[Fact], name: str, key: str, *forbidden: re.Pattern[str]) -> list:
        written = _by_id(data[name])
        return [
            {
                "topic": f.topic,
                "reason": f.reason,
                key: _clean(written.get(f.id), source, MAX_TEXT_CHARS, *forbidden),
            }
            for f in facts
        ]

    return Synthesis(
        overview=_clean(data["overview"], source, MAX_OVERVIEW_CHARS),
        strengths=texts(findings.strengths, "strengths", "text"),
        difficulties=texts(findings.difficulties, "difficulties", "text"),
        interview_points=texts(
            findings.interview_points, "interview_questions", "question", _PERSONAL
        ),
        candidate_feedback=_clean(data["candidate_feedback"], source, MAX_OVERVIEW_CHARS, _GRADE),
        model=answer.model,
    )
