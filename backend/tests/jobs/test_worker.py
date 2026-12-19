"""SA-49 : traitement et indexation automatiques (worker de la file `job`, SA-14 §5.3).

- Tests unitaires : délai de relance, classement des erreurs.
- Tests `db` + `chroma` : documents de test, changements enregistrés par SA-48, passes du
  worker sur la connexion du test (transaction annulée à la fin).
- Test de concurrence : deux sessions réelles (deux connexions) sur des jobs **validés**,
  supprimés à la fin du test.
"""

from __future__ import annotations

import asyncio
import uuid
from collections.abc import Callable

import pytest
from sqlalchemy import delete, func, select, text, update
from sqlalchemy.ext.asyncio import async_sessionmaker, create_async_engine
from sqlalchemy.pool import NullPool

from app.core.storage import FileStorage, StoredFileNotFoundError
from app.jobs.worker import (
    LEASE_EXPIRED_CODE,
    TRANSIENT_ERROR_CODE,
    DefinitiveJobError,
    Worker,
    WorkerConfig,
    claim_next_job,
    classify_error,
    retry_delay_s,
)
from app.models import DocumentVersion, EmbeddingModel, Job
from app.rag.components import WAITING_FOR_ACTIVE_MODEL, WAITING_FOR_COMPONENTS
from app.rag.indexing import IndexingError
from app.rag.pipeline import PipelineContractError, UnsupportedMimeTypeError
from app.services.documents.changes import DocumentChange
from tests.jobs.helpers import WorkerEnv, guide_text

# --- Unitaires ----------------------------------------------------------------------------------


def test_delai_de_relance_exponentiel() -> None:
    assert [retry_delay_s(n) for n in (1, 2, 3, 4)] == [60, 120, 240, 480]
    assert retry_delay_s(3, base_s=10) == 80


@pytest.mark.parametrize(
    ("exc", "code", "definitive"),
    [
        (UnsupportedMimeTypeError("x"), "unsupported_mime_type", True),
        (PipelineContractError("x"), "pipeline_contract", True),
        (IndexingError("x"), "indexing_refused", True),
        (StoredFileNotFoundError("x"), "file_missing", True),
        (DefinitiveJobError("sync_job_missing", "x"), "sync_job_missing", True),
        (ConnectionError("Chroma injoignable"), TRANSIENT_ERROR_CODE, False),
        (TimeoutError(), TRANSIENT_ERROR_CODE, False),
    ],
)
def test_classement_des_erreurs(exc: Exception, code: str, definitive: bool) -> None:
    assert classify_error(exc) == (code, definitive)


# --- Stockages de test --------------------------------------------------------------------------


class FlakyStorage(FileStorage):
    """Stockage qui échoue (erreur réseau) les `failures` premières lectures."""

    def __init__(self, inner: FileStorage, failures: int) -> None:
        self.inner, self.failures, self.reads = inner, failures, 0

    async def put(self, key: str, data: bytes, content_type: str) -> None:
        await self.inner.put(key, data, content_type)

    async def get(self, key: str) -> bytes:
        self.reads += 1
        if self.reads <= self.failures:
            raise ConnectionError("MinIO injoignable (panne provoquée)")
        return await self.inner.get(key)

    async def delete(self, key: str) -> None:
        await self.inner.delete(key)

    async def exists(self, key: str) -> bool:
        return await self.inner.exists(key)


class SpyStorage(FlakyStorage):
    """Stockage qui appelle `on_read` pendant le traitement (état « en cours »)."""

    def __init__(self, inner: FileStorage, on_read: Callable) -> None:
        super().__init__(inner, failures=0)
        self.on_read = on_read

    async def get(self, key: str) -> bytes:
        await self.on_read()
        return await super().get(key)


# --- Ajout / modification : upsert et suivi d'état ----------------------------------------------


