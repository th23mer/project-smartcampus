"""Changements de documents en attente d'un modèle d'embedding (SA-48, décision du 18/12/2026).

`sync_job.embedding_model_id` devient facultatif : un document peut être déposé ou retiré avant
l'arrivée d'un modèle réel. Le job reste en file ; le worker inscrit le modèle utilisé au moment
du traitement.

Revision ID: 0011_sync_job_waiting_model
Revises: 0010_agent_tool_config
"""

from __future__ import annotations

from collections.abc import Sequence

from alembic import op

revision: str = "0011_sync_job_waiting_model"
down_revision: str | Sequence[str] | None = "0010_agent_tool_config"
branch_labels: str | Sequence[str] | None = None
depends_on: str | Sequence[str] | None = None


def upgrade() -> None:
    op.alter_column("sync_job", "embedding_model_id", nullable=True)


def downgrade() -> None:
    # Échoue s'il reste des changements sans modèle : aucune ligne d'historique n'est supprimée.
    op.alter_column("sync_job", "embedding_model_id", nullable=False)
