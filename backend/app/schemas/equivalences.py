"""Schémas des équivalences (SA-70 à SA-72 ; contrat SA-5 §5.8, machine à états SA-3 P4)."""

from __future__ import annotations

import uuid
from datetime import datetime
from decimal import Decimal
from typing import Annotated, Literal

from pydantic import BaseModel, ConfigDict, Field, StringConstraints

from app.schemas.preregistrations import MissingItem, ProgrammeSummary

EquivalenceStatus = Literal[
    "draft",
    "submitted",
    "incomplete",
    "analysis_in_progress",
    "analysis_ready",
    "under_review",
    "approved",
    "partially_approved",
    "rejected",
    "withdrawn",
]
#: Cibles de `POST /equivalence-requests/{id}/transitions` (les autres sont faites par le code).
TransitionTarget = Literal[
    "submitted",
    "withdrawn",
    "under_review",
    "incomplete",
    "approved",
    "partially_approved",
    "rejected",
]
LineDecision = Literal["proposed", "accepted", "modified", "rejected"]
Verdict = Literal["equivalent", "partial", "not_equivalent"]
DocType = Literal["transcript", "syllabus"]
JobState = Literal[
    "queued",
    "waiting_for_model",
    "running",
    "retry_wait",
    "succeeded",
    "skipped",
    "failed",
    "cancelled",
]
#: État du rapport (SA-72) : « à examiner », « validé », « refusé ».
ReviewState = Literal["to_review", "validated", "rejected"]

Label = Annotated[str, StringConstraints(strip_whitespace=True, min_length=1, max_length=255)]
LongText = Annotated[str, StringConstraints(strip_whitespace=True, min_length=1, max_length=8000)]
Reason = Annotated[str, StringConstraints(strip_whitespace=True, min_length=1, max_length=2000)]


class _Input(BaseModel):
    model_config = ConfigDict(extra="forbid")


# --- Demande -------------------------------------------------------------------------------------


class Origin(_Input):
    institution_name: Label
    programme_name: Label
    completed_years: int | None = Field(default=None, ge=0, le=12)


class EquivalenceCreate(_Input):
    """Corps de `POST /equivalence-requests` : création d'un **brouillon**."""

    target_programme_id: uuid.UUID
    preregistration_id: uuid.UUID | None = None
    speciality_id: uuid.UUID | None = Field(
        default=None, description="Par défaut : celle de la pré-inscription."
    )
    target_level: int | None = Field(
        default=None,
        ge=2,
        le=5,
        description="Année d'entrée visée ; par défaut celle de la pré-inscription. Les matières "
        "officielles des années antérieures sont comparées.",
    )
    origin: Origin
    transcript_document_ids: list[uuid.UUID] = Field(
        default_factory=list,
        max_length=20,
        description="Pièces déjà déposées dans une demande retirée, à reprendre ici.",
    )


class EquivalencePatch(_Input):
    """Corps de `PATCH /equivalence-requests/{id}` : seulement en `draft` ou `incomplete`."""

    origin: Origin | None = None
    transcript_document_ids: list[uuid.UUID] | None = Field(default=None, max_length=20)


class EquivalenceTransitionIn(_Input):
    target_status: TransitionTarget
    reason: Reason | None = Field(
        default=None, description="Obligatoire pour `incomplete` et `rejected`."
    )


class AnalysisState(BaseModel):
    """État d'un travail IA ; `waiting_for_model` = en file tant qu'un modèle manque."""

    job_id: uuid.UUID
    state: JobState
    reason_code: str | None = None
    reason: str | None = None
    queued_at: datetime


class CurriculumRef(BaseModel):
    id: uuid.UUID
    version_label: str
    academic_year: str


class DecisionSummary(BaseModel):
    accepted: int
    modified: int
    rejected: int
    credits_granted: Decimal


class EquivalenceOut(BaseModel):
    id: uuid.UUID
    candidate_id: uuid.UUID
    preregistration_id: uuid.UUID | None
    target_programme: ProgrammeSummary
    target_curriculum: CurriculumRef
    target_level: int
    origin: Origin
    transcript_document_ids: list[uuid.UUID]
    status: EquivalenceStatus
    subjects_confirmed_at: datetime | None
    missing: list[MissingItem] = Field(
        default_factory=list, description="Éléments à fournir avant l'envoi (brouillon, incomplet)."
    )
    analysis: AnalysisState | None = None
    status_reason: str | None = Field(description="Motif du dernier changement de statut.")
    decision_summary: DecisionSummary | None
    submitted_at: datetime | None
    decided_at: datetime | None
    created_at: datetime
    updated_at: datetime


class AnalysisAccepted(BaseModel):
    request_id: uuid.UUID
    status: EquivalenceStatus
    job_id: uuid.UUID


# --- Pièces --------------------------------------------------------------------------------------


class DocumentMetadata(_Input):
    doc_type: DocType


class ExtractedSubject(BaseModel):
    name: str
    hours: Decimal | None = None
    credits: Decimal | None = None
    grade: Decimal | None = None
    content: str | None = None
    competencies: str | None = None
    source_excerpt: str


class RejectedValue(BaseModel):
    subject: str | None = None
    field: str
    reason: str


