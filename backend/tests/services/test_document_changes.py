"""SA-48 : enregistrement des changements de documents (`job` + `sync_job`).

Base réelle db-test, transaction annulée à la fin de chaque test (fixtures de `tests/api`).
Documents et fichiers **de test** (aucun contenu réel ; seul le hachage est stocké).
"""

from __future__ import annotations

import hashlib
import uuid
from dataclasses import dataclass

import pytest
from sqlalchemy import func, select, text, update
from sqlalchemy.ext.asyncio import AsyncSession

from app.models.documents import Document, DocumentVersion, EmbeddingModel
from app.models.jobs import Job, SyncJob
from app.services.documents import changes
from app.services.documents.changes import (
    CHUNKER_VERSION,
    DocumentChange,
    record_change,
    record_document_change,
    record_document_withdrawal,
)
from tests.api.conftest import World

pytestmark = pytest.mark.db


async def ensure_active_model(session: AsyncSession) -> uuid.UUID:
    """Modèle d'embedding actif (celui de la base s'il existe, sinon une ligne de test)."""
    model_id = await session.scalar(select(EmbeddingModel.id).where(EmbeddingModel.is_active))
    if model_id is None:
        model = EmbeddingModel(
            name=f"modele-test-{uuid.uuid4().hex[:6]}",
            revision="test",
            dimension=8,
            is_active=True,
        )
        session.add(model)
        await session.flush()
        model_id = model.id
    return model_id


@dataclass
class Docs:
    """Fabrique de documents et de versions de test."""

    world: World
    session: AsyncSession

    async def document(self, institution: uuid.UUID | None = None) -> Document:
        doc = Document(
            code=f"DOC-{uuid.uuid4().hex[:8].upper()}",
            document_type="official_guide",
            title_fr="Guide de test",
            institution_id=institution or self.world.iit,
            owner_user_id=self.world.lead_a,
            created_by=self.world.lead_a,
        )
        self.session.add(doc)
        await self.session.flush()
        return doc

    async def version(self, doc: Document, number: int = 1) -> DocumentVersion:
        sha = hashlib.sha256(f"{doc.id}-{number}".encode()).hexdigest()
        version = DocumentVersion(
            document_id=doc.id,
            version_number=number,
            content_sha256=sha,
            storage_path=f"documents/{doc.id}/{uuid.uuid4()}",
            original_filename="guide-de-test.pdf",
            mime_type="application/pdf",
            size_bytes=1024,
            language="fr",
            created_by=self.world.lead_a,
        )
        self.session.add(version)
        await self.session.flush()
        return version


@pytest.fixture
async def docs(world: World, db_session: AsyncSession) -> Docs:
    await ensure_active_model(db_session)
    return Docs(world=world, session=db_session)


async def count_jobs(session: AsyncSession, version_id: uuid.UUID) -> int:
    return await session.scalar(
        select(func.count()).select_from(SyncJob).where(SyncJob.document_version_id == version_id)
    )


async def test_ajout_enregistre_job_et_historique(docs: Docs, db_session: AsyncSession):
    doc = await docs.document()
    v1 = await docs.version(doc)
    job = await record_document_change(
        db_session,
        document_version=v1,
        operation="upsert",
        trigger="version_created",
        requested_by=docs.world.lead_a,
    )
    assert job.job_type == "vector_sync"
    assert job.status == "queued"
    assert job.requested_by == docs.world.lead_a
    assert job.concurrency_key == f"document:{doc.id}"
    model_id = await ensure_active_model(db_session)
    assert job.dedup_key == f"vector_sync:{v1.id}:upsert:{model_id}:{CHUNKER_VERSION}"

    sync = await db_session.get(SyncJob, job.id)
    assert sync is not None
    assert (sync.document_id, sync.document_version_id) == (doc.id, v1.id)
    assert (sync.operation, sync.trigger) == ("upsert", "version_created")
    assert sync.embedding_model_id == model_id
    assert sync.chunker_version == CHUNKER_VERSION


