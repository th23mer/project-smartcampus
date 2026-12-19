"""Historique des changements de documents et de leur synchronisation vectorielle (SA-48).

Routes staff (SA-5 §5.11, matrice §4 : responsables IIT / ISB dans leur périmètre, admin) :

- `GET /staff/sync-jobs` : historique paginé (`page`, `page_size`), filtrable par document,
  version, statut et opération, du plus récent au plus ancien ;
- `GET /staff/sync-jobs/{job_id}` : un changement ;
- `POST /staff/sync-jobs/{job_id}/retry` (SA-50) : relancer un job en échec (202) ;
- `POST /staff/sync-jobs/documents/{document_id}/retry` (SA-50) : relancer les derniers échecs
  d'un document (202).

Un responsable ne voit que les documents de son institution et les documents communs
(`institution_id` NULL) ; hors périmètre → 404
(SA-5 §1.3, règle S). La direction n'a pas accès à ces routes techniques (matrice SA-5).
Les lignes sont écrites par `app/services/documents/changes.py` et, pour les relances, par
`app/services/documents/recovery.py` (même périmètre que la lecture : responsable dans son
institution et sur les documents communs, admin partout).
"""

from __future__ import annotations

import uuid
from datetime import datetime
from typing import Annotated, Literal

from fastapi import APIRouter, Depends, Header, Query
from pydantic import BaseModel, Field
from sqlalchemy.ext.asyncio import AsyncSession

from app.core.db import get_session
from app.core.errors import AppError, ErrorCode
from app.core.pagination import Page, PageParamsDep
from app.core.security import CurrentUser, Role, require_roles
from app.models.jobs import Job, SyncJob
from app.rag.components import indexing_wait_reason
from app.schemas.common import ErrorResponse
from app.services.catalogue.publication import lead_institution_ids
from app.services.catalogue.tx import staff_transaction
from app.services.documents import changes as svc
from app.services.documents import recovery

SessionDep = Annotated[AsyncSession, Depends(get_session)]

#: Matrice SA-5 §4 : `GET /sync-jobs` → IIT (S), ISB (S), Adm.
READERS = (Role.IIT_ACADEMIC_LEAD, Role.ISB_ACADEMIC_LEAD, Role.PLATFORM_ADMIN)
ReaderDep = Annotated[CurrentUser, Depends(require_roles(*READERS))]
#: Relance (SA-50) : mêmes rôles et même périmètre que la lecture de l'historique.
RetryDep = ReaderDep

IdempotencyKey = Annotated[
    str | None,
    Header(
        alias="Idempotency-Key",
        description="UUID client (SA-5 §1.6) : une requête rejouée avec la même clé renvoie la "
        "réponse d'origine (middleware d'idempotence commun).",
    ),
]


def _err(*codes: str) -> dict:
    return {"model": ErrorResponse, "description": " / ".join(codes)}


router = APIRouter(
    prefix="/staff/sync-jobs",
    tags=["Documents : historique des changements (staff)"],
    responses={401: _err("UNAUTHENTICATED"), 403: _err("FORBIDDEN"), 404: _err("NOT_FOUND")},
)

JobStatus = Literal[
    "queued", "running", "retry_wait", "succeeded", "skipped", "failed", "cancelled"
]


class SyncJobOut(BaseModel):
    """Un changement enregistré (job `vector_sync` + sa ligne `sync_job`)."""

    id: uuid.UUID
    type: str = Field(examples=["vector_sync"])
    document_id: uuid.UUID
    document_version_id: uuid.UUID
    operation: str = Field(description="`upsert` (indexer) ou `delete` (retirer).")
    trigger: str = Field(
        description="`version_created`, `archived`, `expired`, `model_changed`, `manual_retry`."
    )
    status: str
    attempts: int
    last_error: str | None
    waiting_reason: str | None = Field(
        description="Pourquoi une indexation en file attend (modèle absent) ; sinon `null`."
    )
    requested_by: uuid.UUID | None
    chunker_version: str
    chunks_written: int | None
    created_at: datetime
    started_at: datetime | None
    finished_at: datetime | None

    @classmethod
    def build(cls, job: Job, sync: SyncJob, wait_reason: str | None) -> SyncJobOut:
        """`wait_reason` : `indexing_wait_reason`, montrée pour les `upsert` en file."""
        waits = sync.operation == "upsert" and job.status in ("queued", "retry_wait")
        return cls(
            id=job.id,
            type=job.job_type,
            document_id=sync.document_id,
            document_version_id=sync.document_version_id,
            operation=sync.operation,
            trigger=sync.trigger,
            status=job.status,
            attempts=job.attempts,
            last_error=job.last_error,
            waiting_reason=wait_reason if waits else None,
            requested_by=job.requested_by,
            chunker_version=sync.chunker_version,
            chunks_written=sync.chunks_written,
            created_at=job.created_at,
            started_at=job.started_at,
            finished_at=job.finished_at,
        )