@pytest.mark.db
@pytest.mark.chroma
async def test_ajout_indexe_automatiquement_avec_suivi_d_etat(worker_env: WorkerEnv) -> None:
    env = worker_env
    doc = await env.document()
    version, job = await env.version(doc, guide_text("AJOUT"))
    assert (await env.job(job.id)).status == "queued"  # en attente
    assert await env.index_status(version.id) == "not_indexed"

    seen: dict[str, str] = {}

    async def during() -> None:  # pendant la lecture du fichier : « en cours »
        async with env.session_factory() as s:
            seen["job"] = await s.scalar(select(Job.status).where(Job.id == job.id))
            seen["version"] = await s.scalar(
                select(DocumentVersion.index_status).where(DocumentVersion.id == version.id)
            )

    report = await env.run(storage=SpyStorage(env.storage, during))
    assert report.statuses() == {job.id: "succeeded"}
    assert seen == {"job": "running", "version": "indexing"}

    row = await env.job(job.id)
    assert (row.status, row.attempts, row.locked_until) == ("succeeded", 1, None)
    assert row.started_at is not None and row.finished_at is not None
    assert row.result["chunks_written"] == 3 and row.last_error is None
    assert row.locked_by == "worker-test-a"
    assert await env.index_status(version.id) == "indexed"
    assert await env.chunk_count(version.id) == 3
    assert (await env.sync(job.id)).chunks_written == 3
    assert len(await env.vector_ids(version.id)) == 3

    # File vide : la passe suivante ne fait rien (idempotent).
    assert (await env.run()).outcomes == []


@pytest.mark.db
@pytest.mark.chroma
async def test_modification_nouvelle_version_indexee_ancienne_retiree(
    worker_env: WorkerEnv,
) -> None:
    env = worker_env
    doc = await env.document()
    v1, _ = await env.version(doc, guide_text("V1", 2))
    await env.run()
    v2, _ = await env.version(doc, guide_text("V2", 4), number=2)
    archive = await env.change(v1, DocumentChange.VERSION_ARCHIVED)
    report = await env.run()
    assert sorted(report.statuses().values()) == ["succeeded", "succeeded"]
    assert (await env.job(archive.id)).result == {"operation": "delete", "chunks_removed": 2}
    assert (await env.index_status(v1.id), await env.chunk_count(v1.id)) == ("removed", 0)
    assert await env.vector_ids(v1.id) == set()
    assert (await env.index_status(v2.id), await env.chunk_count(v2.id)) == ("indexed", 4)


# --- Suppression --------------------------------------------------------------------------------


@pytest.mark.db
@pytest.mark.chroma
async def test_delete_retire_les_passages_postgresql_et_chroma(worker_env: WorkerEnv) -> None:
    env = worker_env
    doc = await env.document()
    version, _ = await env.version(doc, guide_text("SUPPR"))
    await env.run()
    assert len(await env.vector_ids(version.id)) == 3

    job = await env.change(version, DocumentChange.VERSION_ARCHIVED)
    assert (await env.sync(job.id)).operation == "delete"
    report = await env.run()
    assert report.statuses() == {job.id: "succeeded"}
    assert await env.chunk_count(version.id) == 0
    assert await env.vector_ids(version.id) == set()
    assert await env.index_status(version.id) == "removed"

    # Un second retrait n'a rien à faire : `skipped`.
    again = await env.change(version, DocumentChange.VERSION_EXPIRED)
    assert (await env.run()).statuses() == {again.id: "skipped"}
    assert (await env.job(again.id)).result["reason"] == "already_removed"


@pytest.mark.db
@pytest.mark.chroma
async def test_upsert_d_une_version_archivee_ignore(worker_env: WorkerEnv) -> None:
    env = worker_env
    doc = await env.document()
    version, job = await env.version(doc, guide_text("ARCH"))
    await env.session.execute(
        update(DocumentVersion)
        .where(DocumentVersion.id == version.id)
        .values(
            publication_status="archived",
            published_by=env.world.lead_a,
            published_at=func.now(),
            valid_from=func.current_date(),
        )
    )
    report = await env.run()
    assert report.statuses() == {job.id: "skipped"}
    assert (await env.job(job.id)).result["reason"] == "version_archived"
    assert await env.chunk_count(version.id) == 0


# --- Erreurs, relances, échecs ------------------------------------------------------------------


