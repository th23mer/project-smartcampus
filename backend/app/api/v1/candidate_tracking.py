"""Routes du tableau de suivi des candidats (SA-97), en lecture seule et réservées au staff.

Accès : responsables IIT/ISB sur leur établissement (hors brouillons) ; responsable entretiens à
partir de l'étape d'entretien. Les actions restent sur `/preregistrations` et `/appointments`.
"""

from __future__ import annotations

import uuid
from typing import Annotated

from fastapi import APIRouter, Depends, Query
from sqlalchemy.ext.asyncio import AsyncSession

from app.core.db import get_session
from app.core.pagination import PageParamsDep
from app.core.security import CurrentUserDep
from app.schemas.candidate_tracking import (
    AppointmentFilter,
    TrackedCandidateDetail,
    TrackedCandidatePage,
)
from app.schemas.catalogue_common import AcademicYear
from app.schemas.common import ErrorResponse
from app.schemas.preregistrations import PreregistrationStatus
from app.services import candidate_tracking as svc

router = APIRouter(prefix="/candidate-tracking", tags=["Suivi des candidats (staff)"])

SessionDep = Annotated[AsyncSession, Depends(get_session)]


def _err(*codes: str) -> dict:
    return {"model": ErrorResponse, "description": "Codes : " + ", ".join(codes)}


COMMON = {401: _err("UNAUTHENTICATED"), 403: _err("FORBIDDEN")}


@router.get(
    "",
    response_model=TrackedCandidatePage,
    summary="Suivi des candidats : dossier, test et rendez-vous",
    responses=COMMON,
)
async def list_candidates(
    user: CurrentUserDep,
    session: SessionDep,
    params: PageParamsDep,
    q: Annotated[str | None, Query(max_length=200, description="Nom ou e-mail.")] = None,
    status_: Annotated[PreregistrationStatus | None, Query(alias="status")] = None,
    programme_id: Annotated[uuid.UUID | None, Query()] = None,
    academic_year: Annotated[AcademicYear | None, Query()] = None,
    appointment: Annotated[AppointmentFilter | None, Query()] = None,
) -> TrackedCandidatePage:
    return await svc.list_(
        session,
        user,
        params,
        search=q,
        status=status_,
        programme_id=programme_id,
        academic_year=academic_year,
        appointment=appointment,
    )


@router.get(
    "/{preregistration_id}",
    response_model=TrackedCandidateDetail,
    summary="Fiche de suivi : profil déclaré et rendez-vous du dossier",
    responses={**COMMON, 404: _err("NOT_FOUND")},
)
async def read_candidate(
    preregistration_id: uuid.UUID, user: CurrentUserDep, session: SessionDep
) -> TrackedCandidateDetail:
    return await svc.get(session, user, preregistration_id)
