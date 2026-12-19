"""Modifications, suppressions et erreurs de la synchronisation vectorielle (SA-50, story SA-47).

Trois services, en code déterministe (aucune IA, SA-14 §5.3 à §5.5) :

1. **Relance d'un job en échec** (`retry_sync_job`) : un job `vector_sync` `failed` (ou
   `cancelled`, état prévu par la machine à états SA-14 §5.2) est relancé par un **nouveau job**
   (SA-14 §5.4 : « relance manuelle = nouveau job »), même version et même opération,
   déclencheur `manual_retry`. L'ancien job reste `failed` dans l'historique (décision 1 de la
   vague B : rien n'est supprimé) ; sa colonne `result` reçoit `retried_by` = le nouveau job.
2. **Relance groupée** (`retry_document_failures`) : les derniers échecs non relancés de chaque
   (version, opération) d'un document.
3. **Expiration** (`expire_versions`) : une version publiée dont `valid_to` (exclue) est passée
   est déjà invisible au RAG (filtre de date de `v_searchable_chunk`) ; cette passe l'**archive**
   (`published → archived`, ligne `status_history` d'acteur `system`) et crée le job `delete`
   (`trigger = expired`) qui nettoie ses passages (SA-14 §5.1 et §5.5).

**Jamais de doublon** :

- *jobs* : la ligne du job en échec est verrouillée (`SELECT … FOR UPDATE`) pendant la relance,
  donc deux relances simultanées du même job sont sérialisées et la seconde voit `retried_by`
  (409 `already_retried`). Deux échecs différents de la même (version, opération) aboutissent au
  même job actif grâce à `dedup_key` (index unique partiel `uq_job_dedup_active`, SA-48) ;
- *passages* : le worker réécrit les passages d'une version avec des identifiants déterministes
  (uuid5 de version, modèle, rang, SA-46) après avoir supprimé les anciens : rejouer une
  indexation donne exactement le même ensemble de passages.

Le contrôle des droits (rôle, périmètre) est fait par l'appelant : ces services reçoivent le
périmètre (`institution_ids`, `None` = toutes les institutions) déjà calculé ; un périmètre
couvre aussi les documents communs (`institution_id` NULL, `changes.in_document_scope`).
"""

from __future__ import annotations

import logging
import uuid
from dataclasses import dataclass, field
from datetime import date
from typing import Any

from sqlalchemy import select
from sqlalchemy.ext.asyncio import AsyncSession

from app.core.errors import AppError, ErrorCode
from app.models.audit import StatusHistory
from app.models.documents import Document, DocumentVersion
from app.models.jobs import Job, SyncJob
from app.services.catalogue.publication import today_tunis
from app.services.documents.changes import (
    ACTIVE_JOB_STATUSES,
    DocumentChange,
    SyncOperation,
    SyncTrigger,
    build_dedup_key,
    get_active_embedding_model_id,
    get_sync_job,
    in_document_scope,
    record_change,
    record_document_change,
)

logger = logging.getLogger("app.documents.recovery")

#: Statuts d'un job qui peuvent être relancés à la main (SA-14 §5.2).
RETRYABLE_STATUSES: tuple[str, ...] = ("failed", "cancelled")

#: Clé posée dans `job.result` de l'ancien job : identifiant du job qui l'a relancé.
RETRIED_BY_KEY = "retried_by"


# --- Raisons de refus (details.reason des 409) --------------------------------------------------


class RetryRefusal:
    """Valeurs de `details.reason` quand une relance est refusée (409)."""

    #: Le job n'est ni `failed` ni `cancelled` (encore actif, ou terminé avec succès).
    NOT_RETRYABLE_STATUS = "not_retryable_status"
    #: Ce job a déjà été relancé : la relance existante est indiquée (`retry_job_id`).
    ALREADY_RETRIED = "already_retried"
    #: Indexer une version (ou un document) archivée n'a plus de sens : seul `delete` est permis.
    VERSION_ARCHIVED = "version_archived"
    #: Le résultat attendu est déjà atteint (version indexée avec le modèle actif, ou retirée).
    ALREADY_DONE = "already_done"