@pytest.mark.db
@pytest.mark.chroma
async def test_erreur_transitoire_relance_avec_delai_exponentiel(worker_env: WorkerEnv) -> None:
    env = worker_env
    doc = await env.document()
    version, job = await env.version(doc, guide_text("RELANCE"))
    flaky = FlakyStorage(env.storage, failures=2)

    assert (await env.run(storage=flaky)).statuses() == {job.id: "retry_wait"}
    row = await env.job(job.id)
    assert (row.attempts, row.last_error_code) == (1, TRANSIENT_ERROR_CODE)
    assert "MinIO injoignable" in row.last_error and row.locked_until is None
    assert await env.seconds_until_run(job.id) == pytest.approx(60)  # 2^1 × 30 s
    assert await env.index_status(version.id) == "indexing"

    # Pas avant `run_after` : la passe suivante ne le prend pas.
    assert (await env.run(storage=flaky)).outcomes == []

    await env.make_ready(job.id)
    assert (await env.run(storage=flaky)).statuses() == {job.id: "retry_wait"}
    assert await env.seconds_until_run(job.id) == pytest.approx(120)  # 2^2 × 30 s

    await env.make_ready(job.id)
    assert (await env.run(storage=flaky)).statuses() == {job.id: "succeeded"}
    row = await env.job(job.id)
    assert (row.attempts, row.last_error_code, row.last_error) == (3, None, None)
    assert await env.index_status(version.id) == "indexed"


@pytest.mark.db
@pytest.mark.chroma
async def test_echec_apres_max_attempts(worker_env: WorkerEnv) -> None:
    env = worker_env
    doc = await env.document()
    version, job = await env.version(doc, guide_text("ECHEC"))
    await env.session.execute(update(Job).where(Job.id == job.id).values(max_attempts=2))
    broken = FlakyStorage(env.storage, failures=99)

    assert (await env.run(storage=broken)).statuses() == {job.id: "retry_wait"}
    await env.make_ready(job.id)
    assert (await env.run(storage=broken)).statuses() == {job.id: "failed"}
    row = await env.job(job.id)
    assert (row.status, row.attempts, row.last_error_code) == ("failed", 2, TRANSIENT_ERROR_CODE)
    assert row.finished_at is not None
    assert await env.index_status(version.id) == "failed"
    # Plus jamais repris automatiquement (relance manuelle : SA-50).
    await env.make_ready(job.id)
    assert (await env.run()).outcomes == []


@pytest.mark.db
@pytest.mark.chroma
@pytest.mark.parametrize(
    ("data", "store_file", "code"),
    [
        (b"\xff\xfe\x00 fichier binaire illisible", True, "pipeline_contract"),
        (b"\n\n", True, "pipeline_contract"),  # document vide : aucun passage
        (guide_text("ABSENT"), False, "file_missing"),
    ],
)
async def test_erreur_definitive_failed_directement(
    worker_env: WorkerEnv, data: bytes, store_file: bool, code: str
) -> None:
    env = worker_env
    doc = await env.document()
    version, job = await env.version(doc, data, store_file=store_file)
    assert (await env.run()).statuses() == {job.id: "failed"}
    row = await env.job(job.id)
    assert (row.attempts, row.last_error_code) == (1, code)  # sans relance
    assert await env.index_status(version.id) == "failed"
    assert await env.chunk_count(version.id) == 0


@pytest.mark.db
@pytest.mark.chroma
async def test_echec_d_une_reindexation_ne_degrade_pas_une_version_indexee(
    worker_env: WorkerEnv,
) -> None:
    env = worker_env
    doc = await env.document()
    version, _ = await env.version(doc, guide_text("CITABLE"))
    await env.run()
    retry = await env.change(version, DocumentChange.MANUAL_RETRY)
    await env.storage.delete(version.storage_path)
    assert (await env.run()).statuses() == {retry.id: "failed"}
    assert await env.index_status(version.id) == "indexed"  # reste citable
    assert await env.chunk_count(version.id) == 3


# --- Bail expiré --------------------------------------------------------------------------------


@pytest.mark.db
@pytest.mark.chroma
async def test_bail_expire_repris_par_un_autre_worker(worker_env: WorkerEnv) -> None:
    env = worker_env
    doc = await env.document()
    version, job = await env.version(doc, guide_text("BAIL"))
    await env.session.commit()

    # Le worker A prend le job puis « meurt » : son bail expire.
    claimed = await claim_next_job(env.session_factory, env.config("worker-a"))
    assert claimed is not None and claimed.id == job.id
    await env.session.execute(
        update(Job)
        .where(Job.id == job.id)
        .values(locked_until=func.now() - text("interval '1 second'"))
    )

    report = await env.run(worker_id="worker-b")
    assert report.recovered == [job.id]
    assert report.statuses() == {job.id: "succeeded"}
    row = await env.job(job.id)
    assert (row.attempts, row.locked_by) == (2, "worker-b")
    assert await env.index_status(version.id) == "indexed"

    # Le worker A se réveille : bail perdu, il n'écrit rien.
    late = Worker(
        session_factory=env.session_factory,
        store=env.store,
        storage=env.storage,
        components=env.components,
        config=env.config("worker-a"),
    )
    assert (await late.process(claimed)).status == "lease_lost"
    assert (await env.job(job.id)).status == "succeeded"


