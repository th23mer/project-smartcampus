"""Worker de la file de jobs : traitement et indexation automatiques des documents (SA-49).

Story SA-47 : quand un document est ajouté, modifié (nouvelle version), retiré ou supprimé,
les services enregistrent un changement (`record_document_change`, SA-48) : une ligne `job`
(`job_type = 'vector_sync'`) et sa ligne `sync_job` (version, opération `upsert` / `delete`).
Ce worker les traite **sans intervention manuelle** (SA-14 §5.3, code déterministe, aucune IA
de décision) :

1. **Reprise des bails expirés** : un job `running` dont `locked_until` est dépassé (worker
   arrêté ou bloqué) repasse `retry_wait` (ou `failed` si ses essais sont épuisés).
2. **Prise d'un job** (transaction courte) : `FOR UPDATE SKIP LOCKED` sur les jobs `queued` /
   `retry_wait` dont `run_after` est passé, jamais deux jobs `running` pour la même
   `concurrency_key` (verrou consultatif `pg_try_advisory_xact_lock` pendant la prise) ;
   le job passe `running`, `attempts + 1`, bail de 10 min (`locked_by`, `locked_until`).
3. **Traitement** (`vector_sync`) :
   - `upsert` : la version passe `index_status = 'indexing'` ; lecture du fichier
     (`FileStorage`), extraction → découpage → embeddings **hors transaction** (thread), puis
     en une transaction courte : passages PostgreSQL + vecteurs Chroma (`write_version_index`),
     version `indexed`, job `succeeded` ;
   - `delete` : passages et vecteurs retirés (`remove_version_index`), version `removed`.
   - `skipped` quand il n'y a rien à faire (version archivée, modèle d'embedding devenu
     inactif, version déjà indexée avec ce modèle et ce découpeur).
4. **Erreurs** : erreur définitive (fichier illisible ou absent, type non pris en charge,
   contrat de la chaîne non respecté, indexation refusée) → `failed` tout de suite ; autre
   erreur (réseau, Chroma, MinIO, base) → `retry_wait` avec `run_after = now() + 2^attempts ×
   30 s`, puis `failed` quand `attempts = max_attempts`. Un `upsert` en échec définitif passe
   la version à `index_status = 'failed'` (jamais une version déjà `indexed` : elle reste
   citable).

Suivi d'état : `job.status` (`queued` / `retry_wait` = en attente, `running` = en cours,
`succeeded` / `skipped` = terminé, `failed` = échoué), `attempts`, `last_error_code`,
`last_error`, `result`, `started_at`, `finished_at` ; `document_version.index_status`
(`not_indexed` → `indexing` → `indexed` / `failed`, `removed` après un `delete`) ;
historique lisible par `GET /staff/sync-jobs` (SA-48).

Les composants extraction / découpage / embeddings viennent de `app/rag/components.py`. Tant
que l'indexation est désactivée (`RAG_COMPONENTS=none`), qu'aucun modèle d'embedding n'est actif en
base ou que l'embedder ne correspond pas au modèle actif, les jobs `upsert` **restent en file**
(raison dans le journal et dans `PassReport.upsert_paused`) : aucun essai n'est consommé, rien
n'est marqué en échec ; les `delete` continuent. Un `upsert` enregistré sans modèle actif
(`sync_job.embedding_model_id` NULL) prend le modèle actif au moment du traitement.

Les jobs `equivalence_analysis` (SA-70, SA-71) sont traités par `app/jobs/equivalence.py` ; sans
LLM ou sans embedder, ils retournent en file sans consommer d'essai. Les jobs `qcm_report` (SA-80)
suivent la même règle, voir `app/jobs/qcm_report.py`.

Lancement :

    uv run python -m app.jobs.worker           # boucle continue (arrêt propre sur SIGTERM)
    uv run python -m app.jobs.worker --once    # une seule passe (diagnostic)

Tests : `run_once(...)` exécute une passe avec des sessions, un stockage et un Chroma fournis.
"""

from __future__ import annotations

