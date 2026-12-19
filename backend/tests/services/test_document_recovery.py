"""SA-50 : relance des traitements en échec, relance groupée et expiration des versions.

Base réelle db-test, transaction annulée à la fin de chaque test (fixtures de `tests/api`),
sauf le test de concurrence qui valide ses données sur des connexions séparées puis les
efface. Documents de test (aucun contenu réel).
"""

from __future__ import annotations

import asyncio
import hashlib
import os
import uuid
from datetime import UTC, date, datetime, timedelta

import psycopg
import pytest
from sqlalchemy import func, select, update
from sqlalchemy.ext.asyncio import AsyncSession, create_async_engine
from sqlalchemy.pool import NullPool

from app.core.errors import AppError, ErrorCode
from app.models.audit import StatusHistory
from app.models.documents import Document, DocumentVersion
from app.models.jobs import Job, SyncJob
from app.services.documents.changes import (
    ACTIVE_JOB_STATUSES,
    DocumentChange,
    record_change,
)
from app.services.documents.recovery import (
    RETRIED_BY_KEY,
    RetryRefusal,
    expire_versions,
    latest_failures,
    retry_document_failures,
    retry_sync_job,
)
from tests.api.conftest import World
from tests.conftest import plain_url
from tests.services.test_document_changes import Docs, ensure_active_model

pytestmark = pytest.mark.db

TODAY = date(2027, 3, 1)


@pytest.fixture
async def docs(world: World, db_session: AsyncSession) -> Docs:
    await ensure_active_model(db_session)
    return Docs(world=world, session=db_session)


async def fail(session: AsyncSession, job: Job, status: str = "failed") -> Job:
    """Pose en base l'état final d'un job, sans lancer le worker (échec définitif par défaut)."""
    await session.execute(
        update(Job)
        .where(Job.id == job.id)
        .values(
            status=status,
            attempts=5,
            last_error="Délai dépassé (test)",
            # `now()` est l'heure de la transaction : on date chaque job comme s'il venait
            # d'une transaction distincte (ordre réel de l'historique).
            created_at=func.clock_timestamp(),
        )
    )
    await session.refresh(job)
    return job


async def change(session: AsyncSession, version: DocumentVersion, what: DocumentChange) -> Job:
    return await record_change(session, document_version=version, change=what, requested_by=None)


async def sync_count(session: AsyncSession, version_id: uuid.UUID, *statuses: str) -> int:
    query = (
        select(func.count())
        .select_from(Job)
        .join(SyncJob, SyncJob.job_id == Job.id)
        .where(SyncJob.document_version_id == version_id)
    )
    if statuses:
        query = query.where(Job.status.in_(statuses))
    return await session.scalar(query)


async def retry(session: AsyncSession, job_id: uuid.UUID, scope=None, who=None):
    return await retry_sync_job(session, job_id=job_id, institution_ids=scope, requested_by=who)


def reason(exc: pytest.ExceptionInfo[AppError]) -> str:
    assert exc.value.code == ErrorCode.INVALID_STATUS_TRANSITION
    assert exc.value.http_status == 409
    return exc.value.details["reason"]


# --- Relance d'un job -------------------------------------------------------------------------


async def test_relance_cree_un_nouveau_job_et_garde_l_historique(
    docs: Docs, db_session: AsyncSession
):
    doc = await docs.document()
    v1 = await docs.version(doc)
    failed = await fail(db_session, await change(db_session, v1, DocumentChange.VERSION_ADDED))

    result = await retry(db_session, failed.id, who=docs.world.lead_a)

    assert result.created and result.job.id != failed.id
    assert result.job.status == "queued" and result.job.requested_by == docs.world.lead_a
    assert (result.sync.operation, result.sync.trigger) == ("upsert", "manual_retry")
    assert result.sync.document_version_id == v1.id
    assert result.job.payload["retry_of"] == str(failed.id)
    # L'ancien job reste en échec dans l'historique et pointe vers sa relance.
    await db_session.refresh(failed)
    assert failed.status == "failed"
    assert failed.result[RETRIED_BY_KEY] == str(result.job.id)
    assert await sync_count(db_session, v1.id) == 2


async def test_relance_d_un_retrait_garde_l_operation_delete(docs: Docs, db_session: AsyncSession):
    doc = await docs.document()
    v1 = await docs.version(doc)
    failed = await fail(db_session, await change(db_session, v1, DocumentChange.VERSION_ARCHIVED))
    result = await retry(db_session, failed.id)
    assert (result.sync.operation, result.sync.trigger) == ("delete", "manual_retry")


async def test_relance_d_un_job_annule(docs: Docs, db_session: AsyncSession):
    doc = await docs.document()
    v1 = await docs.version(doc)
    cancelled = await fail(
        db_session, await change(db_session, v1, DocumentChange.VERSION_ADDED), "cancelled"
    )
    assert (await retry(db_session, cancelled.id)).created


