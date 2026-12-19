"""Schémas des retours sur les réponses de l'agent et des consentements (SA-5 ; ADR-07 §6).

- `FeedbackIn` / `FeedbackOut` : pouce haut/bas sur un message **assistant** (`message_feedback`).
- `FeedbackSummary` : lecture staff agrégée (taux par jour et par raison), sans aucun texte des
  conversations (D-F).
- `ConsentOut` / `ConsentUpdate` : consentements du candidat (`PUT /candidates/me/consents/...`).
"""

from __future__ import annotations

import uuid
from datetime import date, datetime
from typing import Literal

from pydantic import BaseModel, ConfigDict, Field, StrictBool

FeedbackRating = Literal["up", "down"]
FeedbackReason = Literal[
    "incorrect_information",
    "outdated_information",
    "not_understood",
    "wrong_language",
    "incomplete",
    "other",
]
ConsentType = Literal[
    "terms_accepted",
    "data_processing",
    "contact_by_email",
    "conversation_link",
    "raw_conversation_access",
    "parent_share",
    "model_improvement",
]


class FeedbackIn(BaseModel):
    model_config = ConfigDict(extra="forbid")

    rating: FeedbackRating
    #: Raison facultative (surtout pour 👎) ; valeurs de `FEEDBACK_REASON`.
    reason: FeedbackReason | None = None
    comment: str | None = Field(default=None, max_length=1000)


class FeedbackOut(BaseModel):
    id: uuid.UUID
    message_id: uuid.UUID
    rating: FeedbackRating
    reason: FeedbackReason | None
    comment: str | None
    created_at: datetime
    updated_at: datetime


class FeedbackDay(BaseModel):
    day: date
    up: int
    down: int
    #: Part de 👍 parmi les retours du jour (0 à 1).
    up_rate: float


class FeedbackReasonCount(BaseModel):
    reason: FeedbackReason | Literal["unspecified"]
    count: int
    #: Part de cette raison parmi les 👎 de la période (0 à 1).
    rate: float


class FeedbackSummary(BaseModel):
    date_from: date
    date_to: date
    total: int
    up: int
    down: int
    up_rate: float | None
    by_day: list[FeedbackDay]
    #: Répartition des 👎 par raison.
    down_reasons: list[FeedbackReasonCount]


class ConsentOut(BaseModel):
    consent_type: ConsentType
    #: Dernier état connu ; `False` si jamais donné (jamais pré-coché).
    granted: bool
    recorded_at: datetime | None
    #: Le candidat peut-il le modifier lui-même depuis son espace ?
    editable: bool


class ConsentUpdate(BaseModel):
    model_config = ConfigDict(extra="forbid")

    granted: StrictBool