import argparse
import asyncio
import contextlib
import logging
import os
import signal
import socket
import uuid
from collections.abc import AsyncIterator, Callable, Sequence
from dataclasses import dataclass, field
from datetime import timedelta
from typing import Any

import httpx
from sqlalchemy import case, exists, func, select, text, update
from sqlalchemy.ext.asyncio import AsyncSession

from app.core.config import Settings, get_settings
from app.core.storage import FileStorage, StoredFileNotFoundError
from app.jobs import equivalence, qcm_report
from app.models import Document, DocumentChunk, DocumentVersion, EmbeddingModel, Job, SyncJob
from app.rag.components import (
    WAITING_FOR_ACTIVE_MODEL,
    WAITING_FOR_COMPONENTS,
    RagComponents,
    build_components,
)
from app.rag.indexing import (
    IndexingError,
    check_embedder,
    get_active_model,
    prepare_chunks,
    remove_version_index,
    write_version_index,
)
from app.rag.pipeline import PipelineContractError, UnsupportedMimeTypeError
from app.rag.vector_store import VectorStore
from app.services.equivalences.pdf_text import PdfTextError
from app.services.equivalences.queue import LlmTimeoutError, ModelUnavailableError

logger = logging.getLogger("app.jobs.worker")

#: Fabrique de sessions (un `async_sessionmaker`, ou une fonction équivalente dans les tests).
SessionFactory = Callable[[], AsyncSession]

#: Types de jobs traités par ce worker (les autres restent en file pour leur propre worker).
HANDLED_JOB_TYPES: tuple[str, ...] = ("vector_sync", equivalence.JOB_TYPE, qcm_report.JOB_TYPE)

#: Taille maximale du message d'erreur enregistré (`job.last_error`).
ERROR_MAX_LEN = 500

#: Nombre de candidats verrouillés à chaque tentative de prise.
CLAIM_BATCH = 5


# --- Erreurs ------------------------------------------------------------------------------------


class DefinitiveJobError(Exception):
    """Échec définitif (inutile de réessayer) avec un code stable pour `last_error_code`."""

    def __init__(self, code: str, message: str) -> None:
        super().__init__(message)
        self.code = code


class LeaseLostError(Exception):
    """Le bail du job a expiré et le job a été repris ailleurs : ne rien écrire."""


#: Erreurs définitives → code enregistré dans `job.last_error_code` (ordre : plus précis d'abord).
DEFINITIVE_ERRORS: tuple[tuple[type[BaseException], str], ...] = (
    (UnsupportedMimeTypeError, "unsupported_mime_type"),
    (PipelineContractError, "pipeline_contract"),
    (IndexingError, "indexing_refused"),
    (StoredFileNotFoundError, "file_missing"),
)

TRANSIENT_ERROR_CODE = "transient_error"
LEASE_EXPIRED_CODE = "lease_expired"


def classify_error(exc: BaseException) -> tuple[str, bool]:
    """(code, définitive ?) d'une exception levée pendant le traitement."""
    if isinstance(exc, DefinitiveJobError | PdfTextError):
        return exc.code, True
    if isinstance(exc, LlmTimeoutError):
        return exc.code, False
    for error_type, code in DEFINITIVE_ERRORS:
        if isinstance(exc, error_type):
            return code, True
    return TRANSIENT_ERROR_CODE, False


def error_message(exc: BaseException) -> str:
    """Message court et tronqué (aucun contenu de document : seulement l'erreur)."""
    return f"{type(exc).__name__}: {exc}"[:ERROR_MAX_LEN]


def retry_delay_s(attempts: int, base_s: int = 30) -> int:
    """Délai avant la relance n° `attempts` : 2^attempts × base (60 s, 120 s, 240 s…)."""
    return (2**attempts) * base_s


# --- Réglages et résultats ----------------------------------------------------------------------


def default_worker_id() -> str:
    return f"{socket.gethostname()}:{os.getpid()}:{uuid.uuid4().hex[:6]}"


