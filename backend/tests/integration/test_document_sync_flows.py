"""SA-50 : scénarios de bout en bout de la synchronisation documents → base vectorielle.

Chaîne complète, sans intervention manuelle autre que les décisions du responsable :
services du cycle de vie (SA-41 `workflow.py`, SA-42 `core.py`) → changements enregistrés
(SA-48) → worker (SA-49, une passe `run_once`) → passages PostgreSQL + vecteurs Chroma (SA-46)
→ ce qui est citable (`v_searchable_chunk`). Relance et expiration : SA-50 (`recovery.py`).

Base db-test (transaction annulée), Chroma de test (préfixe unique, collections supprimées),
stockage local temporaire ; extraction, découpage et embedding remplacés par les doublures de
`tests/rag/doubles.py` ; documents de test générés.
"""

from __future__ import annotations

from datetime import timedelta

import pytest
from sqlalchemy import func, select

from app.core.errors import AppError
from app.core.security import CurrentUser, Role
from app.jobs.worker import PassReport
from app.models import (
    DocumentChunk,
    DocumentVersion,
    EmbeddingModel,
    Job,
    StatusHistory,
    SyncJob,
)
from app.rag.indexing import (
    chunk_uuid,
    citable_version_ids,
    model_ref,
    search_citable_passages,
)
from app.services.catalogue.publication import today_tunis
from app.services.documents.changes import ACTIVE_JOB_STATUSES, DocumentChange, record_change
from app.services.documents.recovery import (
    RetryRefusal,
    expire_versions,
    retry_document_failures,
    retry_sync_job,
)
from app.services.documents.workflow import discard_draft, publish_version, withdraw_document
from tests.jobs.helpers import WorkerEnv, guide_text

pytestmark = [pytest.mark.db, pytest.mark.chroma]


async def run(env: WorkerEnv) -> PassReport:
    """Une passe du worker, puis le cache de la session du test est vidé (état relu en base)."""
    report = await env.run()
    env.session.expire_all()
    await env.session.refresh(env.model)  # relu tout de suite : utilisé par les lectures
    return report


def lead(env: WorkerEnv) -> CurrentUser:
    w = env.world
    return CurrentUser(id=w.lead_a, roles=frozenset({Role.IIT_ACADEMIC_LEAD}), institution_id=w.iit)


async def citable(env: WorkerEnv, document_id) -> set:
    return set(await citable_version_ids(env.session, document_ids=[document_id]))


async def jobs_of(env: WorkerEnv, version_id, *statuses: str) -> int:
    query = (
        select(func.count())
        .select_from(Job)
        .join(SyncJob, SyncJob.job_id == Job.id)
        .where(SyncJob.document_version_id == version_id)
    )
    if statuses:
        query = query.where(Job.status.in_(statuses))
    return await env.session.scalar(query)


async def expected_ids(env: WorkerEnv, version_id, n: int) -> set[str]:
    """Identifiants déterministes attendus (uuid5 de version, modèle, rang, SA-46)."""
    model_id = await env.session.scalar(select(EmbeddingModel.id).where(EmbeddingModel.is_active))
    return {str(chunk_uuid(version_id, model_id, i)) for i in range(n)}


async def chunk_ids(env: WorkerEnv, version_id) -> set[str]:
    rows = await env.session.scalars(
        select(DocumentChunk.id).where(DocumentChunk.document_version_id == version_id)
    )
    return {str(i) for i in rows}