def _refuse(reason: str, **details: Any) -> AppError:
    messages = {
        RetryRefusal.NOT_RETRYABLE_STATUS: "Seul un traitement en échec ou annulé peut être "
        "relancé.",
        RetryRefusal.ALREADY_RETRIED: "Ce traitement a déjà été relancé.",
        RetryRefusal.VERSION_ARCHIVED: "Version ou document retiré : l'indexation ne peut plus "
        "être relancée.",
        RetryRefusal.ALREADY_DONE: "Rien à relancer : le résultat attendu est déjà atteint.",
    }
    return AppError(
        ErrorCode.INVALID_STATUS_TRANSITION,
        message=messages[reason],
        details={"reason": reason, **{k: str(v) for k, v in details.items()}},
    )


# --- Relance d'un job ---------------------------------------------------------------------------


@dataclass(frozen=True)
class RetryResult:
    """Résultat d'une relance : le job relancé (en échec) et le job actif qui le remplace."""

    failed_job_id: uuid.UUID
    job: Job
    sync: SyncJob
    #: `False` si un job identique était déjà actif (aucune ligne créée, pas de doublon).
    created: bool


async def _lock_job(session: AsyncSession, job_id: uuid.UUID) -> Job:
    """Relit le job en le verrouillant ; sérialise les relances concurrentes du même job."""
    job = await session.scalar(
        select(Job)
        .where(Job.id == job_id)
        .with_for_update()
        .execution_options(populate_existing=True)
    )
    if job is None:  # pragma: no cover - supprimé entre la lecture et le verrou
        raise AppError(ErrorCode.NOT_FOUND)
    return job


async def _check_retry_target(
    session: AsyncSession, sync: SyncJob, version: DocumentVersion, model_id: uuid.UUID
) -> None:
    """Refuse une relance inutile ou impossible (état de la version, SA-14 §5.1)."""
    if sync.operation == SyncOperation.UPSERT:
        document = await session.get(Document, version.document_id)
        assert document is not None  # clé étrangère
        if version.publication_status == "archived" or document.archived_at is not None:
            raise _refuse(RetryRefusal.VERSION_ARCHIVED, document_version_id=version.id)
        if version.index_status == "indexed" and version.indexed_model_id == model_id:
            raise _refuse(RetryRefusal.ALREADY_DONE, index_status=version.index_status)
    elif version.index_status == "removed":
        raise _refuse(RetryRefusal.ALREADY_DONE, index_status=version.index_status)


async def _retry_locked(
    session: AsyncSession, job: Job, sync: SyncJob, requested_by: uuid.UUID | None
) -> RetryResult:
    """Relance d'un job déjà verrouillé (transaction de l'appelant, sans commit)."""
    if job.status not in RETRYABLE_STATUSES:
        raise _refuse(RetryRefusal.NOT_RETRYABLE_STATUS, current_status=job.status)
    previous = (job.result or {}).get(RETRIED_BY_KEY) if isinstance(job.result, dict) else None
    if previous:
        raise _refuse(RetryRefusal.ALREADY_RETRIED, retry_job_id=previous)

    version = await session.get(DocumentVersion, sync.document_version_id, populate_existing=True)
    assert version is not None  # clé étrangère
    model_id = await get_active_embedding_model_id(session)
    await _check_retry_target(session, sync, version, model_id)

    # Un job identique est-il déjà en file ? (autre échec relancé, réindexation…)
    dedup_key = build_dedup_key(
        document_version_id=version.id, operation=sync.operation, embedding_model_id=model_id
    )
    already_active = await session.scalar(
        select(Job.id).where(Job.dedup_key == dedup_key, Job.status.in_(ACTIVE_JOB_STATUSES))
    )
    if sync.operation == SyncOperation.UPSERT:
        new_job = await record_change(
            session,
            document_version=version,
            change=DocumentChange.MANUAL_RETRY,
            requested_by=requested_by,
        )
    else:
        # `MANUAL_RETRY` correspond à un `upsert` : on garde ici l'opération d'origine.
        new_job = await record_document_change(
            session,
            document_version=version,
            operation=sync.operation,
            trigger=SyncTrigger.MANUAL_RETRY.value,
            requested_by=requested_by,
        )
    created = already_active is None
    if created:
        new_job.payload = {**new_job.payload, "retry_of": str(job.id)}
    # L'ancien job reste `failed` (historique) ; il pointe vers sa relance.
    job.result = {
        **(job.result if isinstance(job.result, dict) else {}),
        RETRIED_BY_KEY: str(new_job.id),
    }
    await session.flush()
    new_sync = await session.get(SyncJob, new_job.id)
    assert new_sync is not None
    logger.info(
        "Relance du job %s → job %s (%s, %s)",
        job.id,
        new_job.id,
        sync.operation,
        "créé" if created else "déjà actif",
    )
    return RetryResult(failed_job_id=job.id, job=new_job, sync=new_sync, created=created)