async def _scope(session: AsyncSession, user: CurrentUser) -> set[uuid.UUID] | None:
    """`None` = toutes les institutions (admin) ; sinon les institutions du responsable
    (les documents communs sont toujours inclus, voir `changes.in_document_scope`)."""
    if user.has_any_role(Role.PLATFORM_ADMIN):
        return None
    return await lead_institution_ids(session, user)


@router.get(
    "",
    response_model=Page[SyncJobOut],
    summary="Historique des changements de documents (synchronisation vectorielle)",
)
async def list_sync_jobs(
    session: SessionDep,
    user: ReaderDep,
    page: PageParamsDep,
    document_id: Annotated[uuid.UUID | None, Query(description="Filtrer par document.")] = None,
    document_version_id: Annotated[
        uuid.UUID | None, Query(description="Filtrer par version.")
    ] = None,
    status: Annotated[
        list[JobStatus] | None, Query(description="Filtre de statut (répétable).")
    ] = None,
    operation: Annotated[Literal["upsert", "delete"] | None, Query()] = None,
) -> Page[SyncJobOut]:
    filters = svc.SyncJobFilters(
        institution_ids=await _scope(session, user),
        document_id=document_id,
        document_version_id=document_version_id,
        statuses=tuple(status or ()),
        operation=operation,
    )
    rows, total = await svc.list_sync_jobs(session, filters, offset=page.offset, limit=page.limit)
    wait_reason = await indexing_wait_reason(session)
    items = [SyncJobOut.build(j, s, wait_reason) for j, s in rows]
    return Page[SyncJobOut].build(items, total, page)


@router.get("/{job_id}", response_model=SyncJobOut, summary="Lire un changement")
async def get_sync_job(job_id: uuid.UUID, session: SessionDep, user: ReaderDep) -> SyncJobOut:
    row = await svc.get_sync_job(session, job_id, await _scope(session, user))
    if row is None:
        raise AppError(ErrorCode.NOT_FOUND)
    return SyncJobOut.build(*row, await indexing_wait_reason(session))


# --- Relances (SA-50) ---------------------------------------------------------------------------

RETRY_ERRORS: dict[int | str, dict] = {
    409: _err("INVALID_STATUS_TRANSITION"),
}


@router.post(
    "/{job_id}/retry",
    status_code=202,
    response_model=SyncJobOut,
    responses=RETRY_ERRORS,
    summary="Relancer un traitement en échec",
    description="Crée un nouveau job (déclencheur `manual_retry`, même version et même "
    "opération) à partir d'un job `failed` ou `cancelled`. L'ancien job reste dans "
    "l'historique. Aucun doublon : relancer deux fois le même job → 409 `already_retried` ; "
    "si un job identique est déjà en file, c'est lui qui est renvoyé.",
)
async def retry_sync_job(
    job_id: uuid.UUID,
    session: SessionDep,
    user: RetryDep,
    _idem: IdempotencyKey = None,
) -> SyncJobOut:
    async with staff_transaction(session, user):
        result = await recovery.retry_sync_job(
            session,
            job_id=job_id,
            institution_ids=await _scope(session, user),
            requested_by=user.id,
        )
        await session.refresh(result.job)
        out = SyncJobOut.build(result.job, result.sync, await indexing_wait_reason(session))
    return out


class SkippedRetryOut(BaseModel):
    """Échec non relancé et sa raison (`version_archived`, `already_done`…)."""

    job_id: uuid.UUID
    reason: str


class DocumentRetryOut(BaseModel):
    """Bilan d'une relance groupée des échecs d'un document."""

    document_id: uuid.UUID
    retried: list[SyncJobOut]
    skipped: list[SkippedRetryOut]


@router.post(
    "/documents/{document_id}/retry",
    status_code=202,
    response_model=DocumentRetryOut,
    summary="Relancer les traitements en échec d'un document",
    description="Pour chaque (version, opération) du document, relance le dernier job s'il "
    "est en échec et pas encore relancé. Les relances impossibles sont listées dans "
    "`skipped` avec leur raison.",
)
async def retry_document_failures(
    document_id: uuid.UUID,
    session: SessionDep,
    user: RetryDep,
    _idem: IdempotencyKey = None,
) -> DocumentRetryOut:
    async with staff_transaction(session, user):
        report = await recovery.retry_document_failures(
            session,
            document_id=document_id,
            institution_ids=await _scope(session, user),
            requested_by=user.id,
        )
        wait_reason = await indexing_wait_reason(session)
        retried = []
        for r in report.retried:
            await session.refresh(r.job)
            retried.append(SyncJobOut.build(r.job, r.sync, wait_reason))
        out = DocumentRetryOut(
            document_id=document_id,
            retried=retried,
            skipped=[SkippedRetryOut(job_id=j, reason=why) for j, why in report.skipped],
        )
    return out