async def test_deux_relances_du_meme_job_une_seule_cree(docs: Docs, db_session: AsyncSession):
    doc = await docs.document()
    v1 = await docs.version(doc)
    failed = await fail(db_session, await change(db_session, v1, DocumentChange.VERSION_ADDED))
    first = await retry(db_session, failed.id)
    with pytest.raises(AppError) as exc:
        await retry(db_session, failed.id)
    assert reason(exc) == RetryRefusal.ALREADY_RETRIED
    assert exc.value.details["retry_job_id"] == str(first.job.id)
    assert await sync_count(db_session, v1.id, *ACTIVE_JOB_STATUSES) == 1


async def test_deux_echecs_relances_un_seul_job_actif(docs: Docs, db_session: AsyncSession):
    """Deux échecs successifs de la même (version, opération) : un seul job actif (dedup_key)."""
    doc = await docs.document()
    v1 = await docs.version(doc)
    old = await fail(db_session, await change(db_session, v1, DocumentChange.VERSION_ADDED))
    newer = await fail(db_session, await change(db_session, v1, DocumentChange.MODEL_CHANGED))
    first = await retry(db_session, newer.id)
    second = await retry(db_session, old.id)
    assert first.created and not second.created
    assert first.job.id == second.job.id
    assert await sync_count(db_session, v1.id, *ACTIVE_JOB_STATUSES) == 1


@pytest.mark.parametrize("status", ["queued", "running", "retry_wait", "succeeded", "skipped"])
async def test_seul_un_echec_peut_etre_relance(docs: Docs, db_session: AsyncSession, status: str):
    doc = await docs.document()
    v1 = await docs.version(doc)
    job = await change(db_session, v1, DocumentChange.VERSION_ADDED)
    await db_session.execute(update(Job).where(Job.id == job.id).values(status=status))
    with pytest.raises(AppError) as exc:
        await retry(db_session, job.id)
    assert reason(exc) == RetryRefusal.NOT_RETRYABLE_STATUS
    assert exc.value.details["current_status"] == status
    assert await sync_count(db_session, v1.id) == 1


async def test_pas_d_indexation_d_une_version_archivee(docs: Docs, db_session: AsyncSession):
    doc = await docs.document()
    v1 = await docs.version(doc)
    failed = await fail(db_session, await change(db_session, v1, DocumentChange.VERSION_ADDED))
    doc.archived_at = datetime.now(UTC)
    await db_session.flush()
    with pytest.raises(AppError) as exc:
        await retry(db_session, failed.id)
    assert reason(exc) == RetryRefusal.VERSION_ARCHIVED


async def test_rien_a_relancer_si_deja_fait(docs: Docs, db_session: AsyncSession):
    model_id = await ensure_active_model(db_session)
    doc = await docs.document()
    v1, v2 = await docs.version(doc, 1), await docs.version(doc, 2)
    up = await fail(db_session, await change(db_session, v1, DocumentChange.VERSION_ADDED))
    down = await fail(db_session, await change(db_session, v2, DocumentChange.VERSION_ARCHIVED))
    v1.index_status, v1.indexed_model_id = "indexed", model_id
    v2.index_status = "removed"
    await db_session.flush()
    for job in (up, down):
        with pytest.raises(AppError) as exc:
            await retry(db_session, job.id)
        assert reason(exc) == RetryRefusal.ALREADY_DONE


async def test_hors_perimetre_ou_inconnu_404(docs: Docs, db_session: AsyncSession):
    doc = await docs.document(docs.world.iit)
    v1 = await docs.version(doc)
    failed = await fail(db_session, await change(db_session, v1, DocumentChange.VERSION_ADDED))
    for job_id, scope in ((failed.id, {docs.world.isb}), (uuid.uuid4(), None)):
        with pytest.raises(AppError) as exc:
            await retry(db_session, job_id, scope=scope)
        assert exc.value.code == ErrorCode.NOT_FOUND
    assert (await retry(db_session, failed.id, scope={docs.world.iit})).created


# --- Relance groupée ---------------------------------------------------------------------------