async def test_meme_changement_deux_fois_un_seul_job_actif(docs: Docs, db_session: AsyncSession):
    doc = await docs.document()
    v1 = await docs.version(doc)
    kw = {"document_version": v1, "operation": "upsert", "requested_by": None}
    first = await record_document_change(db_session, trigger="version_created", **kw)
    again = await record_document_change(db_session, trigger="version_created", **kw)
    # Même opération sur la même version, autre déclencheur : toujours le même job actif.
    retry = await record_document_change(db_session, trigger="manual_retry", **kw)
    assert first.id == again.id == retry.id
    assert await count_jobs(db_session, v1.id) == 1


async def test_job_termine_autorise_un_nouvel_enregistrement(docs: Docs, db_session: AsyncSession):
    doc = await docs.document()
    v1 = await docs.version(doc)
    first = await record_change(
        db_session, document_version=v1, change=DocumentChange.VERSION_ADDED, requested_by=None
    )
    await db_session.execute(update(Job).where(Job.id == first.id).values(status="succeeded"))
    second = await record_change(
        db_session, document_version=v1, change=DocumentChange.MANUAL_RETRY, requested_by=None
    )
    assert second.id != first.id
    assert await count_jobs(db_session, v1.id) == 2  # l'historique garde les deux


async def test_upsert_et_delete_sont_deux_changements(docs: Docs, db_session: AsyncSession):
    doc = await docs.document()
    v1 = await docs.version(doc)
    up = await record_change(
        db_session, document_version=v1, change=DocumentChange.VERSION_ADDED, requested_by=None
    )
    down = await record_change(
        db_session,
        document_version=v1,
        change=DocumentChange.VERSION_ARCHIVED,
        requested_by=docs.world.lead_a,
    )
    assert up.id != down.id
    assert up.concurrency_key == down.concurrency_key  # traités dans l'ordre par le worker
    sync = await db_session.get(SyncJob, down.id)
    assert (sync.operation, sync.trigger) == ("delete", "archived")


async def test_nouvelle_version_est_un_nouveau_changement(docs: Docs, db_session: AsyncSession):
    doc = await docs.document()
    v1, v2 = await docs.version(doc, 1), await docs.version(doc, 2)
    j1 = await record_change(
        db_session, document_version=v1, change=DocumentChange.VERSION_ADDED, requested_by=None
    )
    j2 = await record_change(
        db_session, document_version=v2, change=DocumentChange.VERSION_ADDED, requested_by=None
    )
    assert j1.id != j2.id
    assert j1.dedup_key != j2.dedup_key


@pytest.mark.parametrize(
    ("change", "operation", "trigger"),
    [
        (DocumentChange.VERSION_ADDED, "upsert", "version_created"),
        (DocumentChange.VERSION_ARCHIVED, "delete", "archived"),
        (DocumentChange.VERSION_EXPIRED, "delete", "expired"),
        (DocumentChange.MODEL_CHANGED, "upsert", "model_changed"),
        (DocumentChange.MANUAL_RETRY, "upsert", "manual_retry"),
    ],
)
async def test_correspondance_evenement_operation(
    docs: Docs, db_session: AsyncSession, change, operation, trigger
):
    doc = await docs.document()
    v1 = await docs.version(doc)
    job = await record_change(db_session, document_version=v1, change=change, requested_by=None)
    sync = await db_session.get(SyncJob, job.id)
    assert (sync.operation, sync.trigger) == (operation, trigger)


async def test_retrait_du_document_un_delete_par_version_indexee(
    docs: Docs, db_session: AsyncSession
):
    doc = await docs.document()
    v1, v2, v3 = [await docs.version(doc, n) for n in (1, 2, 3)]
    v3.index_status = "removed"  # déjà retirée : rien à faire
    await db_session.flush()
    jobs = await record_document_withdrawal(
        db_session, document_id=doc.id, requested_by=docs.world.lead_a
    )
    assert len(jobs) == 2
    syncs = [await db_session.get(SyncJob, j.id) for j in jobs]
    assert [s.document_version_id for s in syncs] == [v1.id, v2.id]
    assert {(s.operation, s.trigger) for s in syncs} == {("delete", "archived")}
    # Rejouer le retrait ne crée rien de plus.
    again = await record_document_withdrawal(db_session, document_id=doc.id, requested_by=None)
    assert {j.id for j in again} == {j.id for j in jobs}


