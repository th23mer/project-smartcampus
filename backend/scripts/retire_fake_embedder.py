"""Retirer d'une base existante les modèles d'embedding qui ne sont pas réels (18/12/2026).

Jusqu'au 18/12/2026, le développement indexait avec `fake-hash-embedder` (hachage de mots, aucun
modèle). Ce script remet une telle base en état d'attente du vrai modèle, en une transaction :

1. désactive `fake-hash-embedder` et `BAAI/bge-m3@provisoire-sa18` (révision provisoire, pas une
   vraie révision) ; les lignes restent, désactivées, pour l'historique des jobs ;
2. supprime les passages et les vecteurs calculés avec eux : ces versions ne sont plus
   `indexed`, donc plus publiables ni citables ;
3. remet en file une indexation par version encore en vie, et détache les jobs en attente du
   faux modèle : le worker les traitera quand un modèle réel sera actif.

Une version déjà publiée reste publiée, mais n'est plus citée avant sa réindexation. Idempotent.
Arrêter le worker avant (`docker compose stop worker`). Chroma doit répondre : sinon rien n'est
écrit. Lancement (depuis `backend/`) :

    uv run python scripts/retire_fake_embedder.py
"""

from __future__ import annotations

import asyncio
import sys
from dataclasses import dataclass
from pathlib import Path

BACKEND_DIR = Path(__file__).resolve().parent.parent
if str(BACKEND_DIR) not in sys.path:
    sys.path.insert(0, str(BACKEND_DIR))

from sqlalchemy import and_, delete, or_, select  # noqa: E402
from sqlalchemy.ext.asyncio import AsyncSession  # noqa: E402

from app.models import (  # noqa: E402
    Document,
    DocumentChunk,
    DocumentVersion,
    EmbeddingModel,
    Job,
    SyncJob,
)
from app.rag.indexing import model_ref  # noqa: E402
from app.rag.vector_store import VectorKind, VectorStore  # noqa: E402
from app.services.documents.changes import (  # noqa: E402
    ACTIVE_JOB_STATUSES,
    DocumentChange,
    build_dedup_key,
    record_change,
)

#: Modèles à retirer : le faux embedder (toutes révisions) et la révision provisoire du seed.
UNREAL_MODELS = or_(
    EmbeddingModel.name == "fake-hash-embedder",
    and_(EmbeddingModel.name == "BAAI/bge-m3", EmbeddingModel.revision == "provisoire-sa18"),
)


class JobRunningError(RuntimeError):
    """Un job utilise encore un modèle à retirer : le worker doit être arrêté."""


@dataclass
class RetireReport:
    deactivated: int = 0
    chunks_deleted: int = 0
    versions_requeued: int = 0
    jobs_detached: int = 0


async def retire_fake_embedders(session: AsyncSession, store: VectorStore) -> RetireReport:
    """Applique le retrait dans la transaction de l'appelant (sans commit)."""
    report = RetireReport()
    models = (await session.scalars(select(EmbeddingModel).where(UNREAL_MODELS))).all()
    if not models:
        return report
    model_ids = [m.id for m in models]

    pending = (
        await session.execute(
            select(Job, SyncJob)
            .join(SyncJob, SyncJob.job_id == Job.id)
            .where(Job.status.in_(ACTIVE_JOB_STATUSES), SyncJob.embedding_model_id.in_(model_ids))
            .order_by(Job.created_at, Job.id)
            .with_for_update(of=Job)
            .execution_options(populate_existing=True)
        )
    ).all()
    if any(job.status == "running" for job, _ in pending):
        raise JobRunningError("Un job d'indexation est en cours : arrêter le worker d'abord.")

    for model in models:
        report.deactivated += model.is_active
        model.is_active = False
    await session.flush()

    for job, sync in pending:
        key = build_dedup_key(
            document_version_id=sync.document_version_id,
            operation=sync.operation,
            embedding_model_id=None,
        )
        duplicate = await session.scalar(
            select(Job.id).where(Job.dedup_key == key, Job.status.in_(ACTIVE_JOB_STATUSES))
        )
        if duplicate is not None:  # le même changement attend déjà le modèle
            job.status = "cancelled"
        else:
            job.dedup_key, sync.embedding_model_id = key, None
            report.jobs_detached += 1
        await session.flush()

    for model in models:
        version_ids = await session.scalars(
            select(DocumentChunk.document_version_id)
            .where(DocumentChunk.embedding_model_id == model.id)
            .distinct()
        )
        for version_id in version_ids.all():
            await store.delete(
                VectorKind.CHUNK, model_ref(model), where={"document_version_id": str(version_id)}
            )
    deleted = await session.execute(
        delete(DocumentChunk).where(DocumentChunk.embedding_model_id.in_(model_ids))
    )
    report.chunks_deleted = deleted.rowcount or 0

    rows = (
        await session.execute(
            select(DocumentVersion, Document)
            .join(Document, Document.id == DocumentVersion.document_id)
            .where(DocumentVersion.indexed_model_id.in_(model_ids))
            .execution_options(populate_existing=True)
        )
    ).all()
    for version, document in rows:
        alive = version.publication_status != "archived" and document.archived_at is None
        version.indexed_model_id, version.indexed_at = None, None
        if version.index_status != "removed":
            version.index_status = "not_indexed" if alive else "removed"
        await session.flush()
        if alive:
            await record_change(
                session,
                document_version=version,
                change=DocumentChange.MODEL_CHANGED,
                requested_by=None,
            )
            report.versions_requeued += 1
    return report


async def main() -> int:
    from app.core.config import get_settings
    from app.core.db import dispose_engine, get_sessionmaker

    try:
        store = await VectorStore.connect(get_settings())
        async with get_sessionmaker()() as session, session.begin():
            report = await retire_fake_embedders(session, store)
    except JobRunningError as exc:
        print(f"ERREUR (aucune modification écrite) : {exc}", file=sys.stderr)
        return 1
    finally:
        await dispose_engine()
    print(
        f"Modèles désactivés : {report.deactivated} ; passages supprimés : "
        f"{report.chunks_deleted} ; versions remises en file : {report.versions_requeued} ; "
        f"jobs détachés : {report.jobs_detached}."
    )
    return 0


if __name__ == "__main__":
    sys.exit(asyncio.run(main()))
