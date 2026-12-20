"""Routes de la passation du test QCM (SA-79 ; SA-5 « QCM »).

- `POST /preregistrations/{id}/qcms` : ouvrir un test (le candidat, une seule fois ; le staff, avec
  un motif, pour en rouvrir un) ;
- `GET /qcms`, `GET /qcms/{id}` : état et progression, **sans corrigé ni score** ;
- `POST /qcms/{id}/start` (démarrer ou reprendre), `/answers`, `/submit` : candidat ;
- `POST /qcms/{id}/cancel` : staff, motif obligatoire.

`Idempotency-Key` obligatoire sur l'ouverture, les réponses et la remise. Écart avec SA-5 : une
réponse est `answer_key` (choix unique) ou `answer_text` (question ouverte, ajoutée par SA-78) au
lieu de `choice_ids`. La correction, le retour qualitatif et le rapport sont l'objet de SA-80.
"""

from __future__ import annotations

import uuid
from typing import Annotated

from fastapi import APIRouter, Query, status

from app.api.v1.qcm import COMMON, NOT_FOUND, IdempotencyKey, SessionDep, _err
from app.core.pagination import Page, PageParamsDep
from app.core.security import CurrentUserDep
from app.schemas.qcm_attempts import (
    QcmAnswerIn,
    QcmCancelIn,
    QcmCreateIn,
    QcmOut,
    QcmSessionOut,
)
from app.services import qcm_attempts as svc

router = APIRouter(tags=["Passation du QCM"])

PASSING = {
    **COMMON,
    **NOT_FOUND,
    409: _err("QCM_NOT_AVAILABLE"),
    410: _err("QCM_EXPIRED"),
}


@router.post(
    "/preregistrations/{preregistration_id}/qcms",
    status_code=status.HTTP_201_CREATED,
    response_model=QcmOut,
    summary="Ouvrir le test d'un dossier vérifié",
    responses={**COMMON, **NOT_FOUND, 409: _err("QCM_NOT_AVAILABLE", "CONFLICT")},
)
async def create_qcm(
    preregistration_id: uuid.UUID,
    data: QcmCreateIn,
    user: CurrentUserDep,
    session: SessionDep,
    _idem: IdempotencyKey = None,
) -> QcmOut:
    """Tire 12 questions validées. Un candidat dont le test est déjà ouvert reçoit ce test."""
    return await svc.create(session, user, preregistration_id, data.reason)


@router.get(
    "/qcms",
    response_model=Page[QcmOut],
    summary="Mes tests / ceux de mon périmètre",
    responses=COMMON,
)
async def list_qcms(
    user: CurrentUserDep,
    session: SessionDep,
    params: PageParamsDep,
    preregistration_id: Annotated[uuid.UUID | None, Query()] = None,
) -> Page[QcmOut]:
    return await svc.list_(session, user, params, preregistration_id=preregistration_id)


@router.get(
    "/qcms/{qcm_id}",
    response_model=QcmOut,
    summary="État d'un test",
    responses={**COMMON, **NOT_FOUND},
)
async def get_qcm(qcm_id: uuid.UUID, user: CurrentUserDep, session: SessionDep) -> QcmOut:
    return await svc.get(session, user, qcm_id)


@router.post(
    "/qcms/{qcm_id}/start",
    response_model=QcmSessionOut,
    summary="Démarrer ou reprendre le test",
    responses=PASSING,
)
async def start_qcm(
    qcm_id: uuid.UUID, user: CurrentUserDep, session: SessionDep, _idem: IdempotencyKey = None
) -> QcmSessionOut:
    """Renvoie la première question sans réponse."""
    return await svc.start(session, user, qcm_id)


@router.post(
    "/qcms/{qcm_id}/answers",
    response_model=QcmSessionOut,
    summary="Répondre à la question en cours (définitif)",
    responses=PASSING,
)
async def answer_qcm(
    qcm_id: uuid.UUID,
    data: QcmAnswerIn,
    user: CurrentUserDep,
    session: SessionDep,
    _idem: IdempotencyKey = None,
) -> QcmSessionOut:
    return await svc.answer(session, user, qcm_id, data)


@router.post(
    "/qcms/{qcm_id}/submit",
    response_model=QcmOut,
    summary="Remettre le test complet",
    responses=PASSING,
)
async def submit_qcm(
    qcm_id: uuid.UUID, user: CurrentUserDep, session: SessionDep, _idem: IdempotencyKey = None
) -> QcmOut:
    return await svc.submit(session, user, qcm_id)


@router.post(
    "/qcms/{qcm_id}/cancel",
    response_model=QcmOut,
    summary="Annuler un test ouvert (staff)",
    responses={**COMMON, **NOT_FOUND, 409: _err("INVALID_STATUS_TRANSITION")},
)
async def cancel_qcm(
    qcm_id: uuid.UUID,
    data: QcmCancelIn,
    user: CurrentUserDep,
    session: SessionDep,
    _idem: IdempotencyKey = None,
) -> QcmOut:
    return await svc.cancel(session, user, qcm_id, data.reason)
