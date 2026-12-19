"""Équivalences (SA-70, SA-71, SA-72) : lecture des pièces, comparaison et rapport enregistré.

- `candidate_attachment.extraction*` : lecture d'un relevé ou d'un descriptif par le LLM. C'est une
  **proposition** : rien n'est recopié dans la demande sans confirmation du candidat.
- `equivalence_request` : années validées dans le parcours d'origine (contrat SA-5 §5.8) et date de
  confirmation des matières par le candidat.
- `equivalence_item` : contenus et compétences déclarés, provenance de la ligne, détail des critères
  calculés par le code (`ai_criteria`), crédits accordés par le responsable (`final_credits`).
- `equivalence_report` : un rapport par analyse (taux indicatif, matières manquantes, modèles et
  versions de prompt), jamais modifié ensuite.

Revision ID: 0009_equivalence
Revises: 0008_langgraph_checkpoints
"""

from __future__ import annotations

from collections.abc import Sequence

import sqlalchemy as sa
from sqlalchemy.dialects import postgresql

from alembic import op

revision: str = "0009_equivalence"
down_revision: str | Sequence[str] | None = "0008_langgraph_checkpoints"
branch_labels: str | Sequence[str] | None = None
depends_on: str | Sequence[str] | None = None

ATTACHMENT_COLUMNS = (
    "extracted_at",
    "extraction_prompt_version",
    "extraction_model",
    "extraction_error",
    "extraction",
)
ITEM_CHECKS = ("origin_source", "origin_hours", "origin_credits", "final_credits")
ITEM_COLUMNS = (
    "final_credits",
    "ai_criteria",
    "origin_attachment_id",
    "origin_source",
    "origin_competencies",
    "origin_content",
    "position",
)


def _jsonb() -> postgresql.JSONB:
    return postgresql.JSONB(astext_type=sa.Text())


def upgrade() -> None:
    op.add_column("candidate_attachment", sa.Column("extraction", _jsonb(), nullable=True))
    op.add_column("candidate_attachment", sa.Column("extraction_error", sa.Text(), nullable=True))
    op.add_column("candidate_attachment", sa.Column("extraction_model", sa.Text(), nullable=True))
    op.add_column(
        "candidate_attachment", sa.Column("extraction_prompt_version", sa.Text(), nullable=True)
    )
    op.add_column(
        "candidate_attachment", sa.Column("extracted_at", sa.DateTime(timezone=True), nullable=True)
    )

    op.add_column(
        "equivalence_request", sa.Column("origin_completed_years", sa.SmallInteger(), nullable=True)
    )
    op.add_column(
        "equivalence_request",
        sa.Column("subjects_confirmed_at", sa.DateTime(timezone=True), nullable=True),
    )
    op.create_check_constraint(
        op.f("ck_equivalence_request_origin_completed_years"),
        "equivalence_request",
        "origin_completed_years >= 0",
    )

    op.add_column(
        "equivalence_item",
        sa.Column("position", sa.Integer(), server_default=sa.text("0"), nullable=False),
    )
    op.add_column("equivalence_item", sa.Column("origin_content", sa.Text(), nullable=True))
    op.add_column("equivalence_item", sa.Column("origin_competencies", sa.Text(), nullable=True))
    op.add_column(
        "equivalence_item",
        sa.Column("origin_source", sa.Text(), server_default=sa.text("'declared'"), nullable=False),
    )
    op.add_column("equivalence_item", sa.Column("origin_attachment_id", sa.Uuid(), nullable=True))
    op.add_column("equivalence_item", sa.Column("ai_criteria", _jsonb(), nullable=True))
    op.add_column("equivalence_item", sa.Column("final_credits", sa.Numeric(4, 1), nullable=True))
    op.create_foreign_key(
        op.f("fk_equivalence_item_origin_attachment_id_candidate_attachment"),
        "equivalence_item",
        "candidate_attachment",
        ["origin_attachment_id"],
        ["id"],
        ondelete="SET NULL",
    )
    op.create_index(
        op.f("ix_equivalence_item_origin_attachment_id"),
        "equivalence_item",
        ["origin_attachment_id"],
    )
    op.create_check_constraint(
        op.f("ck_equivalence_item_origin_source"),
        "equivalence_item",
        "origin_source IN ('declared','extracted_from_document','staff_verified')",
    )
    op.create_check_constraint(
        op.f("ck_equivalence_item_origin_hours"), "equivalence_item", "origin_hours >= 0"
    )
    op.create_check_constraint(
        op.f("ck_equivalence_item_origin_credits"), "equivalence_item", "origin_credits >= 0"
    )
    op.create_check_constraint(
        op.f("ck_equivalence_item_final_credits"), "equivalence_item", "final_credits >= 0"
    )

    op.create_table(
        "equivalence_report",
        sa.Column("id", sa.Uuid(), server_default=sa.text("gen_random_uuid()"), nullable=False),
        sa.Column("equivalence_request_id", sa.Uuid(), nullable=False),
        sa.Column("job_id", sa.Uuid(), nullable=True),
        sa.Column("indicative_rate", sa.Numeric(5, 2), nullable=True),
        sa.Column("content", _jsonb(), nullable=False),
        sa.Column("llm_model", sa.Text(), nullable=False),
        sa.Column("prompt_version", sa.Text(), nullable=False),
        sa.Column("embedding_model", sa.Text(), nullable=False),
        sa.Column(
            "created_at",
            sa.DateTime(timezone=True),
            server_default=sa.text("now()"),
            nullable=False,
        ),
        sa.CheckConstraint(
            "indicative_rate BETWEEN 0 AND 100", name=op.f("ck_equivalence_report_indicative_rate")
        ),
        sa.ForeignKeyConstraint(
            ["equivalence_request_id"],
            ["equivalence_request.id"],
            name=op.f("fk_equivalence_report_equivalence_request_id_equivalence_request"),
            ondelete="CASCADE",
        ),
        sa.ForeignKeyConstraint(
            ["job_id"],
            ["job.id"],
            name=op.f("fk_equivalence_report_job_id_job"),
            ondelete="SET NULL",
        ),
        sa.PrimaryKeyConstraint("id", name=op.f("pk_equivalence_report")),
    )
    op.create_index(
        op.f("ix_equivalence_report_equivalence_request_id_created_at"),
        "equivalence_report",
        ["equivalence_request_id", "created_at"],
    )
    op.create_index(op.f("ix_equivalence_report_job_id"), "equivalence_report", ["job_id"])


def downgrade() -> None:
    op.drop_table("equivalence_report")
    for name in ITEM_CHECKS:
        op.drop_constraint(op.f(f"ck_equivalence_item_{name}"), "equivalence_item", type_="check")
    for name in ITEM_COLUMNS:
        op.drop_column("equivalence_item", name)
    op.drop_constraint(
        op.f("ck_equivalence_request_origin_completed_years"), "equivalence_request", type_="check"
    )
    op.drop_column("equivalence_request", "subjects_confirmed_at")
    op.drop_column("equivalence_request", "origin_completed_years")
    for name in ATTACHMENT_COLUMNS:
        op.drop_column("candidate_attachment", name)
