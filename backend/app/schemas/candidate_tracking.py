"""Schémas du tableau de suivi des candidats, réservé au staff (SA-97)."""

from __future__ import annotations

import uuid
from datetime import datetime
from typing import Literal

from pydantic import BaseModel, Field

from app.core.pagination import Page
from app.schemas.appointments import AppointmentMode, AppointmentStatus, AppointmentType
from app.schemas.candidate_profile import CandidateProfileOut
from app.schemas.preregistrations import PreregistrationStatus, ProgrammeSummary

TestStatus = Literal[
    "generated", "assigned", "in_progress", "submitted", "graded", "expired", "cancelled"
]
#: `upcoming` : réservé et à venir ; `to_choose` : créneaux proposés, choix attendu ;
#: `none` : ni l'un ni l'autre.
AppointmentFilter = Literal["upcoming", "to_choose", "none"]


class TrackedAppointment(BaseModel):
    id: uuid.UUID
    type: AppointmentType
    status: AppointmentStatus
    starts_at: datetime | None = Field(description="NULL tant qu'aucun créneau n'est choisi.")
    ends_at: datetime | None
    mode: AppointmentMode | None
    location: str | None


class TrackedCandidate(BaseModel):
    """Une ligne = une préinscription (un candidat peut en avoir plusieurs)."""

    preregistration_id: uuid.UUID
    candidate_id: uuid.UUID = Field(description="Profil candidat (`candidate_profile.id`).")
    full_name: str
    email: str
    programme: ProgrammeSummary
    academic_year: str
    entry_level: int
    status: PreregistrationStatus
    submitted_at: datetime | None
    updated_at: datetime
    test_status: TestStatus | None = Field(description="Dernier test ; NULL = pas de test.")
    report_validated: bool = Field(description="Rapport du dernier test validé par un humain.")
    appointment: TrackedAppointment | None = Field(
        description="Rendez-vous à venir, sinon créneaux proposés, sinon le plus récent."
    )


class TrackedCandidatePage(Page[TrackedCandidate]):
    counts: dict[PreregistrationStatus, int] = Field(
        description="Dossiers par état, avec les mêmes filtres sauf l'état."
    )


class TrackedCandidateDetail(TrackedCandidate):
    profile: CandidateProfileOut
    appointments: list[TrackedAppointment] = Field(description="Du plus récent au plus ancien.")