@dataclass(frozen=True)
class WorkerConfig:
    """Réglages du worker (bail 10 min, relance 2^n × 30 s, attente 2 s si file vide)."""

    worker_id: str = field(default_factory=default_worker_id)
    lease_s: int = 600
    retry_base_s: int = 30
    poll_interval_s: float = 2.0

    @classmethod
    def from_settings(cls, settings: Settings, worker_id: str | None = None) -> WorkerConfig:
        return cls(
            worker_id=worker_id or default_worker_id(),
            lease_s=settings.worker_lease_s,
            retry_base_s=settings.worker_retry_base_s,
            poll_interval_s=settings.worker_poll_interval_s,
        )


@dataclass(frozen=True)
class ClaimedJob:
    """Job pris par ce worker (statut `running`)."""

    id: uuid.UUID
    job_type: str
    attempts: int
    max_attempts: int


@dataclass(frozen=True)
class JobOutcome:
    """Issue du traitement d'un job : `succeeded`, `skipped`, `retry_wait`, `failed`,
    `queued` (modèle absent : remis en file) ou `lease_lost` (bail perdu : rien écrit)."""

    job_id: uuid.UUID
    status: str
    error_code: str | None = None
    result: dict[str, Any] | None = None


@dataclass
class PassReport:
    """Bilan d'une passe du worker."""

    recovered: list[uuid.UUID] = field(default_factory=list)
    outcomes: list[JobOutcome] = field(default_factory=list)
    #: Raison pour laquelle les `upsert` sont laissés en file (modèle absent ou différent).
    upsert_paused: str | None = None

    def statuses(self) -> dict[uuid.UUID, str]:
        return {o.job_id: o.status for o in self.outcomes}


# --- Étape 1 : reprise des bails expirés --------------------------------------------------------


async def recover_expired_leases(
    session_factory: SessionFactory,
    *,
    job_types: Sequence[str] = HANDLED_JOB_TYPES,
) -> list[uuid.UUID]:
    """Jobs `running` au bail expiré → `retry_wait` (relance immédiate), ou `failed` si
    `attempts >= max_attempts`. Renvoie les identifiants repris."""
    exhausted = Job.attempts >= Job.max_attempts
    async with session_factory() as s:
        rows = (
            await s.execute(
                update(Job)
                .where(
                    Job.status == "running",
                    Job.locked_until < func.now(),
                    Job.job_type.in_(list(job_types)),
                )
                .values(
                    status=case((exhausted, "failed"), else_="retry_wait"),
                    run_after=func.now(),
                    locked_by=None,
                    locked_until=None,
                    last_error_code=LEASE_EXPIRED_CODE,
                    last_error="Bail expiré : worker arrêté ou bloqué pendant le traitement.",
                    finished_at=case((exhausted, func.now()), else_=None),
                )
                .returning(Job.id, Job.status)
            )
        ).all()
        failed = [job_id for job_id, status in rows if status == "failed"]
        if failed:
            await _mark_versions_failed(s, failed)
            await equivalence.mark_failed(s, failed)
        await s.commit()
    for job_id, status in rows:
        logger.warning("Bail expiré : job %s repris (%s).", job_id, status)
    return [job_id for job_id, _ in rows]


async def _mark_versions_failed(s: AsyncSession, job_ids: Sequence[uuid.UUID]) -> None:
    """Versions des `upsert` en échec définitif → `failed` (sauf si déjà `indexed` ou
    `removed` : une version citable le reste)."""
    targets = select(SyncJob.document_version_id).where(
        SyncJob.job_id.in_(list(job_ids)), SyncJob.operation == "upsert"
    )
    await s.execute(
        update(DocumentVersion)
        .where(
            DocumentVersion.id.in_(targets),
            DocumentVersion.index_status.in_(("not_indexed", "indexing")),
        )
        .values(index_status="failed")
    )


# --- Étape 2 : prise d'un job -------------------------------------------------------------------

