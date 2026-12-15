"""Routes des pré-inscriptions (SA-74 ; contrat SA-5 §5.6, machine à états SA-3 P3).

Accès (SA-5 §4) : candidat sur **ses** dossiers (P) ; responsables IIT/ISB sur leur
institution (S, hors brouillons) ; responsable entretiens à partir de `interview_stage` (S) ;
direction : liste seulement (L). `Idempotency-Key` obligatoire sur la création et les
transitions (middleware commun).
"""

from __future__ import annotations

import uuid
from typing import Annotated

from fastapi import APIRouter, Depends, Header, Query, status
from sqlalchemy.ext.asyncio import AsyncSession

from app.core.config import Settings, get_settings
from app.core.db import get_session
from app.core.pagination import Page, PageParamsDep
from app.core.security import CurrentUserDep
from app.schemas.admission import EligibilityResult
from app.schemas.catalogue_common import AcademicYear
from app.schemas.common import ErrorResponse
from app.schemas.preregistrations import (
    PreregistrationCreate,
    PreregistrationOut,
    PreregistrationPatch,
    PreregistrationStatus,
    TransitionIn,
    TransitionOut,
)
from app.services import preregistrations as svc

router = APIRouter(prefix="/preregistrations", tags=["Pré-inscriptions"])

SessionDep = Annotated[AsyncSession, Depends(get_session)]
SettingsDep = Annotated[Settings, Depends(get_settings)]
IdempotencyKey = Annotated[
    str | None,
    Header(
        alias="Idempotency-Key",
        description="UUID client, obligatoire (SA-5 §1.6) ; géré par le middleware commun.",
    ),
]


def _err(*codes: str) -> dict:
    return {"model": ErrorResponse, "description": "Codes : " + ", ".join(codes)}


COMMON = {401: _err("UNAUTHENTICATED"), 403: _err("FORBIDDEN")}
NOT_FOUND = {404: _err("NOT_FOUND")}


@router.post(
    "",
    status_code=status.HTTP_201_CREATED,
    response_model=PreregistrationOut,
    summary="Créer une pré-inscription (brouillon)",
    responses={
        **COMMON,
        **NOT_FOUND,
        409: _err("CAMPAIGN_CLOSED", "DUPLICATE_PREREGISTRATION", "CONFLICT (profil manquant)"),
        422: _err("CONSENT_REQUIRED", "ACADEMIC_YEAR_REQUIRED", "VALIDATION_ERROR"),
    },
)
async def create_preregistration(
    data: PreregistrationCreate,
    user: CurrentUserDep,
    session: SessionDep,
    settings: SettingsDep,
    _idem: IdempotencyKey = None,
) -> PreregistrationOut:
    """Pré-remplie depuis le profil. L'éligibilité est calculée par le code et jointe au
    dossier ; elle ne bloque jamais la création (un refus est toujours humain)."""
    return await svc.create(session, settings, user, data)


@router.get(
    "",
    response_model=Page[PreregistrationOut],
    summary="Lister les pré-inscriptions",
    responses=COMMON,
)
async def list_preregistrations(
    user: CurrentUserDep,
    session: SessionDep,
    params: PageParamsDep,
    status_: Annotated[PreregistrationStatus | None, Query(alias="status")] = None,
    programme_id: Annotated[uuid.UUID | None, Query()] = None,
    academic_year: Annotated[AcademicYear | None, Query()] = None,
) -> Page[PreregistrationOut]:
    return await svc.list_(session, user, params, status_, programme_id, academic_year)


@router.get(
    "/{preregistration_id}",
    response_model=PreregistrationOut,
    summary="Lire une pré-inscription",
    responses={**COMMON, **NOT_FOUND},
)
async def read_preregistration(
    preregistration_id: uuid.UUID, user: CurrentUserDep, session: SessionDep
) -> PreregistrationOut:
    return await svc.get(session, user, preregistration_id)


@router.patch(
    "/{preregistration_id}",
    response_model=PreregistrationOut,
    summary="Modifier un brouillon ou compléter un dossier incomplet",
    responses={
        **COMMON,
        **NOT_FOUND,
        409: _err("INVALID_STATUS_TRANSITION", "CAMPAIGN_CLOSED", "DUPLICATE_PREREGISTRATION"),
    },
)
async def update_preregistration(
    preregistration_id: uuid.UUID,
    data: PreregistrationPatch,
    user: CurrentUserDep,
    session: SessionDep,
    settings: SettingsDep,
    _idem: IdempotencyKey = None,
) -> PreregistrationOut:
    return await svc.update_draft(session, settings, user, preregistration_id, data)


@router.post(
    "/{preregistration_id}/transitions",
    response_model=PreregistrationOut,
    summary="Changer le statut (soumettre, retirer, demander un complément, rejeter)",
    responses={
        **COMMON,
        **NOT_FOUND,
        409: _err("INVALID_STATUS_TRANSITION", "CAMPAIGN_CLOSED"),
        422: _err("VALIDATION_ERROR (motif obligatoire)"),
    },
)
async def transition_preregistration(
    preregistration_id: uuid.UUID,
    data: TransitionIn,
    user: CurrentUserDep,
    session: SessionDep,
    settings: SettingsDep,
    _idem: IdempotencyKey = None,
) -> PreregistrationOut:
    """`submitted` (candidat) lance aussitôt le contrôle de complétude : le dossier passe en
    `under_review` ou en `incomplete` avec la liste des manques (`last_transition.metadata`).
    `incomplete` et `rejected` (responsable IIT/ISB) exigent un motif ; `rejected` est une
    décision humaine tracée."""
    return await svc.transition(
        session, settings, user, preregistration_id, data.target_status, data.reason
    )


@router.get(
    "/{preregistration_id}/history",
    response_model=Page[TransitionOut],
    summary="Journal des transitions",
    responses={**COMMON, **NOT_FOUND},
)
async def preregistration_history(
    preregistration_id: uuid.UUID,
    user: CurrentUserDep,
    session: SessionDep,
    params: PageParamsDep,
) -> Page[TransitionOut]:
    return await svc.history(session, user, preregistration_id, params)


@router.get(
    "/{preregistration_id}/eligibility",
    response_model=EligibilityResult,
    summary="Éligibilité calculée (code, sources officielles)",
    responses={**COMMON, **NOT_FOUND},
)
async def preregistration_eligibility(
    preregistration_id: uuid.UUID, user: CurrentUserDep, session: SessionDep
) -> EligibilityResult:
    return await svc.eligibility(session, user, preregistration_id)
