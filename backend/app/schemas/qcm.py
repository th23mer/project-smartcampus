"""Schémas de la banque de questions et des critères d'évaluation (SA-78 ; SA-5 « QCM »).

Deux types de question :

- `choice` : 2 à 6 choix, **une seule** bonne réponse (SA-3 P3), corrigée par le code ;
- `open` : réponse libre, comparée à une liste d'éléments attendus (SA-80).

Ces schémas contiennent le corrigé : ils ne sont jamais renvoyés à un candidat.
"""

from __future__ import annotations

import uuid
from collections.abc import Sequence
from datetime import datetime
from typing import Annotated, Literal, Self

from pydantic import BaseModel, ConfigDict, Field, StringConstraints, model_validator

QuestionType = Literal["choice", "open"]
QuestionStatus = Literal["draft", "validated", "retired"]
QuestionOrigin = Literal["staff", "ai_generated"]

CriterionKey = Annotated[
    str, StringConstraints(pattern=r"^[a-z][a-z0-9_]{1,39}$"), Field(examples=["logique"])
]
OptionKey = Annotated[str, StringConstraints(pattern=r"^[A-F]$"), Field(examples=["A"])]
Topic = Annotated[str, StringConstraints(strip_whitespace=True, min_length=2, max_length=100)]
Stem = Annotated[str, StringConstraints(strip_whitespace=True, min_length=5, max_length=2000)]
ShortText = Annotated[str, StringConstraints(strip_whitespace=True, min_length=1, max_length=500)]
Explanation = Annotated[
    str, StringConstraints(strip_whitespace=True, min_length=1, max_length=2000)
]
Difficulty = Annotated[int, Field(ge=1, le=5, description="1 = très facile, 5 = très difficile.")]


class QuestionOption(BaseModel):
    model_config = ConfigDict(extra="forbid")

    key: OptionKey
    text: ShortText


def reference_answer_error(
    question_type: str,
    options: Sequence[QuestionOption],
    correct_keys: Sequence[str],
    expected_points: Sequence[str],
) -> str | None:
    """Cohérence entre le type de question et sa réponse de référence ; `None` si tout va bien."""
    if question_type == "open":
        if options or correct_keys:
            return "une question ouverte n'a ni choix ni bonne réponse à cocher"
        if not expected_points:
            return "une question ouverte doit avoir au moins un élément de réponse attendu"
        return None
    if expected_points:
        return "les éléments attendus sont réservés aux questions ouvertes"
    if not 2 <= len(options) <= 6:
        return "une question à choix doit avoir de 2 à 6 choix"
    keys = [o.key for o in options]
    if len(set(keys)) != len(keys):
        return "chaque choix doit avoir une lettre différente"
    if len({o.text.casefold() for o in options}) != len(options):
        return "deux choix ont le même texte"
    if len(correct_keys) != 1:
        return "une question à choix doit avoir exactement une bonne réponse"
    if correct_keys[0] not in keys:
        return "la bonne réponse doit faire partie des choix"
    return None


class QcmQuestionCreate(BaseModel):
    """Nouvelle question, toujours enregistrée en **brouillon**."""

    model_config = ConfigDict(
        extra="forbid",
        json_schema_extra={
            "examples": [
                {
                    "programme_id": None,
                    "question_type": "choice",
                    "topic": "suites logiques",
                    "criterion_key": "logique",
                    "difficulty": 1,
                    "stem": "Quel nombre complète la suite : 3, 6, 12, 24, … ?",
                    "options": [
                        {"key": "A", "text": "30"},
                        {"key": "B", "text": "36"},
                        {"key": "C", "text": "48"},
                    ],
                    "correct_keys": ["C"],
                    "explanation": "Chaque nombre est le double du précédent.",
                }
            ]
        },
    )

    programme_id: uuid.UUID | None = Field(
        default=None, description="Formation visée ; NULL = question commune à toutes."
    )
    speciality_id: uuid.UUID | None = Field(
        default=None, description="Spécialité de la formation ; NULL = toutes."
    )
    question_type: QuestionType = "choice"
    topic: Topic
    criterion_key: CriterionKey
    difficulty: Difficulty
    stem: Stem
    options: list[QuestionOption] = Field(default_factory=list, max_length=6)
    correct_keys: list[OptionKey] = Field(default_factory=list, max_length=6)
    expected_points: list[ShortText] = Field(
        default_factory=list, max_length=10, description="Éléments attendus (question ouverte)."
    )
    explanation: Explanation | None = None
    origin: QuestionOrigin = "staff"
    generator_model: ShortText | None = Field(
        default=None, description="Modèle utilisé ; obligatoire si `origin = ai_generated`."
    )

    @model_validator(mode="after")
    def _rules(self) -> Self:
        error = reference_answer_error(
            self.question_type, self.options, self.correct_keys, self.expected_points
        )
        if error:
            raise ValueError(error)
        if self.speciality_id and not self.programme_id:
            raise ValueError("speciality_id demande aussi programme_id")
        if (self.origin == "ai_generated") != (self.generator_model is not None):
            raise ValueError("generator_model va avec origin = ai_generated, et seulement avec")
        return self


