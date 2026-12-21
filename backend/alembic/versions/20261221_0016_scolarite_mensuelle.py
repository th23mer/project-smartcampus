"""Scolarité annoncée par mois sur une grille de frais.

- `fee_schedule.monthly_tuition_fee` et `tuition_months` : la saisie d'origine (« 667 DT pendant
  9 mois ») ; `annual_tuition_fee` reste le montant annuel, égal au produit des deux.

Les grilles existantes gardent NULL dans les deux colonnes : scolarité annoncée par an.

Revision ID: 0016_scolarite_mensuelle
Revises: 0015_rapport_qcm
"""

from __future__ import annotations

from collections.abc import Sequence

import sqlalchemy as sa

from alembic import op

revision: str = "0016_scolarite_mensuelle"
down_revision: str | Sequence[str] | None = "0015_rapport_qcm"
branch_labels: str | Sequence[str] | None = None
depends_on: str | Sequence[str] | None = None

CHECKS = {
    "monthly_pair": "(monthly_tuition_fee IS NULL) = (tuition_months IS NULL)",
    "monthly_tuition_fee": "monthly_tuition_fee > 0",
    "tuition_months": "tuition_months BETWEEN 1 AND 12",
    "monthly_total": (
        "monthly_tuition_fee IS NULL "
        "OR annual_tuition_fee = monthly_tuition_fee * tuition_months"
    ),
}


def upgrade() -> None:
    op.add_column("fee_schedule", sa.Column("monthly_tuition_fee", sa.Numeric(12, 3)))
    op.add_column("fee_schedule", sa.Column("tuition_months", sa.SmallInteger()))
    for name, condition in CHECKS.items():
        op.create_check_constraint(op.f(f"ck_fee_schedule_{name}"), "fee_schedule", condition)


def downgrade() -> None:
    for name in reversed(CHECKS):
        op.drop_constraint(op.f(f"ck_fee_schedule_{name}"), "fee_schedule", type_="check")
    op.drop_column("fee_schedule", "tuition_months")
    op.drop_column("fee_schedule", "monthly_tuition_fee")