async def test_nouvelle_version_remplace_les_anciens_passages(worker_env: WorkerEnv):
    env = worker_env
    doc = await env.document()
    doc_id = doc.id
    v1, _ = await env.version(doc, guide_text("v1", 3), 1)
    v1_id = v1.id
    await run(env)
    assert await env.index_status(v1_id) == "indexed"
    await publish_version(env.session, lead(env), doc_id, v1_id)
    assert await citable(env, doc_id) == {v1_id}

    # Modification : nouvelle version (4 paragraphes), indexée puis publiée.
    v2, _ = await env.version(doc, guide_text("v2", 4), 2)
    v2_id = v2.id
    await run(env)
    assert await citable(env, doc_id) == {v1_id}  # v2 indexée mais pas encore publiée
    result = await publish_version(env.session, lead(env), doc_id, v2_id)
    assert [j.operation for j in result.sync_jobs] == ["delete"]
    await run(env)

    assert await env.index_status(v1_id) == "removed"
    assert await env.chunk_count(v1_id) == 0 and await env.vector_ids(v1_id) == set()
    assert await env.chunk_count(v2_id) == 4
    assert await env.vector_ids(v2_id) == await expected_ids(env, v2_id, 4)
    assert await citable(env, doc_id) == {v2_id}
    [query] = env.components.embedder.embed(["frais d'inscription"], is_query=True)
    hits = await search_citable_passages(
        env.session,
        env.store,
        query_embedding=query,
        model=model_ref(env.model),
        n_results=10,
    )
    assert {h.document_version_id for h in hits if h.document_id == doc_id} == {v2_id}
    # L'historique est conservé : v1 a son job d'indexation et son job de retrait.
    assert await jobs_of(env, v1_id) == 2


async def test_retrait_supprime_les_passages_qui_ne_sont_plus_jamais_cites(
    worker_env: WorkerEnv,
):
    env = worker_env
    doc = await env.document()
    doc_id = doc.id
    v1, _ = await env.version(doc, guide_text("retrait-v1", 3), 1)
    v1_id = v1.id
    await run(env)
    await publish_version(env.session, lead(env), doc_id, v1_id)
    v2, _ = await env.version(doc, guide_text("retrait-v2", 2), 2)  # brouillon indexé
    v2_id = v2.id
    await run(env)
    assert await citable(env, doc_id) == {v1_id}

    result = await withdraw_document(env.session, lead(env), doc_id, reason="Guide obsolète.")
    assert len(result.sync_jobs) == 2
    await run(env)

    for v_id in (v1_id, v2_id):
        assert await env.index_status(v_id) == "removed"
        assert await env.chunk_count(v_id) == 0
        assert await env.vector_ids(v_id) == set()
        # Jamais de suppression physique : la version existe toujours, archivée.
        row = await env.session.get(DocumentVersion, v_id, populate_existing=True)
        assert row is not None and row.publication_status == "archived"
    assert await citable(env, doc_id) == set()
    # Plus jamais cité : aucune relance ne peut réindexer un document retiré.
    old_upsert = await env.session.scalar(
        select(Job.id)
        .join(SyncJob, SyncJob.job_id == Job.id)
        .where(SyncJob.document_version_id == v1_id, SyncJob.operation == "upsert")
    )
    await env.session.execute(
        Job.__table__.update().where(Job.id == old_upsert).values(status="failed")
    )
    with pytest.raises(AppError) as exc:
        await retry_sync_job(
            env.session, job_id=old_upsert, institution_ids=None, requested_by=None
        )
    assert exc.value.details["reason"] == RetryRefusal.VERSION_ARCHIVED


async def test_brouillon_supprime_archive_et_desindexe(worker_env: WorkerEnv):
    env = worker_env
    doc = await env.document()
    doc_id = doc.id
    v1, _ = await env.version(doc, guide_text("brouillon", 2), 1)
    v1_id = v1.id
    await run(env)
    assert await env.chunk_count(v1_id) == 2
    await discard_draft(env.session, lead(env), doc_id, v1_id)
    await run(env)
    row = await env.session.get(DocumentVersion, v1_id, populate_existing=True)
    assert row is not None and row.publication_status == "archived"
    assert (row.index_status, await env.chunk_count(v1_id)) == ("removed", 0)
    assert await env.vector_ids(v1_id) == set()
    assert await jobs_of(env, v1_id) == 2  # historique conservé