async def test_relance_groupee_des_derniers_echecs(docs: Docs, db_session: AsyncSession):
    doc = await docs.document()
    v1, v2, v3, v4 = [await docs.version(doc, n) for n in (1, 2, 3, 4)]
    up1 = await fail(db_session, await change(db_session, v1, DocumentChange.VERSION_ADDED))
    down2 = await fail(db_session, await change(db_session, v2, DocumentChange.VERSION_ARCHIVED))
    # v3 : échec puis réussite plus récente → l'échec est dépassé, rien à relancer.
    await fail(db_session, await change(db_session, v3, DocumentChange.VERSION_ADDED))
    await fail(db_session, await change(db_session, v3, DocumentChange.MODEL_CHANGED), "succeeded")
    # v4 : indexation en échec puis version archivée → refus motivé.
    up4 = await fail(db_session, await change(db_session, v4, DocumentChange.VERSION_ADDED))
    await db_session.execute(
        update(DocumentVersion)
        .where(DocumentVersion.id == v4.id)
        .values(publication_status="archived")
    )

    assert {j.id for j, _ in await latest_failures(db_session, doc.id)} == {
        up1.id,
        down2.id,
        up4.id,
    }
    report = await retry_document_failures(
        db_session, document_id=doc.id, institution_ids=None, requested_by=docs.world.admin
    )
    assert {r.failed_job_id for r in report.retried} == {up1.id, down2.id}
    assert report.skipped == [(up4.id, RetryRefusal.VERSION_ARCHIVED)]
    assert {(r.sync.document_version_id, r.sync.operation) for r in report.retried} == {
        (v1.id, "upsert"),
        (v2.id, "delete"),
    }
    # Rejouer : les échecs relancés ne le sont plus, aucun nouveau job.
    again = await retry_document_failures(
        db_session, document_id=doc.id, institution_ids=None, requested_by=None
    )
    assert again.retried == [] and [j for j, _ in again.skipped] == [up4.id]
    for v in (v1, v2):
        assert await sync_count(db_session, v.id, *ACTIVE_JOB_STATUSES) == 1


async def test_relance_groupee_hors_perimetre_404(docs: Docs, db_session: AsyncSession):
    doc = await docs.document(docs.world.isb)
    with pytest.raises(AppError) as exc:
        await retry_document_failures(
            db_session, document_id=doc.id, institution_ids={docs.world.iit}, requested_by=None
        )
    assert exc.value.code == ErrorCode.NOT_FOUND


# --- Expiration --------------------------------------------------------------------------------


async def published(
    docs: Docs, doc: Document, number: int, valid_from: date, valid_to: date | None
) -> DocumentVersion:
    version = await docs.version(doc, number)
    version.publication_status = "published"
    version.valid_from, version.valid_to = valid_from, valid_to
    version.published_by = docs.world.lead_a
    version.published_at = datetime(2026, 9, 1, tzinfo=UTC)
    version.index_status = "indexed"
    await docs.session.flush()
    return version


async def test_expiration_met_en_file_un_retrait_par_version_echue(
    docs: Docs, db_session: AsyncSession
):
    doc = await docs.document()
    old = await published(docs, doc, 1, date(2026, 9, 1), TODAY)  # borne exclue : échue
    current = await published(docs, doc, 2, TODAY, None)
    other = await docs.document()
    future = await published(docs, other, 1, date(2026, 9, 1), TODAY + timedelta(days=1))
    draft = await docs.version(other, 2)
    draft.valid_from, draft.valid_to = date(2026, 1, 1), date(2026, 2, 1)
    await db_session.flush()

    report = await expire_versions(db_session, today=TODAY)
    assert report.archived == [old.id] and report.queued == [old.id]
    assert {current.id, future.id, draft.id}.isdisjoint(report.queued)
    sync = (
        await db_session.scalars(select(SyncJob).where(SyncJob.document_version_id == old.id))
    ).one()
    assert (sync.operation, sync.trigger) == ("delete", "expired")

    # La version échue est archivée, avec une trace d'acteur « système » (aucun utilisateur).
    assert old.publication_status == "archived"
    assert (current.publication_status, future.publication_status) == ("published", "published")
    trace = (
        await db_session.scalars(
            select(StatusHistory).where(
                StatusHistory.entity_type == "document_version",
                StatusHistory.entity_id == old.id,
            )
        )
    ).one()
    assert (trace.from_status, trace.to_status) == ("published", "archived")
    assert (trace.actor_type, trace.actor_user_id, trace.requires_human) == (
        "system",
        None,
        False,
    )

    # Passe rejouée : version déjà archivée, rien de plus (aucun doublon de job ni de trace).
    again = await expire_versions(db_session, today=TODAY)
    assert again.archived == [] and again.queued == []
    assert await sync_count(db_session, old.id) == 1


async def test_expiration_ignore_les_versions_retirees_et_les_echecs(
    docs: Docs, db_session: AsyncSession
):
    doc = await docs.document()
    removed = await published(docs, doc, 1, date(2026, 1, 1), date(2026, 3, 1))
    removed.index_status = "removed"
    broken = await published(docs, doc, 2, date(2026, 3, 1), date(2026, 6, 1))
    await fail(db_session, await change(db_session, broken, DocumentChange.VERSION_EXPIRED))
    await db_session.flush()

    report = await expire_versions(db_session, today=TODAY)
    # Les deux sont archivées ; aucun nouveau retrait (déjà retiré, ou échec à relancer à la main).
    assert set(report.archived) == {removed.id, broken.id}
    assert removed.id not in report.queued and broken.id not in report.queued
    assert broken.id in report.waiting_manual_retry
    assert await sync_count(db_session, broken.id) == 1  # pas de relance automatique
    assert (removed.publication_status, broken.publication_status) == ("archived", "archived")