_CLAIM_CANDIDATES = text(
    """
    SELECT j.id, j.concurrency_key
      FROM job j
     WHERE j.status IN ('queued', 'retry_wait')
       AND j.run_after <= now()
       AND j.job_type = ANY(CAST(:job_types AS text[]))
       AND (CAST(:allow_upsert AS boolean) OR NOT EXISTS (
             SELECT 1 FROM sync_job s WHERE s.job_id = j.id AND s.operation = 'upsert'))
       AND (j.concurrency_key IS NULL OR NOT EXISTS (
             SELECT 1 FROM job r
              WHERE r.concurrency_key = j.concurrency_key AND r.status = 'running'))
     ORDER BY j.priority, j.run_after, j.created_at, j.id
       FOR UPDATE OF j SKIP LOCKED
     LIMIT :batch
    """
)


async def claim_next_job(
    session_factory: SessionFactory,
    config: WorkerConfig,
    *,
    job_types: Sequence[str] = HANDLED_JOB_TYPES,
    allow_upsert: bool = True,
) -> ClaimedJob | None:
    """Prend le prochain job prêt (transaction courte) ; `None` si la file est vide.

    `allow_upsert = False` : seuls les jobs sans `upsert` (retraits, autres types) sont pris.
    """
    async with session_factory() as s:
        candidates = (
            await s.execute(
                _CLAIM_CANDIDATES,
                {"job_types": list(job_types), "allow_upsert": allow_upsert, "batch": CLAIM_BATCH},
            )
        ).all()
        for job_id, key in candidates:
            if key is not None:
                # Deux workers ne doivent pas prendre en même temps deux jobs de la même clé.
                locked = await s.scalar(
                    text("SELECT pg_try_advisory_xact_lock(hashtextextended(:k, 0))"), {"k": key}
                )
                if not locked:
                    continue
                busy = await s.scalar(
                    select(exists().where(Job.concurrency_key == key, Job.status == "running"))
                )
                if busy:
                    continue
            row = (
                await s.execute(
                    update(Job)
                    .where(Job.id == job_id)
                    .values(
                        status="running",
                        attempts=Job.attempts + 1,
                        locked_by=config.worker_id,
                        locked_until=func.now() + timedelta(seconds=config.lease_s),
                        started_at=func.now(),
                        finished_at=None,
                    )
                    .returning(Job.id, Job.job_type, Job.attempts, Job.max_attempts)
                )
            ).one()
            await s.commit()
            return ClaimedJob(id=row[0], job_type=row[1], attempts=row[2], max_attempts=row[3])
        await s.rollback()
    return None


# --- Étape 3 : fin d'un job ---------------------------------------------------------------------


async def _lock_owned(s: AsyncSession, job_id: uuid.UUID, worker_id: str) -> Job:
    """Verrouille le job et vérifie qu'il appartient toujours à ce worker (sinon bail perdu)."""
    job = await s.scalar(
        select(Job)
        .where(Job.id == job_id)
        .with_for_update()
        .execution_options(populate_existing=True)
    )
    if job is None or job.status != "running" or job.locked_by != worker_id:
        raise LeaseLostError(f"Job {job_id} : bail perdu, traitement abandonné sans écriture.")
    return job


async def _finish(
    s: AsyncSession, job_id: uuid.UUID, status: str, result: dict[str, Any] | None
) -> None:
    await s.execute(
        update(Job)
        .where(Job.id == job_id)
        .values(
            status=status,
            result=result,
            locked_until=None,
            finished_at=func.now(),
            last_error_code=None,
            last_error=None,
        )
    )


# --- Le worker ----------------------------------------------------------------------------------


