"""Consentements du candidat (SA-5 : `GET /candidates/me/consents`, `PUT .../{consent_type}`).

Accès : le candidat sur **ses** consentements (le staff → 403). Jamais pré-coché ni déduit par
l'IA ; le retrait prend effet immédiatement. Sert notamment au consentement
`model_improvement` (ADR-07 §6 : utilisation anonymisée des conversations pour le RLHF).
"""

from __future__ import annotations

from typing import Annotated

from fastapi import APIRouter, Depends, Header
from sqlalchemy.ext.asyncio import AsyncSession

from app.core.config import Settings, get_settings
from app.core.db import get_session
from app.core.security import CurrentUserDep
from app.schemas.common import ErrorResponse
from app.schemas.feedback import ConsentOut, ConsentType, ConsentUpdate
from app.services import consents as svc

router = APIRouter(prefix="/candidates/me/consents", tags=["Candidats"])

SessionDep = Annotated[AsyncSession, Depends(get_session)]
SettingsDep = Annotated[Settings, Depends(get_settings)]

COMMON = {
    401: {"model": ErrorResponse, "description": "Codes : UNAUTHENTICATED"},
    403: {"model": ErrorResponse, "description": "Codes : FORBIDDEN (compte staff)"},
}


@router.get("", response_model=list[ConsentOut], summary="Mes consentements", responses=COMMON)
async def list_my_consents(user: CurrentUserDep, session: SessionDep) -> list[ConsentOut]:
    return await svc.list_mine(session, user)


@router.put(
    "/{consent_type}",
    response_model=ConsentOut,
    summary="Donner ou retirer un consentement",
    responses=COMMON,
)
async def set_my_consent(
    consent_type: ConsentType,
    data: ConsentUpdate,
    user: CurrentUserDep,
    session: SessionDep,
    settings: SettingsDep,
    _key: Annotated[str | None, Header(alias="Idempotency-Key")] = None,
) -> ConsentOut:
    return await svc.set_mine(session, settings, user, consent_type, data.granted)
