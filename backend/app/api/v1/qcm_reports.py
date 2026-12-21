"""Routes du rapport de test (SA-80 ; SA-5 « QCM »).

- `GET /qcm-results` : tests terminés et état de leur rapport (staff) ;
- `GET /qcms/{id}/result` : rapport complet (staff), 409 tant qu'il n'est pas prêt ;
- `POST /qcms/{id}/result/validate` : validation par le responsable académique, qui ouvre la
  réservation de l'entretien ;
- `POST /qcms/{id}/result/retry` : relancer une préparation en échec (staff) ;
- `GET /qcms/{id}/feedback` : retour au candidat, **sans note**, après la validation.
"""

from __future__ import annotations

import uuid
from typing import Annotated

from fastapi import APIRouter, Depends

from app.api.v1.qcm import COMMON, NOT_FOUND, SessionDep, _err
from app.core.config import Settings, get_settings
from app.core.pagination import Page, PageParamsDep
from app.core.security import CurrentUserDep
from app.schemas.qcm_reports import QcmFeedbackOut, QcmReportSummary, QcmResultOut
from app.services.qcm_reports import service as svc

router = APIRouter(tags=["Rapport du QCM"])
SettingsDep = Annotated[Settings, Depends(get_settings)]

NOT_READY = {**COMMON, **NOT_FOUND, 409: _err("QCM_NOT_AVAILABLE")}
TRANSITION = {**COMMON, **NOT_FOUND, 409: _err("INVALID_STATUS_TRANSITION")}


@router.get(
    "/qcm-results",
    response_model=Page[QcmReportSummary],
    summary="Tests terminés et état de leur rapport (staff)",
    responses=COMMON,
)
async def list_results(
    user: CurrentUserDep, session: SessionDep, settings: SettingsDep, params: PageParamsDep
) -> Page[QcmReportSummary]:
    return await svc.list_(session, user, settings, params)


@router.get(
    "/qcms/{qcm_id}/result",
    response_model=QcmResultOut,
    summary="Rapport du test (staff)",
    responses=NOT_READY,
)
async def get_result(
    qcm_id: uuid.UUID, user: CurrentUserDep, session: SessionDep, settings: SettingsDep
) -> QcmResultOut:
    return await svc.result(session, user, settings, qcm_id)


@router.post(
    "/qcms/{qcm_id}/result/validate",
    response_model=QcmResultOut,
    summary="Valider le rapport et ouvrir l'entretien (décision humaine)",
    responses=TRANSITION,
)
async def validate_result(
    qcm_id: uuid.UUID, user: CurrentUserDep, session: SessionDep, settings: SettingsDep
) -> QcmResultOut:
    return await svc.validate(session, user, settings, qcm_id)


@router.post(
    "/qcms/{qcm_id}/result/retry",
    response_model=QcmReportSummary,
    summary="Relancer la préparation du rapport",
    responses=TRANSITION,
)
async def retry_result(
    qcm_id: uuid.UUID, user: CurrentUserDep, session: SessionDep, settings: SettingsDep
) -> QcmReportSummary:
    return await svc.retry(session, user, settings, qcm_id)


@router.get(
    "/qcms/{qcm_id}/feedback",
    response_model=QcmFeedbackOut,
    summary="Mon retour qualitatif (sans note)",
    responses=NOT_READY,
)
async def get_feedback(
    qcm_id: uuid.UUID, user: CurrentUserDep, session: SessionDep
) -> QcmFeedbackOut:
    return await svc.feedback(session, user, qcm_id)