class Worker:
    """Boucle de traitement de la file `job` pour les types de `HANDLED_JOB_TYPES`."""

    def __init__(
        self,
        *,
        session_factory: SessionFactory,
        store: VectorStore,
        storage: FileStorage,
        components: RagComponents | None,
        config: WorkerConfig | None = None,
        settings: Settings | None = None,
        http: httpx.AsyncClient | None = None,
    ) -> None:
        self.session_factory = session_factory
        self.store = store
        self.storage = storage
        self.components = components
        self.config = config or WorkerConfig()
        self.settings = settings or get_settings()
        self.http = http
        self.stop_event = asyncio.Event()
        self._last_pause_reason: str | None = None

    # -- une passe --

    async def run_once(self, *, max_jobs: int | None = None) -> PassReport:
        """Une passe : reprise des bails expirés, puis traitement des jobs prêts jusqu'à ce
        que la file soit vide (ou `max_jobs` atteint, ou arrêt demandé)."""
        report = PassReport()
        report.recovered = await recover_expired_leases(self.session_factory)
        report.upsert_paused = await self._components_problem()
        self._log_pause(report.upsert_paused)
        while max_jobs is None or len(report.outcomes) < max_jobs:
            if self.stop_event.is_set():
                break
            job = await claim_next_job(
                self.session_factory, self.config, allow_upsert=report.upsert_paused is None
            )
            if job is None:
                break
            report.outcomes.append(await self.process(job))
        return report

    async def run_forever(self) -> None:
        """Passes successives ; attente `poll_interval_s` quand la file est vide. S'arrête
        proprement (job en cours terminé) quand `stop_event` est levé (SIGTERM, SIGINT)."""
        logger.info(
            "Worker %s démarré (composants : %s).",
            self.config.worker_id,
            self.components.label if self.components else "aucun, indexation en attente",
        )
        while not self.stop_event.is_set():
            try:
                report = await self.run_once()
            except Exception:  # base ou réseau indisponible : on attend et on réessaie
                logger.exception("Passe du worker interrompue ; nouvelle tentative.")
                report = PassReport()
            if not report.outcomes:
                with contextlib.suppress(TimeoutError):
                    await asyncio.wait_for(
                        self.stop_event.wait(), timeout=self.config.poll_interval_s
                    )
        logger.info("Worker %s arrêté proprement.", self.config.worker_id)

    async def _components_problem(self) -> str | None:
        """`None` si l'embedder correspond au modèle actif ; sinon la raison (upserts en file)."""
        if self.components is None:
            return WAITING_FOR_COMPONENTS
        async with self.session_factory() as s:
            model = await s.scalar(select(EmbeddingModel).where(EmbeddingModel.is_active))
        if model is None:
            return WAITING_FOR_ACTIVE_MODEL
        try:
            check_embedder(self.components.embedder, model)
        except IndexingError as exc:
            return str(exc)
        return None

    def _log_pause(self, reason: str | None) -> None:
        if reason != self._last_pause_reason:
            if reason is not None:
                logger.warning("Jobs upsert laissés en file : %s", reason)
            else:
                logger.info("Composants conformes au modèle actif : jobs upsert traités.")
        self._last_pause_reason = reason

    # -- un job --

    async def process(self, job: ClaimedJob) -> JobOutcome:
        """Traite un job pris ; n'échoue jamais (l'erreur est enregistrée sur le job)."""
        try:
            async with self._keep_lease(job.id):
                if job.job_type == "vector_sync":
                    outcome = await self._vector_sync(job)
                elif job.job_type == equivalence.JOB_TYPE:
                    outcome = await self._equivalence(job)
                elif job.job_type == qcm_report.JOB_TYPE:
                    outcome = await self._qcm_report(job)
                else:  # pragma: no cover - filtré à la prise
                    raise DefinitiveJobError(
                        "unknown_job_type", f"Type de job non traité : {job.job_type}."
                    )
        except LeaseLostError as exc:
            logger.warning("%s", exc)
            return JobOutcome(job.id, "lease_lost")
        except ModelUnavailableError as exc:
            return await self._wait_for_model(job, exc)
        except Exception as exc:
            return await self._record_failure(job, exc)
        logger.info("Job %s : %s %s.", job.id, outcome.status, outcome.result or "")
        return outcome

    @contextlib.asynccontextmanager
    async def _keep_lease(self, job_id: uuid.UUID) -> AsyncIterator[None]:
        """Prolonge le bail toutes les `lease_s / 3` secondes pendant un traitement long."""

        async def beat() -> None:
            while True:
                await asyncio.sleep(self.config.lease_s / 3)
                async with self.session_factory() as s:
                    await s.execute(
                        update(Job)
                        .where(
                            Job.id == job_id,
                            Job.status == "running",
                            Job.locked_by == self.config.worker_id,
                        )
                        .values(locked_until=func.now() + timedelta(seconds=self.config.lease_s))
                    )
                    await s.commit()

        task = asyncio.create_task(beat())
        try:
            yield
        finally:
            task.cancel()
            with contextlib.suppress(asyncio.CancelledError, Exception):
                await task

    async def _equivalence(self, job: ClaimedJob) -> JobOutcome:
        """Lecture d'une pièce ou comparaison (SA-70, SA-71), voir `app/jobs/equivalence.py`."""
        client = contextlib.nullcontext(self.http) if self.http else httpx.AsyncClient()
        async with client as http:
            write = await equivalence.prepare(
                equivalence.EquivalenceContext(
                    session_factory=self.session_factory,
                    storage=self.storage,
                    settings=self.settings,
                    http=http,
                    embedder=self.components.embedder if self.components else None,
                ),
                job.id,
            )
        return await self._write(job, write)

    async def _qcm_report(self, job: ClaimedJob) -> JobOutcome:
        """Correction et rapport d'un test (SA-80), voir `app/jobs/qcm_report.py`."""
        client = contextlib.nullcontext(self.http) if self.http else httpx.AsyncClient()
        async with client as http:
            write = await qcm_report.prepare(self.session_factory, self.settings, http, job.id)
        return await self._write(job, write)

    async def _write(self, job: ClaimedJob, write: equivalence.Writer) -> JobOutcome:
        """Résultat préparé hors transaction, écrit avec la fin du job."""
        async with self.session_factory() as s:
            await _lock_owned(s, job.id, self.config.worker_id)
            status, result = await write(s)
            await _finish(s, job.id, status, result)
            await s.commit()
        return JobOutcome(job.id, status, result=result)

    async def _wait_for_model(self, job: ClaimedJob, exc: ModelUnavailableError) -> JobOutcome:
        """Modèle absent ou injoignable : retour en file, essai rendu, raison visible."""
        async with self.session_factory() as s:
            try:
                await _lock_owned(s, job.id, self.config.worker_id)
            except LeaseLostError as lost:
                logger.warning("%s", lost)
                return JobOutcome(job.id, "lease_lost")
            await s.execute(
                update(Job)
                .where(Job.id == job.id)
                .values(
                    status="queued",
                    attempts=Job.attempts - 1,
                    run_after=func.now()
                    + timedelta(seconds=self.settings.equivalence.model_wait_s),
                    started_at=None,
                    locked_by=None,
                    locked_until=None,
                    last_error_code=exc.code,
                    last_error=str(exc),
                )
            )
            await s.commit()
        logger.info("Job %s laissé en file : %s", job.id, exc)
        return JobOutcome(job.id, "queued", error_code=exc.code)

    async def _vector_sync(self, job: ClaimedJob) -> JobOutcome:
        async with self.session_factory() as s:
            sync = await s.get(SyncJob, job.id)
            if sync is None:
                raise DefinitiveJobError("sync_job_missing", "Ligne sync_job absente.")
            if sync.operation == "delete":
                return await self._delete(s, job, sync)
            return await self._upsert(s, job, sync)

    async def _delete(self, s: AsyncSession, job: ClaimedJob, sync: SyncJob) -> JobOutcome:
        """Retrait des passages d'une version (PostgreSQL + Chroma), en une transaction."""
        version = await s.get(DocumentVersion, sync.document_version_id)
        assert version is not None  # clé étrangère
        already_removed = version.index_status == "removed"
        await _lock_owned(s, job.id, self.config.worker_id)
        removed = await remove_version_index(s, self.store, version_id=version.id)
        status = "skipped" if already_removed and removed == 0 else "succeeded"
        result = {"operation": "delete", "chunks_removed": removed}
        if status == "skipped":
            result["reason"] = "already_removed"
        await _finish(s, job.id, status, result)
        await s.commit()
        return JobOutcome(job.id, status, result=result)

    async def _upsert(self, s: AsyncSession, job: ClaimedJob, sync: SyncJob) -> JobOutcome:
        """Indexation d'une version : extraction, découpage, embeddings, écriture."""
        components = self.components
        assert components is not None  # sans composants, aucun `upsert` n'est pris
        version = await s.get(DocumentVersion, sync.document_version_id)
        assert version is not None
        document = await s.get(Document, version.document_id)
        if sync.embedding_model_id is None:
            # Changement enregistré avant l'arrivée du modèle : la cible est le modèle actif.
            model = await get_active_model(s)
            sync.embedding_model_id = model.id
        else:
            model = await s.get(EmbeddingModel, sync.embedding_model_id)
        assert document is not None and model is not None

        reason = await self._upsert_skip_reason(
            s, sync, version, document, model, components.chunker.chunker_version
        )
        if reason is not None:
            await _lock_owned(s, job.id, self.config.worker_id)
            result = {"operation": "upsert", "reason": reason}
            await _finish(s, job.id, "skipped", result)
            await s.commit()
            return JobOutcome(job.id, "skipped", result=result)

        check_embedder(components.embedder, model)
        version_id, storage_path, mime_type = version.id, version.storage_path, version.mime_type
        distance, model_id = model.distance, model.id
        # Suivi d'état : « en cours » sur la version (sauf si elle est déjà citable).
        await s.execute(
            update(DocumentVersion)
            .where(DocumentVersion.id == version_id, DocumentVersion.index_status != "indexed")
            .values(index_status="indexing")
        )
        await s.commit()

        # Étape longue, hors transaction : lecture du fichier puis chaîne dans un thread.
        data = await self.storage.get(storage_path)
        prepared = await asyncio.to_thread(
            prepare_chunks,
            data,
            mime_type,
            extractor=components.extractor,
            chunker=components.chunker,
            embedder=components.embedder,
            distance=distance,
        )

        # Écriture en une transaction courte (job verrouillé et toujours à nous).
        async with self.session_factory() as w:
            await _lock_owned(w, job.id, self.config.worker_id)
            model = await w.get(EmbeddingModel, model_id)
            assert model is not None
            written = await write_version_index(
                w,
                self.store,
                version_id=version_id,
                sync_job_id=job.id,
                prepared=prepared,
                model=model,
            )
            result = {
                "operation": "upsert",
                "chunks_written": written.chunks_written,
                "extractor_version": prepared.extractor_version,
                "chunker_version": prepared.chunker_version,
                "embedding_model": f"{model.name}@{model.revision}",
            }
            await _finish(w, job.id, "succeeded", result)
            await w.commit()
        return JobOutcome(job.id, "succeeded", result=result)

    async def _upsert_skip_reason(
        self,
        s: AsyncSession,
        sync: SyncJob,
        version: DocumentVersion,
        document: Document,
        model: EmbeddingModel,
        chunker_version: str,
    ) -> str | None:
        """Raison de ne rien faire (`skipped`), ou `None` s'il faut indexer."""
        if version.publication_status == "archived" or document.archived_at is not None:
            return "version_archived"
        if not model.is_active:
            return "model_inactive"
        if sync.trigger == "manual_retry":  # relance explicite : on réindexe toujours
            return None
        if version.index_status == "removed":
            return "version_removed"
        if version.index_status == "indexed" and version.indexed_model_id == model.id:
            same_chunker = await s.scalar(
                select(
                    exists().where(
                        DocumentChunk.document_version_id == version.id,
                        DocumentChunk.embedding_model_id == model.id,
                        DocumentChunk.metadata_["chunker_version"].astext == chunker_version,
                    )
                )
            )
            if same_chunker:
                return "already_indexed"
        return None

    async def _record_failure(self, job: ClaimedJob, exc: BaseException) -> JobOutcome:
        """Erreur : `retry_wait` (délai exponentiel) ou `failed` (définitive ou essais épuisés)."""
        code, definitive = classify_error(exc)
        message = error_message(exc)
        async with self.session_factory() as s:
            try:
                row = await _lock_owned(s, job.id, self.config.worker_id)
            except LeaseLostError as lost:
                logger.warning("%s (erreur ignorée : %s)", lost, message)
                return JobOutcome(job.id, "lease_lost", error_code=code)
            failed = definitive or row.attempts >= row.max_attempts
            values: dict[str, Any] = {
                "last_error_code": code,
                "last_error": message,
                "locked_until": None,
            }
            if failed:
                values |= {"status": "failed", "finished_at": func.now()}
            else:
                delay = retry_delay_s(row.attempts, self.config.retry_base_s)
                values |= {
                    "status": "retry_wait",
                    "run_after": func.now() + timedelta(seconds=delay),
                }
            await s.execute(update(Job).where(Job.id == job.id).values(**values))
            if failed:
                await _mark_versions_failed(s, [job.id])
                await equivalence.mark_failed(s, [job.id])
            await s.commit()
        status = "failed" if failed else "retry_wait"
        log = logger.error if failed else logger.warning
        log("Job %s : %s (%s) : %s", job.id, status, code, message)
        if failed:
            # « Alerte staff » (SA-14 §5.3) : visible dans /staff/sync-jobs?status=failed.
            logger.error("ALERTE : job %s en échec définitif, relance manuelle possible.", job.id)
        return JobOutcome(job.id, status, error_code=code)


