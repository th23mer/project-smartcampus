"""Outils de test du worker d'indexation (SA-49), réutilisables par SA-50.

`WorkerEnv` : documents et versions de test (fichiers texte générés, aucun document réel),
changements enregistrés par `record_change` (SA-48), passes du worker (`run_once`) sur la
connexion du test, lectures de l'état (job, version, passages, vecteurs Chroma).
"""

from __future__ import annotations

import hashlib
import uuid
from dataclasses import dataclass
from pathlib import Path
from typing import Any

import pytest
from sqlalchemy import func, select, update
from sqlalchemy.ext.asyncio import AsyncConnection, AsyncSession

from app.core.storage import FileStorage, LocalFileStorage
from app.jobs.worker import PassReport, WorkerConfig, run_once
from app.models import Document, DocumentChunk, DocumentVersion, EmbeddingModel, Job, SyncJob
from app.rag.components import RagComponents
from app.rag.indexing import model_ref
from app.rag.vector_store import VectorKind, VectorStore
from app.services.documents.changes import DocumentChange, record_change
from tests.api.conftest import World, _session
from tests.rag.doubles import double_components

PDF = "application/pdf"


def guide_text(marker: str, paragraphs: int = 3) -> bytes:
    """Petit guide de test (texte UTF-8, lu par la doublure), un paragraphe par ligne."""
    body = "\n\n".join(
        f"Paragraphe {i} du guide de test {marker} : frais d'inscription et calendrier."
        for i in range(1, paragraphs + 1)
    )
    return f"# DOCUMENT DE TEST, guide {marker}\n\n{body}\n".encode()


@dataclass
class WorkerEnv:
    conn: AsyncConnection
    session: AsyncSession
    world: World
    store: VectorStore
    storage: FileStorage
    model: EmbeddingModel
    components: RagComponents

    def session_factory(self) -> AsyncSession:
        """Sessions du worker : liées à la connexion du test (commit = savepoint)."""
        return _session(self.conn)

    def config(self, worker_id: str = "worker-test-a", **kw: Any) -> WorkerConfig:
        return WorkerConfig(worker_id=worker_id, **kw)

    async def run(self, worker_id: str = "worker-test-a", **kw: Any) -> PassReport:
        """Une passe du worker (lire ensuite l'état avec `job()`, `index_status()`…)."""
        await self.session.commit()
        report = await run_once(
            session_factory=self.session_factory,
            store=self.store,
            storage=kw.pop("storage", self.storage),
            components=kw.pop("components", self.components),
            config=self.config(worker_id),
            **kw,
        )
        return report

    # -- données --

    async def document(self) -> Document:
        doc = Document(
            code=f"DOC-{uuid.uuid4().hex[:8].upper()}",
            document_type="official_guide",
            title_fr="Guide de test",
            institution_id=self.world.iit,
            owner_user_id=self.world.lead_a,
            created_by=self.world.lead_a,
        )
        self.session.add(doc)
        await self.session.flush()
        return doc

    async def version(
        self,
        doc: Document,
        data: bytes,
        number: int = 1,
        *,
        store_file: bool = True,
        change: DocumentChange | None = DocumentChange.VERSION_ADDED,
    ) -> tuple[DocumentVersion, Job | None]:
        """Version + fichier dans le stockage + changement enregistré (job + sync_job)."""
        version_id = uuid.uuid4()
        key = f"documents/{doc.id}/{version_id}.pdf"
        if store_file:
            await self.storage.put(key, data, PDF)
        version = DocumentVersion(
            id=version_id,
            document_id=doc.id,
            version_number=number,
            content_sha256=hashlib.sha256(data).hexdigest(),
            storage_path=key,
            original_filename="guide-de-test.pdf",
            mime_type=PDF,
            size_bytes=len(data),
            language="fr",
            created_by=self.world.lead_a,
        )
        self.session.add(version)
        await self.session.flush()
        job = None
        if change is not None:
            job = await record_change(
                self.session, document_version=version, change=change, requested_by=None
            )
        await self.session.commit()
        return version, job

    async def change(self, version: DocumentVersion, change: DocumentChange) -> Job:
        job = await record_change(
            self.session, document_version=version, change=change, requested_by=None
        )
        await self.session.commit()
        return job

    # -- lectures --

    async def job(self, job_id: uuid.UUID) -> Job:
        job = await self.session.scalar(
            select(Job).where(Job.id == job_id).execution_options(populate_existing=True)
        )
        assert job is not None
        return job

    async def sync(self, job_id: uuid.UUID) -> SyncJob:
        sync = await self.session.scalar(
            select(SyncJob)
            .where(SyncJob.job_id == job_id)
            .execution_options(populate_existing=True)
        )
        assert sync is not None
        return sync

    async def index_status(self, version_id: uuid.UUID) -> str:
        return await self.session.scalar(
            select(DocumentVersion.index_status).where(DocumentVersion.id == version_id)
        )

    async def chunk_count(self, version_id: uuid.UUID) -> int:
        return await self.session.scalar(
            select(func.count())
            .select_from(DocumentChunk)
            .where(DocumentChunk.document_version_id == version_id)
        )

    async def vector_ids(self, version_id: uuid.UUID) -> set[str]:
        [query] = self.components.embedder.embed(["frais d'inscription"], is_query=True)
        hits = await self.store.query(
            VectorKind.CHUNK,
            model_ref(self.model),
            query,
            n_results=50,
            where={"document_version_id": str(version_id)},
        )
        return {h.id for h in hits}

    async def seconds_until_run(self, job_id: uuid.UUID) -> float:
        """`run_after - now()` en secondes (l'heure de la transaction du test est figée)."""
        return await self.session.scalar(
            select(func.extract("epoch", Job.run_after - func.now())).where(Job.id == job_id)
        )

    async def make_ready(self, job_id: uuid.UUID) -> None:
        """Avance le temps pour ce job : `run_after = now()`."""
        await self.session.execute(update(Job).where(Job.id == job_id).values(run_after=func.now()))
        await self.session.commit()


@pytest.fixture
async def worker_env(
    db_conn: AsyncConnection,
    db_session: AsyncSession,
    world: World,
    chroma_store: VectorStore,
    tmp_path: Path,
) -> WorkerEnv:
    components = double_components()
    embedder = components.embedder
    # Un seul modèle actif : celui des doublures (l'éventuel autre modèle est désactivé, annulé
    # avec la transaction du test).
    await db_session.execute(
        update(EmbeddingModel).where(EmbeddingModel.is_active).values(is_active=False)
    )
    model = EmbeddingModel(
        name=embedder.model_name,
        revision=embedder.model_revision,
        dimension=embedder.dimension,
        distance="cosine",
        max_input_tokens=embedder.max_input_tokens,
        is_active=True,
    )
    db_session.add(model)
    await db_session.commit()
    return WorkerEnv(
        conn=db_conn,
        session=db_session,
        world=world,
        store=chroma_store,
        storage=LocalFileStorage(tmp_path / "storage"),
        model=model,
        components=components,
    )