async def test_valeurs_inconnues_refusees(docs: Docs, db_session: AsyncSession):
    doc = await docs.document()
    v1 = await docs.version(doc)
    with pytest.raises(ValueError, match="operation"):
        await record_document_change(
            db_session,
            document_version=v1,
            operation="index",
            trigger="version_created",
            requested_by=None,
        )
    with pytest.raises(ValueError, match="trigger"):
        await record_document_change(
            db_session, document_version=v1, operation="upsert", trigger="publie", requested_by=None
        )


async def test_sans_modele_actif_le_changement_attend(docs: Docs, db_session: AsyncSession):
    """Sans modèle actif, dépôt et retrait sont enregistrés sans cible, sans doublon."""
    doc = await docs.document()
    v1 = await docs.version(doc)
    await db_session.execute(update(EmbeddingModel).values(is_active=False))
    for change in (DocumentChange.VERSION_ADDED, DocumentChange.VERSION_ARCHIVED):
        job = await record_change(db_session, document_version=v1, change=change, requested_by=None)
        again = await record_change(
            db_session, document_version=v1, change=change, requested_by=None
        )
        sync = await db_session.get(SyncJob, job.id)
        assert (job.status, sync.embedding_model_id, again.id) == ("queued", None, job.id)


async def test_annulation_de_l_appelant_efface_le_changement(docs: Docs, db_session: AsyncSession):
    """Pas de commit dans le service : si l'appelant annule, le changement disparaît."""
    doc = await docs.document()
    v1 = await docs.version(doc)
    await db_session.commit()  # point de sauvegarde : document et version conservés
    job = await record_change(
        db_session, document_version=v1, change=DocumentChange.VERSION_ADDED, requested_by=None
    )
    job_id, version_id = job.id, v1.id
    await db_session.rollback()
    assert await db_session.get(Job, job_id) is None
    assert await count_jobs(db_session, version_id) == 0


async def test_controle_differe_de_la_base_satisfait(docs: Docs, db_session: AsyncSession):
    """Le trigger différé « vector_sync ⇒ ligne sync_job » est vérifié tout de suite et passe."""
    doc = await docs.document()
    v1 = await docs.version(doc)
    await record_change(
        db_session, document_version=v1, change=DocumentChange.VERSION_ADDED, requested_by=None
    )
    await db_session.execute(text("SET CONSTRAINTS ALL IMMEDIATE"))  # lève si incohérent


async def test_historique_pagine_et_perimetre(docs: Docs, db_session: AsyncSession):
    iit_doc = await docs.document(docs.world.iit)
    isb_doc = await docs.document(docs.world.isb)
    for n in (1, 2, 3):
        v = await docs.version(iit_doc, n)
        await record_change(
            db_session, document_version=v, change=DocumentChange.VERSION_ADDED, requested_by=None
        )
    v_isb = await docs.version(isb_doc)
    await record_change(
        db_session, document_version=v_isb, change=DocumentChange.VERSION_ADDED, requested_by=None
    )

    filters = changes.SyncJobFilters(institution_ids={docs.world.iit}, document_id=iit_doc.id)
    rows, total = await changes.list_sync_jobs(db_session, filters, offset=0, limit=2)
    assert total == 3 and len(rows) == 2
    filters = changes.SyncJobFilters(institution_ids={docs.world.iit}, document_id=isb_doc.id)
    assert (await changes.list_sync_jobs(db_session, filters, offset=0, limit=20))[1] == 0
    # Hors périmètre : invisible ; admin (None) : visible.
    isb_job = (
        await changes.list_sync_jobs(
            db_session,
            changes.SyncJobFilters(institution_ids=None, document_id=isb_doc.id),
            offset=0,
            limit=1,
        )
    )[0][0][0]
    assert await changes.get_sync_job(db_session, isb_job.id, {docs.world.iit}) is None
    assert await changes.get_sync_job(db_session, isb_job.id, None) is not None
