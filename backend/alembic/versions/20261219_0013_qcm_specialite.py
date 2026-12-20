"""Spécialité facultative d'une question QCM (SA-78).

Le cycle ingénieur est une seule formation (`ING`) avec plusieurs spécialités : sans cette
colonne, un candidat en génie civil recevrait des questions de génie électrique. NULL = question
commune à toute la formation. La FK composite garantit que la spécialité appartient à la
formation de la question.

Revision ID: 0013_qcm_specialite
Revises: 0012_banque_qcm
"""

from __future__ import annotations

from collections.abc import Sequence

import sqlalchemy as sa

from alembic import op

revision: str = "0013_qcm_specialite"
down_revision: str | Sequence[str] | None = "0012_banque_qcm"
branch_labels: str | Sequence[str] | None = None
depends_on: str | Sequence[str] | None = None


def upgrade() -> None:
    op.add_column("mcq_question", sa.Column("speciality_id", sa.Uuid(), nullable=True))
    op.create_foreign_key(
        "fk_mcq_question_speciality",
        "mcq_question",
        "speciality",
        ["speciality_id", "programme_id"],
        ["id", "programme_id"],
        ondelete="RESTRICT",
    )
    op.create_check_constraint(
        op.f("ck_mcq_question_speciality_programme"),
        "mcq_question",
        "speciality_id IS NULL OR programme_id IS NOT NULL",
    )


def downgrade() -> None:
    op.drop_constraint(
        op.f("ck_mcq_question_speciality_programme"), "mcq_question", type_="check"
    )
    op.drop_constraint("fk_mcq_question_speciality", "mcq_question", type_="foreignkey")
    op.drop_column("mcq_question", "speciality_id")
