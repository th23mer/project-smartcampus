"""Orientation indicative du candidat connecté (SA-66) : `GET /orientation/recommendations`.

Même service que l'outil `recommend_orientation` de l'agent. Le domaine et l'objectif viennent du
profil déclaré. Profil incomplet : 200 avec `status = incomplete` et les questions à poser, sans
aucune recommandation.
"""

from __future__ import annotations

from typing import Annotated

from fastapi import APIRouter, Depends, Query
from sqlalchemy.ext.asyncio import AsyncSession

from app.core.config import Settings, get_settings
from app.core.db import get_session
from app.core.security import CurrentUserDep
from app.schemas.catalogue_common import AcademicYear
from app.schemas.common import ErrorResponse
from app.schemas.orientation import OrientationResult
from app.services import orientation as svc
from app.services.catalogue.publication import today_tunis

router = APIRouter(prefix="/orientation", tags=["Orientation"])


@router.get(
    "/recommendations",
    response_model=OrientationResult,
    summary="Formations recommandées pour mon profil (indicatif)",
    responses={
        401: {"model": ErrorResponse, "description": "Codes : UNAUTHENTICATED"},
        403: {"model": ErrorResponse, "description": "Codes : FORBIDDEN (compte staff)"},
    },
)
async def read_my_recommendations(
    user: CurrentUserDep,
    session: Annotated[AsyncSession, Depends(get_session)],
    settings: Annotated[Settings, Depends(get_settings)],
    academic_year: Annotated[AcademicYear | None, Query()] = None,
) -> OrientationResult:
    return await svc.recommend(
        session,
        user,
        academic_year=academic_year,
        as_of=today_tunis(),
        max_results=settings.orientation_max_recommendations,
    )
