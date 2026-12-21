"""Schémas des pré-inscriptions (SA-74 ; contrat SA-5 §5.6, machine à états SA-3 P3)."""

from __future__ import annotations

import uuid
from datetime import datetime
from typing import Literal

from pydantic import BaseModel, ConfigDict, Field

from app.schemas.admission import EligibilityResult
from app.schemas.catalogue_common import AcademicYear

PreregistrationStatus = Literal[
    "draft",
    "submitted",
    "incomplete",
    "under_review",
    "interview_stage",
    "decision_pending",
    "waitlisted",
    "admitted",
    "enrolled",
    "rejected",
    "withdrawn",
    "abandoned",
]

#: Cibles accessibles par `POST /preregistrations/{id}/transitions` dans SA-74.
#: `submitted` déclenche aussitôt le contrôle de complétude (→ under_review ou incomplete).
TransitionTarget = Literal["submitted", "withdrawn", "incomplete", "rejected"]


class ConsentsIn(BaseModel):
    model_config = ConfigDict(extra="forbid")

    data_processing: bool = Field(description="Obligatoire (true), sinon 422 CONSENT_REQUIRED.")
    contact_by_email: bool | None = Field(default=None, description="Facultatif.")


class ConsentsPatch(BaseModel):
    model_config = ConfigDict(extra="forbid")

    contact_by_email: bool


class PreregistrationCreate(BaseModel):
    """Corps de `POST /preregistrations` : création d'un **brouillon**."""

    model_config = ConfigDict(extra="forbid")

    programme_id: uuid.UUID
    speciality_id: uuid.UUID | None = None
    academic_year: AcademicYear | None = Field(
        default=None, description="Obligatoire (D-J) ; sinon 422 ACADEMIC_YEAR_REQUIRED."
    )
    entry_level: int = Field(default=1, ge=1, le=5, description="Année d'entrée (1 à 5).")
    recommendation_item_id: uuid.UUID | None = Field(
        default=None, description="Parcours choisi dans une recommandation du candidat."
    )
    consents: ConsentsIn


class PreregistrationPatch(BaseModel):
    """Corps de `PATCH /preregistrations/{id}` : seulement en `draft` ou `incomplete`."""

    model_config = ConfigDict(extra="forbid")

    speciality_id: uuid.UUID | None = None
    academic_year: AcademicYear | None = None
    entry_level: int | None = Field(default=None, ge=1, le=5)
    recommendation_item_id: uuid.UUID | None = None
    consents: ConsentsPatch | None = None


class TransitionIn(BaseModel):
    model_config = ConfigDict(extra="forbid")

    target_status: TransitionTarget
    reason: str | None = Field(
        default=None,
        max_length=2000,
        description="Obligatoire pour `incomplete` (demande de complément) et `rejected`.",
    )


class ProgrammeSummary(BaseModel):
    id: uuid.UUID
    code: str
    name: str
    institution: str = Field(description="Code de l'institution (IIT, ISB…).")
    level: str = Field(description="Type de formation (licence, prepa, ingenieur…).")


class MissingItem(BaseModel):
    """Élément manquant relevé par le contrôle de complétude (code déterministe)."""

    field: str = Field(examples=["profile.bac.average"])
    message: str


#: Pièces déposables, mêmes valeurs que `candidate_attachment.attachment_type`.
PreregistrationDocType = Literal["bac_transcript", "diploma", "grade_transcript"]


class PreregistrationDocumentMetadata(BaseModel):
    model_config = ConfigDict(extra="forbid")

    doc_type: PreregistrationDocType


class RequiredDocument(BaseModel):
    doc_type: PreregistrationDocType
    label: str
    deposited: bool


class PreregistrationDocumentOut(BaseModel):
    id: uuid.UUID
    doc_type: PreregistrationDocType
    file_name: str
    size_bytes: int
    review_status: Literal["pending", "accepted", "rejected"]
    rejection_reason: str | None
    uploaded_at: datetime
    removable: bool = Field(description="Le candidat peut encore retirer cette pièce.")


class PreregistrationDocumentsOut(BaseModel):
    """Pièces exigées (règle du code, selon le profil) et pièces déposées par le candidat."""

    required: list[RequiredDocument]
    items: list[PreregistrationDocumentOut]


class Completeness(BaseModel):
    complete: bool
    missing: list[MissingItem]


class Consents(BaseModel):
    data_processing: bool
    contact_by_email: bool | None


class TransitionOut(BaseModel):
    from_status: str | None
    to_status: str
    actor_type: Literal["visitor", "candidate", "staff", "ai_agent", "system"]
    actor_id: uuid.UUID | None
    reason: str | None
    requires_human: bool
    metadata: dict = Field(default_factory=dict)
    occurred_at: datetime


class PreregistrationOut(BaseModel):
    id: uuid.UUID
    candidate_id: uuid.UUID = Field(description="Profil candidat (`candidate_profile.id`).")
    programme: ProgrammeSummary
    speciality_id: uuid.UUID | None
    academic_year: str
    entry_level: int
    status: PreregistrationStatus
    recommendation_item_id: uuid.UUID | None
    consents: Consents
    eligibility: EligibilityResult | None = Field(
        default=None,
        description="Éligibilité indicative calculée par le code (fiche seulement, pas la liste).",
    )
    completeness: Completeness | None = Field(
        default=None,
        description="Contrôle de complétude en direct (brouillon / incomplet, fiche seulement).",
    )
    decision_note: str | None
    submitted_at: datetime | None
    created_at: datetime
    updated_at: datetime
    last_transition: TransitionOut | None = None
