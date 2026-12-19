"""Tables du checkpointer LangGraph (ADR-07) : état persistant de chaque conversation.

`langgraph-checkpoint-postgres` crée normalement ses tables au démarrage (`setup()`), ce que le
rôle applicatif ne peut pas faire (pas de droit DDL, SA-4 §9.1). On les crée donc ici, avec le
rôle propriétaire. Le SQL est **figé** (copie des migrations 0 à 9 de la bibliothèque, version
3.3.0) et `checkpoint_migrations` est rempli : un éventuel `setup()` n'aurait rien à faire.
`CREATE INDEX CONCURRENTLY` devient un `CREATE INDEX` simple (Alembic est transactionnel).

Ces tables n'ont pas de modèle SQLAlchemy : `alembic/env.py` les exclut de la comparaison
(`alembic check`). `thread_id` = identifiant de la conversation (texte, sans clé étrangère).

Revision ID: 0008_langgraph_checkpoints
Revises: 0007_agent_feedback
"""

from __future__ import annotations

from collections.abc import Sequence

from alembic import op

revision: str = "0008_langgraph_checkpoints"
down_revision: str | Sequence[str] | None = "0007_agent_feedback"
branch_labels: str | Sequence[str] | None = None
depends_on: str | Sequence[str] | None = None

#: Tables gérées par LangGraph (exclues de `alembic check`, voir env.py).
TABLES = ("checkpoint_migrations", "checkpoints", "checkpoint_blobs", "checkpoint_writes")
#: Nombre de migrations de la bibliothèque appliquées (MIGRATIONS[0..9] de la version 3.3.0).
LIBRARY_MIGRATIONS = 10


def _if_role(role: str, sql: str) -> None:
    """Exécute `sql` seulement si le rôle SA-16 existe (base créée sans infra/db/init)."""
    sql = sql.replace("'", "''")
    op.execute(
        f"DO $$ BEGIN IF EXISTS (SELECT 1 FROM pg_roles WHERE rolname = '{role}') "
        f"THEN EXECUTE '{sql}'; END IF; END $$"
    )


def upgrade() -> None:
    op.execute("CREATE TABLE checkpoint_migrations (v INTEGER PRIMARY KEY)")
    op.execute(
        """
        CREATE TABLE checkpoints (
            thread_id TEXT NOT NULL,
            checkpoint_ns TEXT NOT NULL DEFAULT '',
            checkpoint_id TEXT NOT NULL,
            parent_checkpoint_id TEXT,
            type TEXT,
            checkpoint JSONB NOT NULL,
            metadata JSONB NOT NULL DEFAULT '{}',
            PRIMARY KEY (thread_id, checkpoint_ns, checkpoint_id)
        )
        """
    )
    op.execute(
        """
        CREATE TABLE checkpoint_blobs (
            thread_id TEXT NOT NULL,
            checkpoint_ns TEXT NOT NULL DEFAULT '',
            channel TEXT NOT NULL,
            version TEXT NOT NULL,
            type TEXT NOT NULL,
            blob BYTEA,
            PRIMARY KEY (thread_id, checkpoint_ns, channel, version)
        )
        """
    )
    op.execute(
        """
        CREATE TABLE checkpoint_writes (
            thread_id TEXT NOT NULL,
            checkpoint_ns TEXT NOT NULL DEFAULT '',
            checkpoint_id TEXT NOT NULL,
            task_id TEXT NOT NULL,
            idx INTEGER NOT NULL,
            channel TEXT NOT NULL,
            type TEXT,
            blob BYTEA NOT NULL,
            task_path TEXT NOT NULL DEFAULT '',
            PRIMARY KEY (thread_id, checkpoint_ns, checkpoint_id, task_id, idx)
        )
        """
    )
    op.execute("CREATE INDEX checkpoints_thread_id_idx ON checkpoints (thread_id)")
    op.execute("CREATE INDEX checkpoint_blobs_thread_id_idx ON checkpoint_blobs (thread_id)")
    op.execute("CREATE INDEX checkpoint_writes_thread_id_idx ON checkpoint_writes (thread_id)")
    op.execute(
        "INSERT INTO checkpoint_migrations (v) "
        f"SELECT generate_series(0, {LIBRARY_MIGRATIONS - 1})"
    )
    for table in TABLES:
        _if_role(
            "smartcampus_app",
            f"GRANT SELECT, INSERT, UPDATE, DELETE ON {table} TO smartcampus_app",
        )


def downgrade() -> None:
    for table in reversed(TABLES):
        op.execute(f"DROP TABLE IF EXISTS {table}")
