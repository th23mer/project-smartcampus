"""Outil d'agent `recommend_orientation` (SA-66) : enveloppe du service d'orientation.

Le LLM transmet seulement ce que le candidat a **dit** (domaine, objectif, année). Le diplôme, les
notes et les années d'études viennent du dossier enregistré : ils ne figurent pas dans le schéma
d'entrée, donc le LLM ne peut pas les fournir. La réponse est une version courte du résultat du
service, pour tenir dans le message renvoyé au LLM.
"""

from __future__ import annotations

import json
from datetime import date
from typing import Any

from pydantic import BaseModel, ConfigDict, Field
from sqlalchemy.ext.asyncio import AsyncSession

from app.core.security import CurrentUser
from app.schemas.catalogue_common import AcademicYear, SourceRef
from app.schemas.orientation import OrientationResult, ProgrammeAssessment, SetAsideProgramme
from app.services import orientation as svc

DESCRIPTION = (
    "Compare le dossier du candidat connecté (diplôme, notes, années d'études) aux formations "
    "publiées d'un domaine et renvoie les formations recommandées avec raisons, critères, frais et "
    "sources, ou la question à poser s'il manque une information. Résultat indicatif."
)
#: Formations écartées citées au plus (le nombre total est toujours donné).
MAX_SET_ASIDE = 3


class RecommendOrientationInput(BaseModel):
    """Entrée de `recommend_orientation`."""

    model_config = ConfigDict(extra="forbid")

    domain_keywords: list[str] = Field(
        default_factory=list,
        max_length=8,
        description=(
            "Domaines cités par le candidat, traduits en mots-clés français de catalogue, un "
            "domaine par élément (ex. « génie logiciel », « gestion »). Vide s'il n'en a cité "
            "aucun : ses intérêts déclarés sont alors utilisés."
        ),
    )
    goal: str | None = Field(
        default=None,
        max_length=500,
        description="Objectif exprimé par le candidat dans la conversation ; null sinon.",
    )
    academic_year: AcademicYear | None = Field(
        default=None, description="Année universitaire donnée par le candidat ; null sinon."
    )


def _source(source: SourceRef) -> dict[str, Any]:
    return {
        "entity_type": source.entity_type,
        "entity_id": str(source.entity_id),
        "published_at": source.published_at.date().isoformat() if source.published_at else None,
    }


def _name(item: ProgrammeAssessment | SetAsideProgramme) -> str:
    speciality = f" — {item.speciality.name}" if item.speciality else ""
    return f"{item.programme.name}{speciality} ({item.programme.institution})"


def _recommendation(item: ProgrammeAssessment) -> dict[str, Any]:
    admission = next(c.source for c in item.criteria if c.computed_by == "tool:check_eligibility")
    return {
        "programme": _name(item),
        "programme_code": item.programme.code,
        "entry_level": item.entry_level,
        "compatibility_level": item.compatibility_level,
        "reasons": item.reasons,
        # Le domaine est déjà dans les raisons.
        "criteria": [
            f"[{c.assessment}] {c.explanation}" for c in item.criteria if c.criterion != "domain"
        ],
        "missing_information": item.missing_information,
        "next_steps": item.next_steps,
        "career_outcomes": item.career_outcomes,
        "fees": [
            {
                "student_category": f.student_category,
                "study_year": f.study_year,
                "annual_total": f"{f.annual_total.amount} {f.annual_total.currency}",
                "source": _source(f.source),
            }
            for f in item.fees.schedules
        ],
        "fees_notice": item.fees.notice,
        "sources": [_source(item.source), _source(admission)],
    }


def compact(result: OrientationResult, max_chars: int) -> dict[str, Any]:
    """Version pour le LLM. Trop longue, elle perd des formations **entières** (les dernières) et le
    dit dans `not_shown_count` ; la dernière garde tout sauf ses débouchés. Jamais de critère ou
    de montant coupé au milieu."""
    data: dict[str, Any] = {
        "status": result.status,
        "academic_year": result.academic_year,
        "goal": result.goal,
        "missing": [m.model_dump() for m in result.missing],
        "next_question": result.next_question,
        "recommendations": [_recommendation(r) for r in result.recommendations],
        "not_shown_count": result.other_eligible_count,
        "set_aside": [
            {"programme": _name(s), "reasons": s.reasons} for s in result.set_aside[:MAX_SET_ASIDE]
        ],
        "set_aside_count": len(result.set_aside),
        "disclaimer": result.disclaimer,
    }

    def too_long() -> bool:
        return len(json.dumps({"ok": True, "data": data}, ensure_ascii=False)) > max_chars

    while too_long() and data["set_aside"]:
        data["set_aside"].pop()
    while too_long() and len(data["recommendations"]) > 1:
        data["recommendations"].pop()
        data["not_shown_count"] += 1
    if too_long() and data["recommendations"]:
        data["recommendations"][0] |= {"career_outcomes": None, "career_outcomes_not_shown": True}
    return data


async def recommend_orientation(
    session: AsyncSession,
    params: RecommendOrientationInput,
    *,
    user: CurrentUser,
    as_of: date,
    max_results: int,
    max_chars: int,
    with_fees: bool = True,
) -> dict[str, Any]:
    result = await svc.recommend(
        session,
        user,
        academic_year=params.academic_year,
        as_of=as_of,
        max_results=max_results,
        domain_keywords=params.domain_keywords,
        goal=params.goal,
        with_fees=with_fees,
    )
    return compact(result, max_chars)
