"""Rapport du test (SA-80) : analyse des réponses ouvertes et validation par un responsable.

- `mcq_attempt_item.evaluation` : éléments attendus trouvés, citations, réponse non fiable ;
- `mcq_attempt.reviewed_by`, `reviewed_at` : validation humaine du rapport, qui ouvre la
  réservation de l'entretien ;
- `job.job_type` : `qcm_report` ; `notification.type` : `qcm_report_ready` (responsable) et
  `qcm_report_validated` (candidat).

Revision ID: 0015_rapport_qcm
Revises: 0014_passation_qcm
"""

from __future__ import annotations

from collections.abc import Sequence

import sqlalchemy as sa
from sqlalchemy.dialects import postgresql

from alembic import op

revision: str = "0015_rapport_qcm"
down_revision: str | Sequence[str] | None = "0014_passation_qcm"
branch_labels: str | Sequence[str] | None = None
depends_on: str | Sequence[str] | None = None

NOTIFICATION_TYPES = (
    "appointment_reminder",
    "appointment_confirmed",
    "appointment_cancelled",
    "preregistration_status_changed",
    "qcm_assigned",
    "qcm_bank_incomplete",
    "document_requested",
    "equivalence_decided",
    "recommendation_confirmed",
    "follow_up",
)
NEW_NOTIFICATION_TYPES = ("qcm_report_ready", "qcm_report_validated")
JOB_TYPES = ("vector_sync", "email", "follow_up", "equivalence_analysis", "purge")
NEW_JOB_TYPE = "qcm_report"


def _set_values(table: str, column: str, constraint: str, values: tuple[str, ...]) -> None:
    op.drop_constraint(op.f(constraint), table, type_="check")
    listed = ", ".join(f"'{v}'" for v in values)
    op.create_check_constraint(op.f(constraint), table, f"{column} IN ({listed})")


def upgrade() -> None:
    op.add_column(
        "mcq_attempt_item",
        sa.Column("evaluation", postgresql.JSONB(astext_type=sa.Text()), nullable=True),
    )
    op.add_column("mcq_attempt", sa.Column("reviewed_by", sa.Uuid(), nullable=True))
    op.add_column(
        "mcq_attempt", sa.Column("reviewed_at", sa.DateTime(timezone=True), nullable=True)
    )
    op.create_foreign_key(
        op.f("fk_mcq_attempt_reviewed_by"),
        "mcq_attempt",
        "user_account",
        ["reviewed_by"],
        ["id"],
    )
    op.create_check_constraint(
        op.f("ck_mcq_attempt_human_review"),
        "mcq_attempt",
        "(reviewed_at IS NULL) = (reviewed_by IS NULL)"
        " AND (reviewed_at IS NULL OR status = 'graded')",
    )
    _set_values("job", "job_type", "ck_job_job_type", (*JOB_TYPES, NEW_JOB_TYPE))
    _set_values(
        "notification",
        "type",
        "ck_notification_type",
        (*NOTIFICATION_TYPES, *NEW_NOTIFICATION_TYPES),
    )


def downgrade() -> None:
    listed = ", ".join(f"'{v}'" for v in NEW_NOTIFICATION_TYPES)
    op.execute(f"DELETE FROM notification WHERE type IN ({listed})")
    op.execute(f"DELETE FROM job WHERE job_type = '{NEW_JOB_TYPE}'")
    _set_values("notification", "type", "ck_notification_type", NOTIFICATION_TYPES)
    _set_values("job", "job_type", "ck_job_job_type", JOB_TYPES)
    op.drop_constraint(op.f("ck_mcq_attempt_human_review"), "mcq_attempt", type_="check")
    op.drop_constraint(op.f("fk_mcq_attempt_reviewed_by"), "mcq_attempt", type_="foreignkey")
    op.drop_column("mcq_attempt", "reviewed_at")
    op.drop_column("mcq_attempt", "reviewed_by")
    op.drop_column("mcq_attempt_item", "evaluation")
