"""Agent unique + scénarios guidés (ADR-07) et collecte des retours pour le RLHF (16/12/2026).

- `message.route` : chemin suivi pour produire une réponse de l'agent (`action`, `scenario_code`,
  `scenario_llm`, `intent`, `agent`, `fallback`) ; mesure la part des tours sans LLM.
- `message.suggested_actions` : boutons proposés avec la réponse (scénarios guidés, secours).
- Type de consentement `model_improvement` : accord explicite (jamais pré-coché) pour utiliser une
  conversation, anonymisée, dans les données d'entraînement (RLHF).

Revision ID: 0007_agent_feedback
Revises: 0006_refresh_token
"""

from __future__ import annotations

from collections.abc import Sequence

import sqlalchemy as sa
from sqlalchemy.dialects import postgresql

from alembic import op

revision: str = "0007_agent_feedback"
down_revision: str | Sequence[str] | None = "0006_refresh_token"
branch_labels: str | Sequence[str] | None = None
depends_on: str | Sequence[str] | None = None

ROUTES = "'action','scenario_code','scenario_llm','intent','agent','fallback'"
OLD_CONSENTS = (
    "'terms_accepted','data_processing','contact_by_email','conversation_link',"
    "'raw_conversation_access','parent_share'"
)
NEW_CONSENTS = OLD_CONSENTS + ",'model_improvement'"


def upgrade() -> None:
    op.add_column("message", sa.Column("route", sa.Text(), nullable=True))
    op.add_column(
        "message",
        sa.Column(
            "suggested_actions",
            postgresql.JSONB(astext_type=sa.Text()),
            server_default=sa.text("'[]'::jsonb"),
            nullable=False,
        ),
    )
    op.create_check_constraint(
        op.f("ck_message_route"), "message", f"route IS NULL OR route IN ({ROUTES})"
    )
    op.drop_constraint(op.f("ck_consent_consent_type"), "consent", type_="check")
    op.create_check_constraint(
        op.f("ck_consent_consent_type"), "consent", f"consent_type IN ({NEW_CONSENTS})"
    )


def downgrade() -> None:
    op.execute("DELETE FROM consent WHERE consent_type = 'model_improvement'")
    op.drop_constraint(op.f("ck_consent_consent_type"), "consent", type_="check")
    op.create_check_constraint(
        op.f("ck_consent_consent_type"), "consent", f"consent_type IN ({OLD_CONSENTS})"
    )
    op.drop_constraint(op.f("ck_message_route"), "message", type_="check")
    op.drop_column("message", "suggested_actions")
    op.drop_column("message", "route")
