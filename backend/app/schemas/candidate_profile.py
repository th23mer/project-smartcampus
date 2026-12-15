"""Schémas du profil candidat déclaré (SA-74 ; SA-13 §4.C, SA-5 §5.5).

Le candidat (ou l'agent, en son nom, SA-76) déclare son type, ses informations de base, son
bac et ses années d'études supérieures. Ces données pré-remplissent la pré-inscription et
servent au contrôle de complétude et au calcul d'éligibilité (code déterministe).
"""

from __future__ import annotations

import uuid
from datetime import date, datetime
from typing import Literal

from pydantic import BaseModel, ConfigDict, Field

from app.schemas.admission import BacSection, BacSubjectKey, Grade

CandidateType = Literal["new_bachelor", "transfer", "other"]


class BacIn(BaseModel):
    """Baccalauréat déclaré (clés françaises, C1)."""

    model_config = ConfigDict(extra="forbid")

    section: BacSection
    year: int = Field(ge=1990, le=2100, examples=[2026])
    average: Grade | None = Field(default=None, description="Moyenne générale /20.")
    subject_grades: dict[BacSubjectKey, Grade] = Field(
        default_factory=dict, description='Notes par matière, ex. {"mathematiques": "15.5"}.'
    )


class UniversityYearIn(BaseModel):
    """Année d'études supérieures déclarée (candidat en transfert)."""

    model_config = ConfigDict(extra="forbid")

    year: int = Field(ge=1990, le=2100, examples=[2025])
    institution_name: str = Field(min_length=1, max_length=200)
    diploma_label: str | None = Field(default=None, max_length=200)
    average: Grade | None = None


class CandidateProfileIn(BaseModel):
    """Corps de `PUT /candidates/me/profile` : remplace les données **déclarées**.

    Les relevés vérifiés par le staff ou extraits d'un document ne sont pas touchés.
    """

    model_config = ConfigDict(extra="forbid")

    candidate_type: CandidateType
    birth_date: date | None = None
    city: str | None = Field(default=None, max_length=120)
    goals: str | None = Field(default=None, max_length=2000)
    interests: list[str] = Field(default_factory=list, max_length=20)
    bac: BacIn | None = None
    university_years: list[UniversityYearIn] = Field(default_factory=list, max_length=10)


class AcademicRecordOut(BaseModel):
    id: uuid.UUID
    record_type: Literal["bac", "university_year", "other_diploma"]
    bac_section: str | None
    year: int
    institution_name: str | None
    diploma_label: str | None
    overall_average: str | None = Field(description="Moyenne /20 (chaîne décimale).")
    subject_grades: dict[str, str] = Field(default_factory=dict)
    source: Literal["declared", "extracted_from_document", "staff_verified"]


class CandidateProfileOut(BaseModel):
    id: uuid.UUID
    user_id: uuid.UUID
    candidate_type: CandidateType
    birth_date: date | None
    city: str | None
    goals: str | None
    interests: list[str]
    profile_status: Literal["ai_draft", "confirmed"]
    confirmed_at: datetime | None
    academic_records: list[AcademicRecordOut]
    updated_at: datetime
