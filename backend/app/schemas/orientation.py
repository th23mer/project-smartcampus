"""Schémas de la recommandation d'orientation (SA-66).

Résultat **calculé à la demande** et indicatif : il n'est pas enregistré et n'a pas de statut. Les
recommandations validées par un responsable (SA-5 `/candidates/me/recommendations`, SA-3 P2) sont
une autre ressource. Les critères reprennent la forme de SA-5 (`assessment`, `computed_by`,
`source`).
"""

from __future__ import annotations

from datetime import date
from typing import Any, Literal

from pydantic import BaseModel, Field

from app.schemas.catalogue_common import Money, SourceRef
from app.schemas.programmes import ProgrammeRef, SpecialityRef

OrientationStatus = Literal[
    "incomplete", "no_official_data", "no_match", "no_recommendation", "ready"
]
Origin = Literal["profile", "conversation"]


class MissingInformation(BaseModel):
    """Information absente : le code choisit la question, jamais une valeur par défaut."""

    field: Literal[
        "diploma",
        "bac_average",
        "education_level",
        "higher_diploma",
        "domain",
        "goal",
        "academic_year",
    ]
    question: str
    provide_via: Literal["profile", "answer"] = Field(
        description="`profile` : à enregistrer dans le dossier ; `answer` : simple réponse."
    )
    choices: list[str] = Field(default_factory=list)


class AcademicSituation(BaseModel):
    """Situation lue dans le dossier du candidat."""

    bac_section: str | None
    bac_average: str | None
    highest_diploma: str | None = Field(
        description="null si le dossier ne permet pas de l'établir (à vérifier)."
    )
    higher_education_years: int
    max_entry_level: int | None = Field(
        description="Année d'entrée la plus haute possible ; null si non déductible."
    )


class OrientationCriterion(BaseModel):
    criterion: str
    label: str
    assessment: Literal["met", "not_met", "unknown"]
    expected: Any = None
    actual: Any = None
    explanation: str
    computed_by: str = Field(examples=["tool:check_eligibility"])
    source: SourceRef


class OfficialFee(BaseModel):
    speciality_id: str | None
    study_year: int | None = Field(description="null = toutes les années.")
    student_category: str
    registration_fee: Money
    tuition_fee: Money
    other_fees: Money
    annual_total: Money
    source: SourceRef


class OrientationFees(BaseModel):
    published: bool
    notice: str | None
    schedules: list[OfficialFee]


class ProgrammeAssessment(BaseModel):
    """Formation comparée au profil, critère par critère."""

    programme: ProgrammeRef
    speciality: SpecialityRef | None = Field(
        description="Renseignée quand la condition publiée est propre à une spécialité."
    )
    matched_specialities: list[SpecialityRef]
    matched_keywords: list[str]
    entry_level: int
    applicant_category: str
    compatibility_level: Literal["high", "medium"] = Field(
        description=(
            "high : tous les critères comparés par le code sont satisfaits ; medium : certains à "
            "vérifier. Le texte officiel de la condition est dans `reasons`."
        )
    )
    reasons: list[str]
    criteria: list[OrientationCriterion]
    missing_information: list[str]
    next_steps: list[str]
    career_outcomes: str | None
    fees: OrientationFees
    source: SourceRef


class SetAsideProgramme(BaseModel):
    """Formation du domaine qui n'est pas recommandée, avec la raison."""

    programme: ProgrammeRef
    speciality: SpecialityRef | None
    reason_code: Literal["criteria_not_met", "other_applicants_only", "conditions_not_published"]
    reasons: list[str]
    source: SourceRef


class OrientationResult(BaseModel):
    status: OrientationStatus
    indicative: Literal[True] = True
    computed_by: Literal["code"] = "code"
    as_of: date
    academic_year: str | None
    situation: AcademicSituation | None
    domain_keywords: list[str]
    domain_origin: Origin | None
    goal: str | None
    goal_origin: Origin | None
    missing: list[MissingInformation]
    next_question: str | None
    recommendations: list[ProgrammeAssessment]
    other_eligible_count: int = Field(
        description="Autres formations compatibles, au-delà du nombre maximal affiché."
    )
    set_aside: list[SetAsideProgramme]
    disclaimer: str
