"""Passation du test QCM (SA-79 ; contrat SA-5 « QCM »).

Aucun de ces schémas ne contient le corrigé, le critère, la difficulté ou un score : ils sont lus
par le candidat.
"""

from __future__ import annotations

import uuid
from datetime import datetime
from typing import Annotated, Literal

from pydantic import BaseModel, ConfigDict, Field, StringConstraints, model_validator

QcmStatus = Literal[
    "generated", "assigned", "in_progress", "submitted", "graded", "expired", "cancelled"
]
Reason = Annotated[str, StringConstraints(strip_whitespace=True, min_length=1, max_length=500)]
MAX_ANSWER_CHARS = 2000


class QcmOut(BaseModel):
    id: uuid.UUID
    preregistration_id: uuid.UUID
    programme_id: uuid.UUID
    status: QcmStatus
    question_count: int
    answered_count: int
    expires_at: datetime
    started_at: datetime | None
    submitted_at: datetime | None
    #: Staff qui a ouvert ce test ; null si le candidat l'a lancé lui-même.
    assigned_by: uuid.UUID | None
    #: Rapport validé par un responsable (SA-80) : l'entretien est réservable.
    report_validated: bool


class QcmOptionOut(BaseModel):
    key: str
    text: str


class QcmCurrentQuestion(BaseModel):
    """Question à poser, **sans corrigé**."""

    id: uuid.UUID
    position: int
    question_type: Literal["choice", "open"]
    topic: str
    stem: str
    options: list[QcmOptionOut]


class QcmSessionOut(BaseModel):
    """État du test : la question courante est null quand tout est répondu."""

    qcm: QcmOut
    question: QcmCurrentQuestion | None


class QcmAnswerIn(BaseModel):
    """Réponse à la question courante : un choix **ou** un texte, définitif."""

    model_config = ConfigDict(extra="forbid")

    question_id: uuid.UUID
    answer_key: str | None = Field(default=None, min_length=1, max_length=10)
    answer_text: (
        Annotated[
            str,
            StringConstraints(strip_whitespace=True, min_length=1, max_length=MAX_ANSWER_CHARS),
        ]
        | None
    ) = None

    @model_validator(mode="after")
    def _one_answer(self) -> QcmAnswerIn:
        if (self.answer_key is None) == (self.answer_text is None):
            raise ValueError("donner soit answer_key, soit answer_text")
        return self


class QcmCreateIn(BaseModel):
    """Ouverture d'un test. Motif obligatoire pour le staff, ignoré pour le candidat."""

    model_config = ConfigDict(extra="forbid")

    reason: Reason | None = None


class QcmCancelIn(BaseModel):
    model_config = ConfigDict(extra="forbid")

    reason: Reason
