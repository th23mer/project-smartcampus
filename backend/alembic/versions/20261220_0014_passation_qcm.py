"""Passation du test (SA-79) : réponse libre et alerte « banque insuffisante ».

- `mcq_attempt_item.answer_text` : réponse à une question ouverte (SA-78) ; une réponse est soit un
  choix (`answer_keys`), soit un texte, jamais les deux ;
- `notification.type` : `qcm_bank_incomplete`, pour prévenir le responsable qu'un test n'a pas pu
  être créé faute de questions validées ou de critères.

Revision ID: 0014_passation_qcm
Revises: 0013_qcm_specialite
"""

from __future__ import annotations

from collections.abc import Sequence

import sqlalchemy as sa

from alembic import op

revision: str = "0014_passation_qcm"
down_revision: str | Sequence[str] | None = "0013_qcm_specialite"
branch_labels: str | Sequence[str] | None = None
depends_on: str | Sequence[str] | None = None

NEW_TYPE = "qcm_bank_incomplete"
TYPES = (
    "appointment_reminder",
    "appointment_confirmed",
    "appointment_cancelled",
    "preregistration_status_changed",
    "qcm_assigned",
    "document_requested",
    "equivalence_decided",
    "recommendation_confirmed",
    "follow_up",
)


def _set_types(values: tuple[str, ...]) -> None:
    op.drop_constraint(op.f("ck_notification_type"), "notification", type_="check")
    listed = ", ".join(f"'{v}'" for v in values)
    op.create_check_constraint(
        op.f("ck_notification_type"), "notification", f"type IN ({listed})"
    )


def upgrade() -> None:
    op.add_column("mcq_attempt_item", sa.Column("answer_text", sa.Text(), nullable=True))
    op.create_check_constraint(
        op.f("ck_mcq_attempt_item_single_answer"),
        "mcq_attempt_item",
        "answer_text IS NULL OR answer_keys IS NULL",
    )
    _set_types((*TYPES, NEW_TYPE))


def downgrade() -> None:
    op.execute(f"DELETE FROM notification WHERE type = '{NEW_TYPE}'")
    _set_types(TYPES)
    op.drop_constraint(
        op.f("ck_mcq_attempt_item_single_answer"), "mcq_attempt_item", type_="check"
    )
    op.drop_column("mcq_attempt_item", "answer_text")
