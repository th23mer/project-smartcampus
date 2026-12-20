"""Banque de questions QCM et critères d'évaluation par formation (SA-78).

- `mcq_question` : type de question (`choice` ou `open`), critère évalué, éléments de réponse
  attendus (questions ouvertes), explication pour le staff, auteur ;
- `mcq_criterion` (nouvelle table) : critères de notation **propres à chaque formation**, avec
  leur poids en pourcentage (le total de 100 % est contrôlé par le service) ;
- `ck_mcq_question_human_validation` : assoupli pour permettre `draft → retired` (SA-3 P8,
  question refusée). Une question `validated` exige toujours un validateur humain ;
- `ck_mcq_question_reference_answer` : une question validée a toujours une réponse de référence.

Revision ID: 0012_banque_qcm
Revises: 0011_sync_job_waiting_model
"""

from __future__ import annotations

from collections.abc import Sequence

import sqlalchemy as sa
from sqlalchemy.dialects import postgresql

from alembic import op

revision: str = "0012_banque_qcm"
down_revision: str | Sequence[str] | None = "0011_sync_job_waiting_model"
branch_labels: str | Sequence[str] | None = None
depends_on: str | Sequence[str] | None = None

KEY_PATTERN = "^[a-z][a-z0-9_]{1,39}$"


def upgrade() -> None:
    op.add_column(
        "mcq_question",
        sa.Column("question_type", sa.Text(), server_default=sa.text("'choice'"), nullable=False),
    )
    op.add_column("mcq_question", sa.Column("criterion_key", sa.Text(), nullable=True))
    op.add_column(
        "mcq_question",
        sa.Column(
            "expected_points",
            postgresql.ARRAY(sa.Text()),
            server_default=sa.text("'{}'::text[]"),
            nullable=False,
        ),
    )
    op.add_column("mcq_question", sa.Column("explanation", sa.Text(), nullable=True))
    op.add_column("mcq_question", sa.Column("created_by", sa.Uuid(), nullable=True))
    op.create_foreign_key(
        op.f("fk_mcq_question_created_by"), "mcq_question", "user_account", ["created_by"], ["id"]
    )
    op.create_check_constraint(
        op.f("ck_mcq_question_question_type"), "mcq_question", "question_type IN ('choice','open')"
    )
    op.drop_constraint(op.f("ck_mcq_question_human_validation"), "mcq_question", type_="check")
    op.create_check_constraint(
        op.f("ck_mcq_question_human_validation"),
        "mcq_question",
        "status <> 'validated' OR validated_by IS NOT NULL",
    )
    op.create_check_constraint(
        op.f("ck_mcq_question_reference_answer"),
        "mcq_question",
        "status <> 'validated' "
        "OR (question_type = 'choice' AND cardinality(correct_keys) = 1 "
        "AND jsonb_array_length(options) >= 2) "
        "OR (question_type = 'open' AND cardinality(expected_points) >= 1)",
    )

    op.create_table(
        "mcq_criterion",
        sa.Column("id", sa.Uuid(), server_default=sa.text("gen_random_uuid()"), nullable=False),
        sa.Column("programme_id", sa.Uuid(), nullable=False),
        sa.Column("key", sa.Text(), nullable=False),
        sa.Column("label_fr", sa.Text(), nullable=False),
        sa.Column("description_fr", sa.Text(), nullable=True),
        sa.Column("weight_percent", sa.SmallInteger(), nullable=False),
        sa.Column("position", sa.SmallInteger(), nullable=False),
        sa.Column("updated_by", sa.Uuid(), nullable=True),
        sa.Column(
            "created_at",
            sa.DateTime(timezone=True),
            server_default=sa.text("now()"),
            nullable=False,
        ),
        sa.Column(
            "updated_at",
            sa.DateTime(timezone=True),
            server_default=sa.text("now()"),
            nullable=False,
        ),
        sa.CheckConstraint(
            "weight_percent BETWEEN 1 AND 100", name=op.f("ck_mcq_criterion_weight_percent")
        ),
        sa.CheckConstraint("position >= 1", name=op.f("ck_mcq_criterion_position")),
        sa.CheckConstraint(f"key ~ '{KEY_PATTERN}'", name=op.f("ck_mcq_criterion_key")),
        sa.ForeignKeyConstraint(
            ["programme_id"], ["programme.id"], name=op.f("fk_mcq_criterion_programme_id")
        ),
        sa.ForeignKeyConstraint(
            ["updated_by"], ["user_account.id"], name=op.f("fk_mcq_criterion_updated_by")
        ),
        sa.PrimaryKeyConstraint("id", name=op.f("pk_mcq_criterion")),
        sa.UniqueConstraint("programme_id", "key", name=op.f("uq_mcq_criterion_programme_id_key")),
    )
    op.execute(
        "CREATE TRIGGER trg_mcq_criterion_updated_at BEFORE UPDATE ON mcq_criterion "
        "FOR EACH ROW EXECUTE FUNCTION set_updated_at()"
    )


def downgrade() -> None:
    op.execute("DROP TRIGGER IF EXISTS trg_mcq_criterion_updated_at ON mcq_criterion")
    op.drop_table("mcq_criterion")
    op.drop_constraint(op.f("ck_mcq_question_reference_answer"), "mcq_question", type_="check")
    op.drop_constraint(op.f("ck_mcq_question_human_validation"), "mcq_question", type_="check")
    # Une question refusée (draft → retired) n'a pas de validateur : NOT VALID garde ces lignes.
    op.execute(
        "ALTER TABLE mcq_question ADD CONSTRAINT ck_mcq_question_human_validation "
        "CHECK (status = 'draft' OR validated_by IS NOT NULL) NOT VALID"
    )
    op.drop_constraint(op.f("ck_mcq_question_question_type"), "mcq_question", type_="check")
    op.drop_constraint(op.f("fk_mcq_question_created_by"), "mcq_question", type_="foreignkey")
    for column in (
        "created_by",
        "explanation",
        "expected_points",
        "criterion_key",
        "question_type",
    ):
        op.drop_column("mcq_question", column)