async def run_once(
    *,
    session_factory: SessionFactory,
    store: VectorStore,
    storage: FileStorage,
    components: RagComponents | None = None,
    config: WorkerConfig | None = None,
    settings: Settings | None = None,
    http: httpx.AsyncClient | None = None,
    max_jobs: int | None = None,
) -> PassReport:
    """Une passe du worker (tests, scénarios de bout en bout, diagnostic).

    Sans `components`, ceux de la configuration (`build_components`) sont utilisés.

    Avec les fixtures de test liées à une seule connexion, passer une fabrique qui crée des
    sessions en mode `create_savepoint` : chaque étape « commite » un savepoint.
    """
    worker = Worker(
        session_factory=session_factory,
        store=store,
        storage=storage,
        components=components or build_components(settings),
        config=config,
        settings=settings,
        http=http,
    )
    return await worker.run_once(max_jobs=max_jobs)


# --- Point d'entrée ----------------------------------------------------------------------------


async def main(argv: Sequence[str] | None = None) -> int:
    from app.core.db import dispose_engine, get_sessionmaker
    from app.core.logging import configure_logging
    from app.core.storage import get_storage

    parser = argparse.ArgumentParser(description="Worker de la file de jobs (SA-49).")
    parser.add_argument("--once", action="store_true", help="une seule passe puis arrêt")
    args = parser.parse_args(argv)

    settings = get_settings()
    configure_logging(settings.log_level, json_output=settings.log_json)
    worker = Worker(
        session_factory=get_sessionmaker(),
        store=await VectorStore.connect(settings),
        storage=get_storage(),
        components=build_components(settings),
        config=WorkerConfig.from_settings(settings),
        settings=settings,
    )
    loop = asyncio.get_running_loop()
    for sig in (signal.SIGTERM, signal.SIGINT):
        with contextlib.suppress(NotImplementedError):
            loop.add_signal_handler(sig, worker.stop_event.set)
    try:
        if args.once:
            report = await worker.run_once()
            print(
                f"Jobs repris : {len(report.recovered)} ; traités : {len(report.outcomes)} "
                f"{[o.status for o in report.outcomes]}"
                + (
                    f" ; upserts en attente : {report.upsert_paused}"
                    if report.upsert_paused
                    else ""
                )
            )
        else:
            await worker.run_forever()
    finally:
        await dispose_engine()
    return 0


if __name__ == "__main__":
    raise SystemExit(asyncio.run(main()))
