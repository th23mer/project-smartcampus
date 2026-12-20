"""Détection et enregistrement des changements de documents (SA-48, story SA-47).

Chaque ajout, nouvelle version, retrait (archivage, remplacement par une version publiée plus
récente), expiration ou suppression d'un document officiel est **enregistré** dans PostgreSQL :

- `job` (file générique, `job_type = 'vector_sync'`) : ce que le worker de synchronisation
  (vague B, SA-49) devra faire ;
- `sync_job` (table fille 1-1) : **l'historique** du changement (document, version, opération,
  déclencheur, modèle d'embedding, version du découpeur).

Règles (code déterministe, aucune IA, SA-14 §5.1 et §6.2) :

1. L'écriture se fait **dans la transaction de l'appelant** : pas de commit ici. Si l'appelant
   annule (fichier refusé, erreur de base), le changement disparaît avec lui.
2. **Pas de doublon** : `dedup_key = vector_sync:<version>:<opération>:<modèle>:<découpeur>`.
   L'index unique partiel `uq_job_dedup_active` (jobs `queued`, `running`, `retry_wait`)
   garantit qu'un même changement enregistré deux fois ne crée qu'un seul job actif : on renvoie
   alors le job existant. Une fois ce job terminé, le même changement peut être ré-enregistré
   (relance, réindexation).
3. **Ordre par document** : `concurrency_key = document:<uuid>` ; le worker ne traite jamais deux
   jobs du même document en parallèle (un `upsert` et un `delete` ne se croisent pas).
4. La cible vectorielle est le **modèle d'embedding actif** (`embedding_model.is_active`) et la
   version du découpeur configuré. Sans modèle actif, le changement est quand
   même enregistré, sans cible (`embedding_model_id` NULL) : un `upsert` attend en file qu'un
   modèle soit activé, un `delete` est traité tout de suite.

Correspondance événement → (opération, déclencheur) : voir `DocumentChange` et `CHANGE_SPECS`.
"""

from __future__ import annotations

import uuid
from dataclasses import dataclass
from enum import StrEnum

from sqlalchemy import ColumnElement, Select, func, or_, select, text
from sqlalchemy.dialects.postgresql import insert as pg_insert
from sqlalchemy.ext.asyncio import AsyncSession

from app.core.config import get_settings
from app.models import enums
from app.models.documents import Document, DocumentVersion, EmbeddingModel
from app.models.jobs import Job, SyncJob
from app.rag.bge_m3 import BgeM3Embedder

#: Type de job de la file générique pour la synchronisation vectorielle.
VECTOR_SYNC_JOB_TYPE = "vector_sync"

#: Version historique conservée pour les jobs en attente sans composants configurés.
CHUNKER_VERSION = "chunker-v1"

#: Cible d'un changement enregistré sans modèle d'embedding actif (clé de dédoublonnage).
NO_MODEL_KEY = "no-model"

#: Statuts « actifs » couverts par l'index unique partiel `uq_job_dedup_active`.
ACTIVE_JOB_STATUSES: tuple[str, ...] = ("queued", "running", "retry_wait")


class SyncOperation(StrEnum):
    """Opération demandée au worker (enum `sync_job.operation`)."""

    UPSERT = "upsert"  # découper, vectoriser, écrire les passages de la version
    DELETE = "delete"  # retirer les passages de la version (PostgreSQL + Chroma)


class SyncTrigger(StrEnum):
    """Déclencheur du changement (enum `sync_job.trigger`)."""

    VERSION_CREATED = "version_created"
    ARCHIVED = "archived"
    EXPIRED = "expired"
    MODEL_CHANGED = "model_changed"
    MANUAL_RETRY = "manual_retry"


class DocumentChange(StrEnum):
    """Événements métier d'un document, vus par les services (SA-41, SA-42, SA-50)."""

    #: Ajout d'un document (version 1) ou modification (nouvelle version).
    VERSION_ADDED = "version_added"
    #: Retrait : document archivé, ou version remplacée par une version publiée plus récente.
    VERSION_ARCHIVED = "version_archived"
    #: Version arrivée à échéance (`valid_to` dépassé), nettoyage par tâche planifiée.
    VERSION_EXPIRED = "version_expired"
    #: Changement du modèle d'embedding actif : réindexation.
    MODEL_CHANGED = "model_changed"
    #: Relance manuelle par un administrateur.
    MANUAL_RETRY = "manual_retry"


@dataclass(frozen=True)
class ChangeSpec:
    operation: SyncOperation
    trigger: SyncTrigger


