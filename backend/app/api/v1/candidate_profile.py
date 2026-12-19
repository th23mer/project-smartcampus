"""Profil candidat déclaré (SA-74) : `GET` et `PUT /candidates/me/profile`.

Accès : le candidat sur **son** profil uniquement (le staff → 403). Le profil pré-remplit la
pré-inscription et sert au contrôle de complétude et à l'éligibilité (code).
"""

from __future__ import annotations

from typing import Annotated

from fastapi import APIRouter, Depends
from sqlalchemy.ext.asyncio import AsyncSession

from app.core.db import get_session
from app.core.security import CurrentUserDep
from app.schemas.candidate_profile import CandidateProfileIn, CandidateProfileOut
from app.schemas.common import ErrorResponse
from app.services import candidate_profile as svc

router = APIRouter(prefix="/candidates/me", tags=["Candidats"])

SessionDep = Annotated[AsyncSession, Depends(get_session)]

COMMON = {
    401: {"model": ErrorResponse, "description": "Codes : UNAUTHENTICATED"},
    403: {"model": ErrorResponse, "description": "Codes : FORBIDDEN (compte staff)"},
}


@router.get(
    "/profile",
    response_model=CandidateProfileOut,
    summary="Lire mon profil candidat",
    responses={**COMMON, 404: {"model": ErrorResponse, "description": "Codes : NOT_FOUND"}},
)
async def read_my_profile(user: CurrentUserDep, session: SessionDep) -> CandidateProfileOut:
    return await svc.get_mine(session, user)


@router.put(
    "/profile",
    response_model=CandidateProfileOut,
    summary="Créer ou remplacer mon profil candidat (données déclarées)",
    responses=COMMON,
)
async def replace_my_profile(
    data: CandidateProfileIn, user: CurrentUserDep, session: SessionDep
) -> CandidateProfileOut:
    """Remplace les informations **déclarées** (bac, années d'études, diplôme du supérieur) ;
    les relevés vérifiés par le staff restent intacts. Le profil enregistré ici est `confirmed`."""
    return await svc.replace_mine(session, user, data)