async def test_echec_relance_indexe_sans_doublon(worker_env: WorkerEnv):
    env = worker_env
    doc = await env.document()
    doc_id = doc.id
    data = guide_text("relance", 3)
    # Fichier absent du stockage : erreur définitive, job `failed`, version `failed`.
    v1, job = await env.version(doc, data, 1, store_file=False)
    v1_id, job_id, key = v1.id, job.id, v1.storage_path
    v1_id = v1.id
    report = await run(env)
    assert report.statuses()[job_id] == "failed"
    assert await env.index_status(v1_id) == "failed"
    assert await env.chunk_count(v1_id) == 0

    # Le fichier est rétabli ; le responsable relance (deux fois : une seule relance créée).
    await env.storage.put(key, data, "application/pdf")
    first = await retry_sync_job(
        env.session, job_id=job_id, institution_ids={env.world.iit}, requested_by=env.world.lead_a
    )
    first_id = first.job.id
    await env.session.commit()
    with pytest.raises(AppError) as exc:
        await retry_sync_job(env.session, job_id=job_id, institution_ids=None, requested_by=None)
    assert exc.value.details["reason"] == RetryRefusal.ALREADY_RETRIED
    await env.session.rollback()
    batch = await retry_document_failures(
        env.session, document_id=doc_id, institution_ids=None, requested_by=None
    )
    assert batch.retried == []  # l'échec est déjà relancé
    await env.session.commit()
    assert await jobs_of(env, v1_id, *ACTIVE_JOB_STATUSES) == 1

    report = await run(env)
    assert report.statuses()[first_id] == "succeeded"
    assert await env.index_status(v1_id) == "indexed"
    ids = await expected_ids(env, v1_id, 3)
    assert await chunk_ids(env, v1_id) == ids
    assert await env.vector_ids(v1_id) == ids

    # Réindexation forcée (relance d'un job ancien, changement de modèle…) : mêmes passages.
    await record_change(
        env.session,
        document_version=await env.session.get(DocumentVersion, v1_id),
        change=DocumentChange.MANUAL_RETRY,
        requested_by=None,
    )
    await env.session.commit()
    await run(env)
    assert await chunk_ids(env, v1_id) == ids
    assert await env.vector_ids(v1_id) == ids
    assert await jobs_of(env, v1_id, *ACTIVE_JOB_STATUSES) == 0


async def test_version_echue_retiree_par_la_passe_d_expiration(worker_env: WorkerEnv):
    env = worker_env
    doc = await env.document()
    doc_id = doc.id
    v1, _ = await env.version(doc, guide_text("echeance", 2), 1)
    v1_id = v1.id
    await run(env)
    today = today_tunis()
    end = today + timedelta(days=30)
    await env.session.execute(
        DocumentVersion.__table__.update()
        .where(DocumentVersion.id == v1_id)
        .values(valid_from=today, valid_to=end)
    )
    await env.session.commit()
    await publish_version(env.session, lead(env), doc_id, v1_id)

    assert (await expire_versions(env.session)).queued == []  # pas encore échue
    report = await expire_versions(env.session, today=end)
    assert report.archived == [v1_id] and report.queued == [v1_id]
    await env.session.commit()
    await run(env)
    assert await env.index_status(v1_id) == "removed"
    assert await env.chunk_count(v1_id) == 0 and await env.vector_ids(v1_id) == set()
    # La version est archivée par le système (trace sans utilisateur).
    env.session.expire_all()
    version = await env.session.get(DocumentVersion, v1_id)
    assert version is not None and version.publication_status == "archived"
    actors = (
        await env.session.execute(
            select(StatusHistory.actor_type, StatusHistory.actor_user_id).where(
                StatusHistory.entity_id == v1_id, StatusHistory.to_status == "archived"
            )
        )
    ).all()
    assert [tuple(a) for a in actors] == [("system", None)]
    # Passe rejouée : rien de plus.
    again = await expire_versions(env.session, today=end + timedelta(days=1))
    assert again.archived == [] and again.queued == [] and await jobs_of(env, v1_id) == 2