#: Table de correspondance événement → (opération, déclencheur), seule source de vérité.
CHANGE_SPECS: dict[DocumentChange, ChangeSpec] = {
    DocumentChange.VERSION_ADDED: ChangeSpec(SyncOperation.UPSERT, SyncTrigger.VERSION_CREATED),
    DocumentChange.VERSION_ARCHIVED: ChangeSpec(SyncOperation.DELETE, SyncTrigger.ARCHIVED),
    DocumentChange.VERSION_EXPIRED: ChangeSpec(SyncOperation.DELETE, SyncTrigger.EXPIRED),
    DocumentChange.MODEL_CHANGED: ChangeSpec(SyncOperation.UPSERT, SyncTrigger.MODEL_CHANGED),
    DocumentChange.MANUAL_RETRY: ChangeSpec(SyncOperation.UPSERT, SyncTrigger.MANUAL_RETRY),
}


def _chunker_version() -> str:
    if get_settings().rag_components == "bge-m3":
        return BgeM3Embedder.chunker_version
    return CHUNKER_VERSION


def build_dedup_key(
    *,
    document_version_id: uuid.UUID,
    operation: str,
    embedding_model_id: uuid.UUID | None,
    chunker_version: str | None = None,
) -> str:
    """Clé stable d'un changement : même version, même opération, même cible = même clé."""
    return (
        f"{VECTOR_SYNC_JOB_TYPE}:{document_version_id}:{operation}:"
        f"{embedding_model_id or NO_MODEL_KEY}:{chunker_version or _chunker_version()}"
    )


def concurrency_key_for(document_id: uuid.UUID) -> str:
    """Clé de sérialisation : un seul job `running` par document."""
    return f"document:{document_id}"


async def get_active_embedding_model_id(session: AsyncSession) -> uuid.UUID | None:
    """Identifiant du modèle d'embedding actif ; `None` s'il n'y en a pas encore."""
    return await session.scalar(select(EmbeddingModel.id).where(EmbeddingModel.is_active.is_(True)))


def _check_enum(value: str, allowed: tuple[str, ...], field: str) -> str:
    if value not in allowed:
        raise ValueError(f"{field} invalide : {value!r} (attendu : {', '.join(allowed)}).")
    return value


async def record_document_change(
    session: AsyncSession,
    *,
    document_version: DocumentVersion,
    operation: str,
    trigger: str,
    requested_by: uuid.UUID | None,
) -> Job:
    """Enregistre un changement de document : `job` (file) + `sync_job` (historique).

    - `operation` : valeur de `sync_job.operation` (`upsert`, `delete`) ;
    - `trigger` : valeur de `sync_job.trigger` (`version_created`, `archived`, `expired`,
      `model_changed`, `manual_retry`) ;
    - `requested_by` : compte à l'origine du changement (`None` = système, tâche planifiée).

    Écrit dans la transaction de l'appelant, **sans commit**. Si un job identique
    (même `dedup_key`) est déjà actif, aucune ligne n'est créée et ce job est renvoyé.
    Sans modèle d'embedding actif, le job est enregistré sans cible et attend le modèle.
    Lève `ValueError` sur une opération ou un déclencheur inconnu (erreur de programmation).
    """
    _check_enum(operation, enums.SYNC_OPERATION, "operation")
    _check_enum(trigger, enums.SYNC_TRIGGER, "trigger")

    # La version doit exister en base (FK de sync_job) : on vide les écritures en attente.
    await session.flush()
    if document_version.id is None:
        raise ValueError("La version du document doit être enregistrée avant son changement.")

    model_id = await get_active_embedding_model_id(session)
    chunker_version = _chunker_version()
    dedup_key = build_dedup_key(
        document_version_id=document_version.id,
        operation=operation,
        embedding_model_id=model_id,
        chunker_version=chunker_version,
    )

    # INSERT … ON CONFLICT DO NOTHING sur l'index partiel des jobs actifs : sûr même si deux
    # transactions enregistrent le même changement en même temps.
    stmt = (
        pg_insert(Job)
        .values(
            job_type=VECTOR_SYNC_JOB_TYPE,
            dedup_key=dedup_key,
            concurrency_key=concurrency_key_for(document_version.document_id),
            requested_by=requested_by,
            payload={"operation": operation, "trigger": trigger},
        )
        .on_conflict_do_nothing(
            index_elements=[Job.dedup_key],
            index_where=text("status IN ('queued','running','retry_wait')"),
        )
        .returning(Job.id)
    )
    job_id = await session.scalar(stmt)

    if job_id is None:
        # Même changement déjà en file : on renvoie le job actif existant (pas de doublon).
        existing = await session.scalar(
            select(Job).where(Job.dedup_key == dedup_key, Job.status.in_(ACTIVE_JOB_STATUSES))
        )
        if existing is None:  # pragma: no cover - le job a fini entre-temps : on réessaie
            return await record_document_change(
                session,
                document_version=document_version,
                operation=operation,
                trigger=trigger,
                requested_by=requested_by,
            )
        return existing

    session.add(
        SyncJob(
            job_id=job_id,
            document_id=document_version.document_id,
            document_version_id=document_version.id,
            operation=operation,
            trigger=trigger,
            embedding_model_id=model_id,
            chunker_version=chunker_version,
        )
    )
    await session.flush()
    job = await session.get(Job, job_id)
    assert job is not None
    return job


