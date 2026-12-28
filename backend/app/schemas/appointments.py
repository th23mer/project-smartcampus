"""Schémas des créneaux et des rendez-vous (SA-75 ; contrat SA-5 §5.8, SA-3 P5)."""

from __future__ import annotations

import uuid
from datetime import datetime
from typing import Literal

from pydantic import AwareDatetime, BaseModel, ConfigDict, Field, model_validator

AppointmentType = Literal["interview", "enrolment", "advisory"]
AppointmentMode = Literal["onsite", "online"]
SlotStatus = Literal["open", "closed", "cancelled"]
AppointmentStatus = Literal[
    "proposed", "scheduled", "confirmed", "completed", "cancelled", "no_show"
]
AppointmentTarget = Literal["confirmed", "cancelled", "completed", "no_show"]


# --- Créneaux -------------------------------------------------------------------------------------


class SlotCreate(BaseModel):
    """Corps de `POST /appointment-slots` : une disponibilité publiée par le staff."""

    model_config = ConfigDict(extra="forbid")

    type: AppointmentType
    institution_id: uuid.UUID | None = Field(
        default=None,
        description="Établissement du créneau ; par défaut celui du responsable (obligatoire "
        "pour le responsable entretiens).",
    )
    starts_at: AwareDatetime = Field(examples=["2027-06-20T09:00:00+01:00"])
    ends_at: AwareDatetime
    mode: AppointmentMode = "onsite"
    location: str | None = Field(default=None, max_length=200)
    capacity: Literal[1] = Field(default=1, description="Un candidat par créneau.")

    @model_validator(mode="after")
    def _period(self) -> SlotCreate:
        if self.ends_at <= self.starts_at:
            raise ValueError("ends_at doit être après starts_at")
        return self


class SlotPatch(BaseModel):
    """Corps de `PATCH /appointment-slots/{id}` : fermer, rouvrir, annuler ou déplacer."""

    model_config = ConfigDict(extra="forbid")

    status: SlotStatus | None = None
    starts_at: AwareDatetime | None = None
    ends_at: AwareDatetime | None = None
    mode: AppointmentMode | None = None
    location: str | None = Field(default=None, max_length=200)
    reason: str | None = Field(
        default=None, max_length=500, description="Motif, obligatoire pour une annulation."
    )


class SlotOut(BaseModel):
    id: uuid.UUID
    type: AppointmentType
    institution_id: uuid.UUID
    institution: str = Field(description="Code de l'établissement (IIT, ISB…).")
    staff_user_id: uuid.UUID | None
    starts_at: datetime
    ends_at: datetime
    mode: AppointmentMode
    location: str | None
    capacity: int = 1
    booked: int = Field(description="0 ou 1 : rendez-vous actif (réservé ou confirmé).")
    status: SlotStatus


# --- Rendez-vous ----------------------------------------------------------------------------------


class AppointmentCreate(BaseModel):
    """Corps de `POST /appointments`.

    - **staff** : `type` + `proposed_slot_ids` (1 à 5 créneaux proposés, statut `proposed`) ;
    - **candidat** : `slot_id` (réservation directe d'un créneau libre, statut `scheduled`).
    """

    model_config = ConfigDict(extra="forbid")

    preregistration_id: uuid.UUID
    type: AppointmentType | None = None
    proposed_slot_ids: list[uuid.UUID] | None = Field(default=None, min_length=1, max_length=5)
    slot_id: uuid.UUID | None = None

    @model_validator(mode="after")
    def _one_mode(self) -> AppointmentCreate:
        if (self.proposed_slot_ids is None) == (self.slot_id is None):
            raise ValueError("donner soit proposed_slot_ids (staff), soit slot_id (candidat)")
        if self.proposed_slot_ids is not None and self.type is None:
            raise ValueError("type est obligatoire avec proposed_slot_ids")
        return self


class AppointmentOption(BaseModel):
    """Un type de rendez-vous pour un dossier : réservable, ou la raison du blocage."""

    type: AppointmentType
    blocked_reason: (
        Literal["status", "mcq_required", "mcq_report_pending", "appointment_exists"] | None
    ) = Field(description="NULL = réservable maintenant.")


class BookIn(BaseModel):
    model_config = ConfigDict(extra="forbid")

    slot_id: uuid.UUID


class AppointmentTransitionIn(BaseModel):
    model_config = ConfigDict(extra="forbid")

    target_status: AppointmentTarget
    reason: str | None = Field(
        default=None, max_length=500, description="Obligatoire pour une annulation par le staff."
    )


class AppointmentOut(BaseModel):
    id: uuid.UUID
    preregistration_id: uuid.UUID | None
    candidate_id: uuid.UUID = Field(description="Profil candidat (`candidate_profile.id`).")
    type: AppointmentType
    status: AppointmentStatus
    slot: SlotOut | None
    proposed_slot_ids: list[uuid.UUID]
    booked_via: Literal["candidate_ui", "agent_tool", "staff"]
    confirmed_at: datetime | None
    cancelled_at: datetime | None
    cancel_reason: str | None
    created_at: datetime
    updated_at: datetime


# --- Notifications --------------------------------------------------------------------------------


class NotificationOut(BaseModel):
    id: uuid.UUID
    type: str
    title: str
    body: str | None
    link: str | None
    entity_type: str | None
    entity_id: uuid.UUID | None
    read_at: datetime | None
    created_at: datetime
