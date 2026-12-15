"""Historique des changements de documents et de leur synchronisation vectorielle (SA-48).

Routes staff (SA-5 §5.11, matrice §4 : responsables IIT / ISB dans leur périmètre, admin) :

- `GET /staff/sync-jobs` : historique paginé (`page`, `page_size`), filtrable par document,
  version, statut et opération, du plus récent au plus ancien ;
- `GET /staff/sync-jobs/{job_id}` : un changement.

Un responsable ne voit que les documents de son institution ; hors périmètre → 404
(SA-5 §1.3, règle S). La direction n'a pas accès à ces routes techniques (matrice SA-5).
Les lignes sont écrites par `app/services/documents/changes.py`, jamais par ces routes.
"""

from __future__ import annotations

import uuid
from datetime import datetime
from typing import Annotated, Literal

from fastapi import APIRouter, Depends, Query
from pydantic import BaseModel, Field
from sqlalchemy.ext.asyncio import AsyncSession

from app.core.db import get_session
from app.core.errors import AppError, ErrorCode
from app.core.pagination import Page, PageParamsDep
from app.core.security import CurrentUser, Role, require_roles
from app.models.jobs import Job, SyncJob
from app.schemas.common import ErrorResponse
from app.services.catalogue.publication import lead_institution_ids
from app.services.documents import changes as svc

SessionDep = Annotated[AsyncSession, Depends(get_session)]

#: Matrice SA-5 §4 : `GET /sync-jobs` → IIT (S), ISB (S), Adm.
READERS = (Role.IIT_ACADEMIC_LEAD, Role.ISB_ACADEMIC_LEAD, Role.PLATFORM_ADMIN)
ReaderDep = Annotated[CurrentUser, Depends(require_roles(*READERS))]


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
    requested_by: uuid.UUID | None
    chunker_version: str
    chunks_written: int | None
    created_at: datetime
    started_at: datetime | None
    finished_at: datetime | None

    @classmethod
    def build(cls, job: Job, sync: SyncJob) -> SyncJobOut:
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
            requested_by=job.requested_by,
            chunker_version=sync.chunker_version,
            chunks_written=sync.chunks_written,
            created_at=job.created_at,
            started_at=job.started_at,
            finished_at=job.finished_at,
        )


async def _scope(session: AsyncSession, user: CurrentUser) -> set[uuid.UUID] | None:
    """`None` = toutes les institutions (admin) ; sinon les institutions du responsable."""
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
    return Page[SyncJobOut].build([SyncJobOut.build(j, s) for j, s in rows], total, page)


@router.get("/{job_id}", response_model=SyncJobOut, summary="Lire un changement")
async def get_sync_job(job_id: uuid.UUID, session: SessionDep, user: ReaderDep) -> SyncJobOut:
    row = await svc.get_sync_job(session, job_id, await _scope(session, user))
    if row is None:
        raise AppError(ErrorCode.NOT_FOUND)
    return SyncJobOut.build(*row)
