"""Rapport du test (SA-80 ; contrat SA-5 « QCM »).

Tout est réservé au staff, sauf `QcmFeedbackOut` : le candidat ne reçoit ni note ni corrigé.
"""

from __future__ import annotations

import uuid
from datetime import datetime
from typing import Literal

from pydantic import BaseModel

from app.schemas.qcm_attempts import QcmOptionOut, QcmStatus

ReportState = Literal["in_preparation", "waiting_for_model", "failed", "to_validate", "validated"]
ReportLevel = Literal["solid", "satisfactory", "to_strengthen"]


class QcmReportSummary(BaseModel):
    """Ligne de la liste des rapports."""

    qcm_id: uuid.UUID
    preregistration_id: uuid.UUID
    candidate_name: str
    programme_name: str
    submitted_at: datetime | None
    state: ReportState
    #: Pourquoi le rapport n'est pas encore là.
    state_reason: str | None
    score: float | None
    level: ReportLevel | None
    validated_at: datetime | None


class CriterionResultOut(BaseModel):
    key: str
    label: str
    weight_percent: int
    earned: int
    possible: int
    percent: int | None
    #: Faux : aucune question comptée, le poids est réparti sur les autres critères.
    measured: bool


class FindingOut(BaseModel):
    """Constat du code, et sa phrase rédigée par l'IA (null si le texte a été écarté)."""

    topic: str
    reason: str
    text: str | None


class InterviewPointOut(BaseModel):
    """Point à aborder pendant l'entretien ; la question est une suggestion."""

    topic: str
    reason: str
    question: str | None


class ExpectedElementOut(BaseModel):
    label: str
    present: bool
    quote: str | None


class ReportItemOut(BaseModel):
    position: int
    question_type: Literal["choice", "open"]
    criterion_key: str
    stem: str
    options: list[QcmOptionOut]
    answer_keys: list[str] | None
    correct_keys: list[str]
    is_correct: bool | None
    answer_text: str | None
    #: Faux : réponse impossible à évaluer de façon fiable, non comptée.
    reliable: bool
    issue: str | None
    elements: list[ExpectedElementOut]


class QcmResultOut(QcmReportSummary):
    max_score: int
    overview: str | None
    criteria: list[CriterionResultOut]
    strengths: list[FindingOut]
    difficulties: list[FindingOut]
    interview_points: list[InterviewPointOut]
    items: list[ReportItemOut]
    generated_by_model: str | None
    prompt_version: str | None


class QcmFeedbackOut(BaseModel):
    qcm_id: uuid.UUID
    status: QcmStatus
    candidate_feedback: str | None
    candidate_feedback_released_at: datetime | None