@pytest.mark.db
@pytest.mark.chroma
async def test_bail_expire_essais_epuises_failed(worker_env: WorkerEnv) -> None:
    env = worker_env
    doc = await env.document()
    version, job = await env.version(doc, guide_text("BAIL2"))
    await env.session.execute(update(Job).where(Job.id == job.id).values(max_attempts=1))
    await env.session.commit()
    assert await claim_next_job(env.session_factory, env.config("worker-a")) is not None
    await env.session.execute(
        update(Job)
        .where(Job.id == job.id)
        .values(locked_until=func.now() - text("interval '1 second'"))
    )
    report = await env.run(worker_id="worker-b")
    assert report.recovered == [job.id] and report.outcomes == []
    row = await env.job(job.id)
    assert (row.status, row.last_error_code) == ("failed", LEASE_EXPIRED_CODE)
    assert await env.index_status(version.id) == "failed"


# --- Ordre par document, composants -------------------------------------------------------------


@pytest.mark.db
@pytest.mark.chroma
async def test_un_seul_job_en_cours_par_document(worker_env: WorkerEnv) -> None:
    env = worker_env
    doc = await env.document()
    _, j1 = await env.version(doc, guide_text("ORDRE1"))
    _, j2 = await env.version(doc, guide_text("ORDRE2"), number=2)
    _, j3 = await env.version(await env.document(), guide_text("AUTRE"))
    first = await claim_next_job(env.session_factory, env.config("worker-a"))
    second = await claim_next_job(env.session_factory, env.config("worker-b"))
    assert first is not None and second is not None
    # Un seul des deux jobs du même document est pris ; l'autre attend la fin du premier.
    claimed = {first.id, second.id}
    assert j3.id in claimed and len(claimed & {j1.id, j2.id}) == 1
    assert await claim_next_job(env.session_factory, env.config("worker-c")) is None
    waiting = ({j1.id, j2.id} - claimed).pop()
    assert (await env.job(waiting)).status == "queued"


@pytest.mark.db
@pytest.mark.chroma
async def test_upserts_en_file_si_composants_differents_du_modele_actif(
    worker_env: WorkerEnv,
) -> None:
    env = worker_env
    doc = await env.document()
    indexed, _ = await env.version(doc, guide_text("AVANT"))
    await env.run()
    # Le modèle actif change (ex. vrai modèle E4) alors que le worker a encore les doublures.
    await env.session.execute(
        update(EmbeddingModel).where(EmbeddingModel.is_active).values(is_active=False)
    )
    env.session.add(
        EmbeddingModel(name="autre-modele-test", revision="r1", dimension=1024, is_active=True)
    )
    await env.session.commit()
    _, upsert = await env.version(await env.document(), guide_text("APRES"))
    delete_job = await env.change(indexed, DocumentChange.VERSION_ARCHIVED)

    report = await env.run()
    assert report.upsert_paused is not None and "différent du modèle" in report.upsert_paused
    assert report.statuses() == {delete_job.id: "succeeded"}  # les retraits continuent
    assert (await env.job(upsert.id)).status == "queued"  # rien marqué en échec


@pytest.mark.db
@pytest.mark.chroma
async def test_sans_composants_les_upserts_attendent_sans_consommer_d_essai(
    worker_env: WorkerEnv,
) -> None:
    """`RAG_COMPONENTS=none` (défaut) : indexation en attente, retraits traités ; le même job est
    traité quand un modèle arrive."""
    env = worker_env
    indexed, _ = await env.version(await env.document(), guide_text("AVANT"))
    await env.run()
    await env.session.execute(update(EmbeddingModel).values(is_active=False))
    await env.session.commit()
    version, upsert = await env.version(await env.document(), guide_text("ATTENTE"))
    delete_job = await env.change(indexed, DocumentChange.VERSION_ARCHIVED)

    report = await env.run(components=None)
    assert report.upsert_paused == WAITING_FOR_COMPONENTS
    assert report.statuses() == {delete_job.id: "succeeded"}
    # Composants livrés mais modèle pas encore activé en base : toujours en attente.
    assert (await env.run()).upsert_paused == WAITING_FOR_ACTIVE_MODEL
    row = await env.job(upsert.id)
    assert (row.status, row.attempts, row.last_error) == ("queued", 0, None)
    assert await env.index_status(version.id) == "not_indexed"

    await env.session.execute(
        update(EmbeddingModel).where(EmbeddingModel.id == env.model.id).values(is_active=True)
    )
    assert (await env.run()).statuses() == {upsert.id: "succeeded"}
    assert (await env.sync(upsert.id)).embedding_model_id == env.model.id
    assert await env.index_status(version.id) == "indexed"