# --- Concurrence réelle : deux relances simultanées ---------------------------------------------


def _owner_url() -> str:
    url = os.environ.get("TEST_MIGRATION_DATABASE_URL")
    if not url:
        pytest.skip("TEST_MIGRATION_DATABASE_URL non définie")
    return plain_url(url)


@pytest.fixture
def committed_failure(api_migrated: str):
    """Document commun de test + version + job `failed`, **validés** (vus par deux connexions),
    effacés à la fin (rôle propriétaire)."""
    owner = _owner_url()
    tag = uuid.uuid4().hex[:8]
    with psycopg.connect(owner, autocommit=True) as db:
        user = db.execute(
            "INSERT INTO user_account (email, password_hash, full_name, account_type,"
            " account_status) VALUES (%s, 'x', 'Compte de test', 'staff', 'active') RETURNING id",
            (f"sa50-{tag}@test.local",),
        ).fetchone()[0]
        model = db.execute("SELECT id FROM embedding_model WHERE is_active").fetchone()
        created_model = model is None
        if created_model:
            model = db.execute(
                "INSERT INTO embedding_model (name, revision, dimension, is_active)"
                " VALUES (%s, 'test', 8, true) RETURNING id",
                (f"modele-sa50-{tag}",),
            ).fetchone()
        document = db.execute(
            "INSERT INTO document (code, document_type, title_fr, owner_user_id, created_by)"
            " VALUES (%s, 'faq', 'FAQ de test', %s, %s) RETURNING id",
            (f"SA50-{tag.upper()}", user, user),
        ).fetchone()[0]
        version = db.execute(
            "INSERT INTO document_version (document_id, version_number, content_sha256,"
            " storage_path, original_filename, mime_type, size_bytes, language, created_by)"
            " VALUES (%s, 1, %s, %s, 'faq.pdf', 'application/pdf', 10, 'fr', %s) RETURNING id",
            (document, hashlib.sha256(tag.encode()).hexdigest(), f"sa50/{tag}.pdf", user),
        ).fetchone()[0]
        with db.transaction():
            job = db.execute(
                "INSERT INTO job (job_type, status, attempts, dedup_key, concurrency_key)"
                " VALUES ('vector_sync', 'failed', 5, %s, %s) RETURNING id",
                (f"sa50:{tag}", f"document:{document}"),
            ).fetchone()[0]
            db.execute(
                "INSERT INTO sync_job (job_id, document_id, document_version_id, operation,"
                " trigger, embedding_model_id, chunker_version)"
                " VALUES (%s, %s, %s, 'upsert', 'version_created', %s, 'chunker-v1')",
                (job, document, version, model[0]),
            )
    try:
        yield {"job": job, "version": version, "user": user}
    finally:
        with psycopg.connect(owner, autocommit=True) as db:
            db.execute(
                "DELETE FROM job WHERE id IN (SELECT job_id FROM sync_job WHERE document_id = %s)",
                (document,),
            )
            db.execute("DELETE FROM document_version WHERE document_id = %s", (document,))
            db.execute("DELETE FROM document WHERE id = %s", (document,))
            db.execute("DELETE FROM user_account WHERE id = %s", (user,))
            if created_model:
                db.execute("DELETE FROM embedding_model WHERE id = %s", (model[0],))


async def test_deux_relances_simultanees_un_seul_nouveau_job(
    api_migrated: str, committed_failure: dict
):
    engine = create_async_engine(api_migrated, poolclass=NullPool)

    async def attempt() -> str:
        async with AsyncSession(engine, expire_on_commit=False) as session:
            try:
                result = await retry(session, committed_failure["job"])
                await asyncio.sleep(0.2)  # garde le verrou : l'autre relance attend
                await session.commit()
                return f"ok:{result.job.id}"
            except AppError as exc:
                await session.rollback()
                return f"refus:{exc.details['reason']}"

    try:
        outcomes = await asyncio.gather(attempt(), attempt())
        async with AsyncSession(engine) as session:
            active = await sync_count(session, committed_failure["version"], *ACTIVE_JOB_STATUSES)
            total = await sync_count(session, committed_failure["version"])
    finally:
        await engine.dispose()
    assert sorted(o.split(":")[0] for o in outcomes) == ["ok", "refus"]
    assert f"refus:{RetryRefusal.ALREADY_RETRIED}" in outcomes
    assert (active, total) == (1, 2)
