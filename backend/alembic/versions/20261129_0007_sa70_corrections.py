"""Corrections des données extraites des pièces d'équivalence (SA-70)."""

import sqlalchemy as sa
from sqlalchemy.dialects import postgresql

from alembic import op

revision = "0007_sa70_corrections"
down_revision = "0006_refresh_token"
branch_labels = None
depends_on = None


def upgrade() -> None:
    op.add_column(
        "candidate_attachment",
        sa.Column("equivalence_corrections", postgresql.JSONB(), nullable=True),
    )


def downgrade() -> None:
    op.drop_column("candidate_attachment", "equivalence_corrections")
