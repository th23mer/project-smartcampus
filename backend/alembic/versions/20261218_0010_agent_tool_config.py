"""Configuration des outils de l'agent par l'admin plateforme (SA-67).

- `agent_tool_config` : interrupteur courant d'un outil ou d'une source prédéfinis dans le code
  (aucune ligne = actif) ; `version` sert au contrôle de concurrence (ETag / If-Match) ;
- `agent_tool_config_history` : journal append-only des changements (UPDATE, DELETE et TRUNCATE
  retirés au rôle applicatif, comme `status_history`).

Revision ID: 0010_agent_tool_config
Revises: 0009_equivalence
"""

from __future__ import annotations

from collections.abc import Sequence

import sqlalchemy as sa

from alembic import op

revision: str = "0010_agent_tool_config"
down_revision: str | Sequence[str] | None = "0009_equivalence"
branch_labels: str | Sequence[str] | None = None
depends_on: str | Sequence[str] | None = None

ITEM_TYPES = "item_type IN ('tool','source')"


def _if_role(role: str, sql: str) -> None:
    """Exécute `sql` seulement si le rôle SA-16 existe (base créée sans infra/db/init)."""
    op.execute(
        f"DO $$ BEGIN IF EXISTS (SELECT 1 FROM pg_roles WHERE rolname = '{role}') "
        f"THEN EXECUTE '{sql}'; END IF; END $$"
    )


def _timestamp(name: str) -> sa.Column:
    return sa.Column(
        name, sa.DateTime(timezone=True), server_default=sa.text("now()"), nullable=False
    )


def upgrade() -> None:
    op.create_table(
        "agent_tool_config",
        sa.Column("id", sa.Uuid(), server_default=sa.text("gen_random_uuid()"), nullable=False),
        sa.Column("item_type", sa.Text(), nullable=False),
        sa.Column("item_name", sa.Text(), nullable=False),
        sa.Column("is_enabled", sa.Boolean(), nullable=False),
        sa.Column("version", sa.Integer(), nullable=False),
        sa.Column("updated_by", sa.Uuid(), nullable=False),
        _timestamp("created_at"),
        _timestamp("updated_at"),
        sa.CheckConstraint(ITEM_TYPES, name=op.f("ck_agent_tool_config_item_type")),
        sa.CheckConstraint("version >= 0", name=op.f("ck_agent_tool_config_version")),
        sa.ForeignKeyConstraint(
            ["updated_by"], ["user_account.id"], name=op.f("fk_agent_tool_config_updated_by")
        ),
        sa.PrimaryKeyConstraint("id", name=op.f("pk_agent_tool_config")),
        sa.UniqueConstraint(
            "item_type", "item_name", name=op.f("uq_agent_tool_config_item_type_item_name")
        ),
    )
    op.create_index(op.f("ix_agent_tool_config_updated_by"), "agent_tool_config", ["updated_by"])
    op.execute(
        "CREATE TRIGGER trg_agent_tool_config_updated_at BEFORE UPDATE ON agent_tool_config "
        "FOR EACH ROW EXECUTE FUNCTION set_updated_at()"
    )

    op.create_table(
        "agent_tool_config_history",
        sa.Column("id", sa.Uuid(), server_default=sa.text("gen_random_uuid()"), nullable=False),
        sa.Column("item_type", sa.Text(), nullable=False),
        sa.Column("item_name", sa.Text(), nullable=False),
        sa.Column("was_enabled", sa.Boolean(), nullable=False),
        sa.Column("is_enabled", sa.Boolean(), nullable=False),
        sa.Column("version", sa.Integer(), nullable=False),
        sa.Column("reason", sa.Text(), nullable=True),
        sa.Column("changed_by", sa.Uuid(), nullable=False),
        _timestamp("created_at"),
        sa.CheckConstraint(ITEM_TYPES, name=op.f("ck_agent_tool_config_history_item_type")),
        sa.CheckConstraint(
            "was_enabled <> is_enabled", name=op.f("ck_agent_tool_config_history_changed")
        ),
        sa.ForeignKeyConstraint(
            ["changed_by"],
            ["user_account.id"],
            name=op.f("fk_agent_tool_config_history_changed_by"),
        ),
        sa.PrimaryKeyConstraint("id", name=op.f("pk_agent_tool_config_history")),
        sa.UniqueConstraint(
            "item_type",
            "item_name",
            "version",
            name=op.f("uq_agent_tool_config_history_item_type_item_name_version"),
        ),
    )
    op.create_index(
        op.f("ix_agent_tool_config_history_created_at"),
        "agent_tool_config_history",
        ["created_at"],
    )
    op.create_index(
        op.f("ix_agent_tool_config_history_changed_by"),
        "agent_tool_config_history",
        ["changed_by"],
    )
    _if_role(
        "smartcampus_app",
        "REVOKE UPDATE, DELETE, TRUNCATE ON agent_tool_config_history FROM smartcampus_app",
    )


def downgrade() -> None:
    op.drop_table("agent_tool_config_history")
    op.execute("DROP TRIGGER IF EXISTS trg_agent_tool_config_updated_at ON agent_tool_config")
    op.drop_table("agent_tool_config")