class QcmQuestionPatch(BaseModel):
    """Correction d'un brouillon, **ou** retrait (`status = retired`) d'une question."""

    model_config = ConfigDict(extra="forbid")

    question_type: QuestionType | None = None
    topic: Topic | None = None
    criterion_key: CriterionKey | None = None
    difficulty: Difficulty | None = None
    stem: Stem | None = None
    options: list[QuestionOption] | None = Field(default=None, max_length=6)
    correct_keys: list[OptionKey] | None = Field(default=None, max_length=6)
    expected_points: list[ShortText] | None = Field(default=None, max_length=10)
    explanation: Explanation | None = None
    status: Literal["retired"] | None = None
    reason: ShortText | None = Field(default=None, description="Motif du retrait.")

    @model_validator(mode="after")
    def _rules(self) -> Self:
        sent = self.model_fields_set
        if not sent:
            raise ValueError("aucun champ à modifier")
        empty = [f for f in sent - {"explanation", "reason"} if getattr(self, f) is None]
        if empty:
            raise ValueError(f"valeur nulle interdite : {', '.join(sorted(empty))}")
        if self.status and sent - {"status", "reason"}:
            raise ValueError("le retrait ne se combine pas avec une modification")
        if not self.status and "reason" in sent:
            raise ValueError("reason accompagne seulement le retrait")
        return self


class QcmQuestionOut(BaseModel):
    """Question avec son corrigé (staff seulement)."""

    id: uuid.UUID
    programme_id: uuid.UUID | None
    programme_code: str | None
    speciality_id: uuid.UUID | None
    question_type: QuestionType
    topic: str
    criterion_key: str | None
    difficulty: int
    stem: str
    options: list[QuestionOption]
    correct_keys: list[str]
    expected_points: list[str]
    explanation: str | None
    origin: QuestionOrigin
    generator_model: str | None
    status: QuestionStatus
    created_by: uuid.UUID | None
    validated_by: uuid.UUID | None
    validated_at: datetime | None
    retired_at: datetime | None
    created_at: datetime
    updated_at: datetime


class CriterionIn(BaseModel):
    model_config = ConfigDict(extra="forbid")

    key: CriterionKey
    label_fr: Annotated[str, StringConstraints(strip_whitespace=True, min_length=2, max_length=100)]
    description_fr: ShortText | None = None
    weight_percent: int = Field(ge=1, le=100)


class CriteriaPut(BaseModel):
    """Liste complète des critères d'une formation ; elle remplace la précédente."""

    model_config = ConfigDict(
        extra="forbid",
        json_schema_extra={
            "examples": [
                {
                    "items": [
                        {"key": "motivation", "label_fr": "Motivation", "weight_percent": 20},
                        {"key": "logique", "label_fr": "Logique", "weight_percent": 30},
                        {"key": "bases", "label_fr": "Bases scolaires", "weight_percent": 50},
                    ]
                }
            ]
        },
    )

    items: list[CriterionIn] = Field(min_length=1, max_length=10)

    @model_validator(mode="after")
    def _rules(self) -> Self:
        keys = [c.key for c in self.items]
        if len(set(keys)) != len(keys):
            raise ValueError("un critère ne peut apparaître qu'une fois")
        total = sum(c.weight_percent for c in self.items)
        if total != 100:
            raise ValueError(f"le total des poids doit être 100 (reçu : {total})")
        return self


class CriteriaOut(BaseModel):
    programme_id: uuid.UUID
    programme_code: str
    items: list[CriterionIn]
    total_percent: int = Field(description="100 si les critères sont définis, 0 sinon.")