class ExtractionOut(BaseModel):
    """Lecture automatique d'une pièce : **proposition** que le candidat corrige et confirme."""

    job: AnalysisState | None
    error_code: str | None = None
    error: str | None = None
    model: str | None = None
    prompt_version: str | None = None
    extracted_at: datetime | None = None
    subjects: list[ExtractedSubject] = Field(default_factory=list)
    rejected: list[RejectedValue] = Field(
        default_factory=list,
        description="Valeurs écartées : absentes du texte du document ou refusées par le "
        "formulaire.",
    )
    unread_pages: list[int] = Field(
        default_factory=list, description="Numéros des pages sans texte (scannées), non lues."
    )


class EquivalenceDocumentOut(BaseModel):
    id: uuid.UUID
    equivalence_request_id: uuid.UUID
    doc_type: DocType
    file_name: str
    mime_type: str
    size_bytes: int
    sha256: str
    review_status: Literal["pending", "accepted", "rejected"]
    uploaded_at: datetime
    extraction: ExtractionOut


# --- Matières du candidat ------------------------------------------------------------------------


class SubjectIn(_Input):
    name: Label
    hours: int | None = Field(default=None, ge=0, le=2000)
    credits: Decimal | None = Field(default=None, ge=0, le=60, max_digits=4, decimal_places=1)
    grade: Decimal | None = Field(default=None, ge=0, le=20, max_digits=4, decimal_places=2)
    content: LongText | None = None
    competencies: LongText | None = None
    source_document_id: uuid.UUID | None = Field(
        default=None, description="Pièce d'où vient la ligne, s'il y en a une."
    )


class SubjectsIn(_Input):
    """Liste complète des matières modifiables, relue par le candidat."""

    confirmed: Literal[True] = Field(description="Confirmation explicite du candidat.")
    subjects: list[SubjectIn] = Field(min_length=1, max_length=80)


class SubjectOut(BaseModel):
    id: uuid.UUID
    name: str
    hours: int | None
    credits: Decimal | None
    grade: Decimal | None
    content: str | None
    competencies: str | None
    source: Literal["declared", "extracted_from_document", "staff_verified"]
    source_document_id: uuid.UUID | None
    locked: bool = Field(description="Ligne déjà examinée : elle n'est plus modifiable.")


class SubjectsOut(BaseModel):
    confirmed_at: datetime | None
    subjects: list[SubjectOut]


# --- Lignes et décisions -------------------------------------------------------------------------


class OriginSubject(BaseModel):
    name: str
    hours: int | None
    credits: Decimal | None
    grade: Decimal | None
    content: str | None
    competencies: str | None


class MissingCriterion(BaseModel):
    criterion: Literal["content", "competencies", "credits", "hours"]
    side: Literal["origin", "target", "both"]


class Proposal(BaseModel):
    target_subject_id: uuid.UUID | None
    target_subject_name: str | None
    similarity: float | None
    score: float | None
    verdict: Verdict | None = Field(
        description="`null` : impossible à évaluer, voir `missing_criteria`."
    )
    scores: dict[str, float]
    missing_criteria: list[MissingCriterion]
    warnings: list[str]
    rationale: str | None
    generated_by: Literal["ai_agent"] = "ai_agent"


class LineOut(BaseModel):
    id: uuid.UUID
    origin_subject: OriginSubject
    proposal: Proposal | None = Field(description="`null` si l'analyse n'a pas abouti.")
    decision: LineDecision
    target_subject_id: uuid.UUID | None
    target_subject_name: str | None
    verdict: Verdict | None
    decided_credits: Decimal | None
    decided_by: uuid.UUID | None
    comment: str | None


class LineDecisionIn(_Input):
    decision: Literal["accepted", "modified", "rejected"]
    target_subject_id: uuid.UUID | None = Field(
        default=None, description="Obligatoire pour `modified`."
    )
    decided_credits: Decimal | None = Field(
        default=None, ge=0, le=60, max_digits=4, decimal_places=1
    )
    verdict: Literal["equivalent", "partial"] | None = Field(
        default=None,
        description="Obligatoire seulement si les crédits officiels de la matière ne sont pas "
        "renseignés ; sinon déduit des crédits.",
    )
    comment: Reason | None = Field(
        default=None, description="Motif obligatoire pour `modified` et `rejected`."
    )


# --- Rapport -------------------------------------------------------------------------------------


class OfficialSubject(BaseModel):
    id: uuid.UUID
    name: str
    semester: int
    credits: Decimal | None


class ReportDetails(BaseModel):
    """Traçabilité, réservée au staff."""

    llm_model: str
    embedding_model: str
    prompt_version: str
    total_credits: Decimal
    covered_credits: Decimal
    settings: dict[str, float]


class ReportOut(BaseModel):
    """Rapport du dernier envoi. Sans analyse (`analysis_available = false`) : examen manuel,
    la partie calculée est vide."""

    id: uuid.UUID | None = None
    request_id: uuid.UUID
    analysis_available: bool
    review_state: ReviewState | None = Field(description="`null` si la demande est retirée.")
    indicative: Literal[True] = True
    notice: str
    indicative_rate: Decimal | None = Field(
        default=None, description="En %, `null` s'il ne peut pas être calculé (`rate_reason`)."
    )
    rate_reason_code: str | None = None
    rate_reason: str | None = None
    missing_subjects: list[OfficialSubject] = Field(default_factory=list)
    unassessed_subjects: list[OfficialSubject] = Field(default_factory=list)
    decision_summary: DecisionSummary | None
    decision_note: str | None
    details: ReportDetails | None = None
    created_at: datetime | None = None