async def record_change(
    session: AsyncSession,
    *,
    document_version: DocumentVersion,
    change: DocumentChange,
    requested_by: uuid.UUID | None,
) -> Job:
    """Variante typée : l'appelant nomme l'événement métier, la table `CHANGE_SPECS` décide."""
    spec = CHANGE_SPECS[change]
    return await record_document_change(
        session,
        document_version=document_version,
        operation=spec.operation.value,
        trigger=spec.trigger.value,
        requested_by=requested_by,
    )


async def record_document_withdrawal(
    session: AsyncSession,
    *,
    document_id: uuid.UUID,
    trigger: str = SyncTrigger.ARCHIVED.value,
    requested_by: uuid.UUID | None,
) -> list[Job]:
    """Retrait d'un document entier : un job `delete` par version encore présente dans l'index.

    Sont concernées les versions dont `index_status` n'est pas `removed` (une version encore en
    file d'indexation est aussi retirée : le worker traite les jobs d'un document dans l'ordre).
    """
    _check_enum(trigger, enums.SYNC_TRIGGER, "trigger")
    versions = (
        await session.scalars(
            select(DocumentVersion)
            .where(
                DocumentVersion.document_id == document_id,
                DocumentVersion.index_status != "removed",
            )
            .order_by(DocumentVersion.version_number)
        )
    ).all()
    return [
        await record_document_change(
            session,
            document_version=v,
            operation=SyncOperation.DELETE.value,
            trigger=trigger,
            requested_by=requested_by,
        )
        for v in versions
    ]


# --- Lecture de l'historique (route staff `GET /staff/sync-jobs`) ------------------------------


@dataclass(frozen=True)
class SyncJobFilters:
    """Filtres de l'historique ; `institution_ids = None` = toutes les institutions (admin).

    Un périmètre (responsable) couvre ses institutions **et** les documents communs
    (`institution_id` NULL), comme la lecture des documents (décision 3 du brief B)."""

    institution_ids: set[uuid.UUID] | None
    document_id: uuid.UUID | None = None
    document_version_id: uuid.UUID | None = None
    statuses: tuple[str, ...] = ()
    operation: str | None = None


def in_document_scope(institution_ids: set[uuid.UUID]) -> ColumnElement[bool]:
    """Condition de périmètre d'un responsable : ses institutions + les documents communs."""
    return or_(Document.institution_id.is_(None), Document.institution_id.in_(institution_ids))


def _history_query(filters: SyncJobFilters) -> Select[tuple[Job, SyncJob]]:
    stmt = (
        select(Job, SyncJob)
        .join(SyncJob, SyncJob.job_id == Job.id)
        .join(Document, Document.id == SyncJob.document_id)
    )
    if filters.institution_ids is not None:
        stmt = stmt.where(in_document_scope(filters.institution_ids))
    if filters.document_id is not None:
        stmt = stmt.where(SyncJob.document_id == filters.document_id)
    if filters.document_version_id is not None:
        stmt = stmt.where(SyncJob.document_version_id == filters.document_version_id)
    if filters.statuses:
        stmt = stmt.where(Job.status.in_(filters.statuses))
    if filters.operation is not None:
        stmt = stmt.where(SyncJob.operation == filters.operation)
    return stmt


async def list_sync_jobs(
    session: AsyncSession, filters: SyncJobFilters, *, offset: int, limit: int
) -> tuple[list[tuple[Job, SyncJob]], int]:
    """Historique paginé des changements, du plus récent au plus ancien."""
    base = _history_query(filters)
    total = await session.scalar(select(func.count()).select_from(base.subquery())) or 0
    rows = await session.execute(
        base.order_by(Job.created_at.desc(), Job.id.desc()).offset(offset).limit(limit)
    )
    return [(job, sync) for job, sync in rows], total


async def get_sync_job(
    session: AsyncSession, job_id: uuid.UUID, institution_ids: set[uuid.UUID] | None
) -> tuple[Job, SyncJob] | None:
    """Un changement de l'historique ; `None` s'il n'existe pas ou est hors périmètre."""
    row = (
        await session.execute(
            _history_query(SyncJobFilters(institution_ids=institution_ids)).where(Job.id == job_id)
        )
    ).first()
    return (row[0], row[1]) if row else None