async def retry_sync_job(
    session: AsyncSession,
    *,
    job_id: uuid.UUID,
    institution_ids: set[uuid.UUID] | None,
    requested_by: uuid.UUID | None,
) -> RetryResult:
    """Relance un job `vector_sync` en échec, **dans la transaction de l'appelant** (sans commit).

    - 404 `NOT_FOUND` : job inconnu ou hors périmètre (`institution_ids`) ;
    - 409 `INVALID_STATUS_TRANSITION` : job ni `failed` ni `cancelled`, déjà relancé, version
      archivée (pour un `upsert`), ou résultat déjà atteint (`details.reason`, voir
      `RetryRefusal`).

    Sans modèle d'embedding actif, la relance est enregistrée et attend le modèle.
    """
    row = await get_sync_job(session, job_id, institution_ids)
    if row is None:
        raise AppError(ErrorCode.NOT_FOUND)
    job = await _lock_job(session, job_id)
    return await _retry_locked(session, job, row[1], requested_by)


# --- Relance groupée des échecs d'un document --------------------------------------------------


@dataclass
class DocumentRetryReport:
    """Bilan d'une relance groupée."""

    document_id: uuid.UUID
    retried: list[RetryResult] = field(default_factory=list)
    #: (job en échec, raison du refus) pour les échecs qui n'ont pas été relancés.
    skipped: list[tuple[uuid.UUID, str]] = field(default_factory=list)


async def latest_failures(
    session: AsyncSession, document_id: uuid.UUID
) -> list[tuple[Job, SyncJob]]:
    """Pour chaque (version, opération) du document, le **dernier** job s'il est en échec et
    n'a pas encore été relancé (un échec suivi d'un autre job est déjà dépassé)."""
    rows = (
        await session.execute(
            select(Job, SyncJob)
            .join(SyncJob, SyncJob.job_id == Job.id)
            .where(SyncJob.document_id == document_id)
            .order_by(
                SyncJob.document_version_id,
                SyncJob.operation,
                Job.created_at.desc(),
                Job.id.desc(),
            )
        )
    ).all()
    latest: dict[tuple[uuid.UUID, str], tuple[Job, SyncJob]] = {}
    for job, sync in rows:
        latest.setdefault((sync.document_version_id, sync.operation), (job, sync))
    return [
        (job, sync)
        for job, sync in latest.values()
        if job.status in RETRYABLE_STATUSES
        and not (isinstance(job.result, dict) and job.result.get(RETRIED_BY_KEY))
    ]


async def retry_document_failures(
    session: AsyncSession,
    *,
    document_id: uuid.UUID,
    institution_ids: set[uuid.UUID] | None,
    requested_by: uuid.UUID | None,
) -> DocumentRetryReport:
    """Relance les derniers échecs d'un document (transaction de l'appelant, sans commit).

    Le document est verrouillé (sérialise deux relances groupées) ; 404 s'il est inconnu ou
    hors périmètre. Un échec dont la relance est refusée (version archivée, déjà fait) est
    listé dans `skipped` avec sa raison, sans faire échouer les autres.
    """
    query = select(Document).where(Document.id == document_id)
    if institution_ids is not None:
        query = query.where(in_document_scope(institution_ids))
    document = await session.scalar(
        query.with_for_update().execution_options(populate_existing=True)
    )
    if document is None:
        raise AppError(ErrorCode.NOT_FOUND)

    report = DocumentRetryReport(document_id=document_id)
    for job, sync in await latest_failures(session, document_id):
        locked = await _lock_job(session, job.id)
        try:
            async with session.begin_nested():
                report.retried.append(await _retry_locked(session, locked, sync, requested_by))
        except AppError as exc:
            if exc.code != ErrorCode.INVALID_STATUS_TRANSITION:
                raise
            reason = exc.details.get("reason", "") if isinstance(exc.details, dict) else ""
            report.skipped.append((job.id, reason))
    return report


