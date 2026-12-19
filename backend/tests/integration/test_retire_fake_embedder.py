"""Retrait du faux embedder d'une base existante (`scripts/retire_fake_embedder.py`)."""

from __future__ import annotations

import pytest
from sqlalchemy import select, update

from app.jobs.worker import claim_next_job
from app.models import DocumentVersion, EmbeddingModel, Job, SyncJob
from app.rag.components import WAITING_FOR_COMPONENTS
from app.services.documents.changes import DocumentChange
from scripts.retire_fake_embedder import JobRunningError, retire_fake_embedders
from tests.jobs.helpers import WorkerEnv, guide_text

pytestmark = [pytest.mark.db, pytest.mark.chroma]


async def test_base_de_dev_remise_en_attente_du_vrai_modele(worker_env: WorkerEnv) -> None:
    env = worker_env  # modèle actif : `fake-hash-embedder`, comme une base d'avant le 18/12
    alive, _ = await env.version(await env.document(), guide_text("VIVANT"))
    archived, _ = await env.version(await env.document(), guide_text("RETIRE"))
    await env.run()
    await env.session.execute(
        update(DocumentVersion)
        .where(DocumentVersion.id == archived.id)
        .values(publication_status="archived")
    )
    pending, upsert = await env.version(await env.document(), guide_text("ATTENTE"))
    await env.session.commit()
    assert len(await env.vector_ids(alive.id)) == 3

    report = await retire_fake_embedders(env.session, env.store)
    await env.session.commit()
    assert (report.deactivated, report.chunks_deleted) == (1, 6)
    assert (report.versions_requeued, report.jobs_detached) == (1, 1)
    assert await env.session.scalar(select(EmbeddingModel).where(EmbeddingModel.is_active)) is None
    assert await env.index_status(alive.id) == "not_indexed"
    assert await env.index_status(archived.id) == "removed"
    assert await env.vector_ids(alive.id) == set()
    waiting = await env.session.scalars(
        select(SyncJob.document_version_id)
        .join(Job, Job.id == SyncJob.job_id)
        .where(
            Job.status == "queued",
            SyncJob.embedding_model_id.is_(None),
            SyncJob.document_version_id.in_([alive.id, archived.id, pending.id]),
        )
    )
    assert set(waiting) == {alive.id, pending.id}

    # Rien n'est traité sans modèle, et un second passage ne change rien.
    assert (await env.run(components=None)).upsert_paused == WAITING_FOR_COMPONENTS
    assert (await env.job(upsert.id)).attempts == 0
    second = await retire_fake_embedders(env.session, env.store)
    assert (second.deactivated, second.versions_requeued, second.jobs_detached) == (0, 0, 0)


async def test_refuse_si_un_job_est_en_cours(worker_env: WorkerEnv) -> None:
    env = worker_env
    version, _ = await env.version(await env.document(), guide_text("ENCOURS"))
    await env.change(version, DocumentChange.VERSION_ARCHIVED)
    assert await claim_next_job(env.session_factory, env.config()) is not None
    with pytest.raises(JobRunningError):
        await retire_fake_embedders(env.session, env.store)