@pytest.mark.db
@pytest.mark.chroma
async def test_arret_propre(worker_env: WorkerEnv) -> None:
    env = worker_env
    worker = Worker(
        session_factory=env.session_factory,
        store=env.store,
        storage=env.storage,
        components=env.components,
        config=env.config(poll_interval_s=0.05),
    )
    task = asyncio.create_task(worker.run_forever())
    await asyncio.sleep(0.2)
    worker.stop_event.set()  # ce que fait le gestionnaire de SIGTERM
    await asyncio.wait_for(task, timeout=5)


# --- Concurrence réelle : deux sessions, deux connexions ----------------------------------------


@pytest.fixture
async def committed_jobs(api_migrated: str):
    """Jobs `purge` **validés** en base (visibles par plusieurs connexions), supprimés à la fin.

    Le type `purge` n'a pas de table fille : il suffit pour éprouver la prise (SKIP LOCKED,
    `concurrency_key`), qui est la même pour tous les types.
    """
    engine = create_async_engine(api_migrated, poolclass=NullPool)
    maker = async_sessionmaker(engine, expire_on_commit=False)
    tag = uuid.uuid4().hex[:8]
    created: list[uuid.UUID] = []

    async def make(n: int, key: str | None = None) -> list[uuid.UUID]:
        async with maker() as s:
            ids = list(
                await s.scalars(
                    Job.__table__.insert()
                    .values(
                        [
                            {
                                "job_type": "purge",
                                "concurrency_key": f"test-{tag}-{key}" if key else None,
                                "payload": {"target": f"test-{tag}"},
                            }
                            for _ in range(n)
                        ]
                    )
                    .returning(Job.id)
                )
            )
            await s.commit()
        created.extend(ids)
        return ids

    yield maker, make
    async with maker() as s:
        await s.execute(delete(Job).where(Job.id.in_(created)))
        await s.commit()
    await engine.dispose()


@pytest.mark.db
async def test_skip_locked_un_job_verrouille_n_est_ni_attendu_ni_pris(committed_jobs) -> None:
    maker, make = committed_jobs
    first, second = await make(2)
    async with maker() as holder:  # une autre transaction tient le premier job
        await holder.execute(select(Job.id).where(Job.id == first).with_for_update())
        claimed = await asyncio.wait_for(
            claim_next_job(maker, WorkerConfig(worker_id="w2"), job_types=("purge",)),
            timeout=5,
        )
        assert claimed is not None and claimed.id == second
        await holder.rollback()


@pytest.mark.db
async def test_deux_workers_concurrents_chaque_job_pris_une_seule_fois(committed_jobs) -> None:
    maker, make = committed_jobs
    free = await make(6)
    same_key = await make(3, key="doc")

    async def drain(worker_id: str) -> list[uuid.UUID]:
        taken: list[uuid.UUID] = []
        config = WorkerConfig(worker_id=worker_id)
        while (job := await claim_next_job(maker, config, job_types=("purge",))) is not None:
            taken.append(job.id)
        return taken

    a, b = await asyncio.gather(drain("worker-a"), drain("worker-b"))
    taken = a + b
    assert len(taken) == len(set(taken))  # jamais deux fois le même job
    assert set(free) <= set(taken)
    assert len(set(same_key) & set(taken)) == 1  # un seul `running` par concurrency_key
    async with maker() as s:
        rows = (
            await s.execute(
                select(Job.locked_by, func.count())
                .where(Job.id.in_(taken), Job.status == "running", Job.attempts == 1)
                .group_by(Job.locked_by)
            )
        ).all()
    assert sum(n for _, n in rows) == len(taken)