# --- Expiration des versions --------------------------------------------------------------------


@dataclass
class ExpirationReport:
    """Bilan d'une passe d'expiration."""

    today: date
    #: Versions archivées par cette passe (`published → archived`, acteur `system`).
    archived: list[uuid.UUID] = field(default_factory=list)
    #: Versions pour lesquelles un job `delete` (`expired`) est en file.
    queued: list[uuid.UUID] = field(default_factory=list)
    #: Versions dont le dernier `delete` a échoué : relance manuelle attendue, pas automatique.
    waiting_manual_retry: list[uuid.UUID] = field(default_factory=list)


async def expired_version_ids(session: AsyncSession, today: date) -> list[uuid.UUID]:
    """Versions encore publiées dont la validité est terminée (`valid_to <= today`, borne
    exclue) : elles sont à archiver."""
    rows = await session.scalars(
        select(DocumentVersion.id)
        .where(
            DocumentVersion.publication_status == "published",
            DocumentVersion.valid_to.is_not(None),
            DocumentVersion.valid_to <= today,
        )
        .order_by(DocumentVersion.valid_to, DocumentVersion.id)
    )
    return list(rows)


async def _last_delete_status(session: AsyncSession, version_id: uuid.UUID) -> str | None:
    return await session.scalar(
        select(Job.status)
        .join(SyncJob, SyncJob.job_id == Job.id)
        .where(
            SyncJob.document_version_id == version_id,
            SyncJob.operation == SyncOperation.DELETE.value,
        )
        .order_by(Job.created_at.desc(), Job.id.desc())
        .limit(1)
    )


async def expire_versions(session: AsyncSession, *, today: date | None = None) -> ExpirationReport:
    """Passe planifiable : chaque version publiée expirée est archivée et ses passages retirés.

    Pour chaque version : `published → archived` avec une ligne `status_history` d'acteur
    `system` (aucun utilisateur : `actor_user_id` NULL, `requires_human = false`), puis un job
    `delete` (`trigger = expired`) si ses passages ne sont pas déjà retirés.

    Idempotente : une version archivée n'est plus reprise, et `dedup_key` évite tout doublon de
    job. Une version dont le dernier `delete` a échoué est archivée mais son retrait n'est pas
    relancé automatiquement (SA-14 §5.4 : l'échec définitif attend une relance manuelle). Écrit
    dans la transaction de l'appelant, sans commit.
    """
    report = ExpirationReport(today=today or today_tunis())
    for version_id in await expired_version_ids(session, report.today):
        version = await session.get(DocumentVersion, version_id, populate_existing=True)
        assert version is not None
        version.publication_status = "archived"
        session.add(
            StatusHistory(
                entity_type="document_version",
                entity_id=version.id,
                from_status="published",
                to_status="archived",
                actor_type="system",
                actor_user_id=None,
                requires_human=False,
                reason="Échéance de validité atteinte.",
                metadata_={"valid_to": str(version.valid_to), "today": str(report.today)},
            )
        )
        report.archived.append(version_id)
        if version.index_status == "removed":
            continue
        if await _last_delete_status(session, version_id) in RETRYABLE_STATUSES:
            report.waiting_manual_retry.append(version_id)
            continue
        await record_change(
            session,
            document_version=version,
            change=DocumentChange.VERSION_EXPIRED,
            requested_by=None,
        )
        report.queued.append(version_id)
    return report


__all__ = [
    "RETRIED_BY_KEY",
    "RETRYABLE_STATUSES",
    "DocumentRetryReport",
    "ExpirationReport",
    "RetryRefusal",
    "RetryResult",
    "expire_versions",
    "expired_version_ids",
    "latest_failures",
    "retry_document_failures",
    "retry_sync_job",
]
