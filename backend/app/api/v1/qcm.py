"""Routes de la banque de questions QCM et des critères d'évaluation (SA-78 ; SA-5 « QCM »).

Réservées au staff : les réponses contiennent le **corrigé**. Un candidat reçoit 403.

- `/qcm-questions` : lister, lire, créer (brouillon), corriger ou retirer, valider (humain) ;
- `/qcm-criteria/{programme_id}` : critères de notation d'une formation, total 100 %.

`Idempotency-Key` obligatoire sur les `POST`. La passation (`/qcms`) est dans
`qcm_attempts.py` (SA-79).
"""

from __future__ import annotations

import uuid
from typing import Annotated

from fastapi import APIRouter, Depends, Header, Query, status
from sqlalchemy.ext.asyncio import AsyncSession

from app.core.db import get_session
from app.core.pagination import Page, PageParamsDep
from app.core.security import CurrentUserDep
from app.schemas.common import ErrorResponse
from app.schemas.qcm import (
    CriteriaOut,
    CriteriaPut,
    QcmQuestionCreate,
    QcmQuestionOut,
    QcmQuestionPatch,
    QuestionStatus,
    QuestionType,
)
from app.services import qcm as svc

questions_router = APIRouter(prefix="/qcm-questions", tags=["Banque de questions QCM (staff)"])
criteria_router = APIRouter(prefix="/qcm-criteria", tags=["Banque de questions QCM (staff)"])

SessionDep = Annotated[AsyncSession, Depends(get_session)]
IdempotencyKey = Annotated[
    str | None,
    Header(
        alias="Idempotency-Key",
        description="UUID client (SA-5 §1.6) ; obligatoire sur les créations et actions.",
    ),
]


def _err(*codes: str) -> dict:
    return {"model": ErrorResponse, "description": "Codes : " + ", ".join(codes)}


COMMON = {401: _err("UNAUTHENTICATED"), 403: _err("FORBIDDEN")}
NOT_FOUND = {404: _err("NOT_FOUND")}


@questions_router.get(
    "",
    response_model=Page[QcmQuestionOut],
    summary="Banque de questions (avec corrigé)",
    responses=COMMON,
)
async def list_questions(
    user: CurrentUserDep,
    session: SessionDep,
    params: PageParamsDep,
    programme_id: Annotated[uuid.UUID | None, Query()] = None,
    speciality_id: Annotated[uuid.UUID | None, Query()] = None,
    common: Annotated[bool | None, Query(description="Questions communes seulement.")] = None,
    status_: Annotated[QuestionStatus | None, Query(alias="status")] = None,
    question_type: Annotated[QuestionType | None, Query()] = None,
    difficulty: Annotated[int | None, Query(ge=1, le=5)] = None,
    criterion_key: Annotated[str | None, Query(max_length=40)] = None,
    topic: Annotated[str | None, Query(max_length=100)] = None,
    q: Annotated[str | None, Query(max_length=200, description="Texte de l'énoncé.")] = None,
) -> Page[QcmQuestionOut]:
    return await svc.list_questions(
        session,
        user,
        params,
        programme_id=programme_id,
        speciality_id=speciality_id,
        common=common,
        status=status_,
        question_type=question_type,
        difficulty=difficulty,
        criterion_key=criterion_key,
        topic=topic,
        search=q,
    )


@questions_router.post(
    "",
    status_code=status.HTTP_201_CREATED,
    response_model=QcmQuestionOut,
    summary="Ajouter une question (brouillon)",
    responses={**COMMON, **NOT_FOUND, 409: _err("CONFLICT (question déjà présente)")},
)
async def create_question(
    data: QcmQuestionCreate,
    user: CurrentUserDep,
    session: SessionDep,
    _idem: IdempotencyKey = None,
) -> QcmQuestionOut:
    """Une question proposée par l'IA (`origin = ai_generated`) est aussi un brouillon : elle
    n'est jamais posée à un candidat avant la validation d'un humain."""
    return await svc.create_question(session, user, data)


@questions_router.get(
    "/{question_id}",
    response_model=QcmQuestionOut,
    summary="Lire une question (avec corrigé)",
    responses={**COMMON, **NOT_FOUND},
)
async def read_question(
    question_id: uuid.UUID, user: CurrentUserDep, session: SessionDep
) -> QcmQuestionOut:
    return await svc.get_question(session, user, question_id)


@questions_router.patch(
    "/{question_id}",
    response_model=QcmQuestionOut,
    summary="Corriger un brouillon ou retirer une question",
    responses={
        **COMMON,
        **NOT_FOUND,
        409: _err("INVALID_STATUS_TRANSITION", "CONFLICT (question déjà présente)"),
    },
)
async def update_question(
    question_id: uuid.UUID,
    data: QcmQuestionPatch,
    user: CurrentUserDep,
    session: SessionDep,
    _idem: IdempotencyKey = None,
) -> QcmQuestionOut:
    """Une question validée ne se corrige plus : la retirer (`{"status": "retired"}`) et en
    créer une nouvelle. Les tests déjà passés gardent leur copie."""
    return await svc.update_question(session, user, question_id, data)


@questions_router.post(
    "/{question_id}/validate",
    response_model=QcmQuestionOut,
    summary="Valider une question (décision humaine)",
    responses={
        **COMMON,
        **NOT_FOUND,
        409: _err("INVALID_STATUS_TRANSITION", "CONFLICT (critère non défini)"),
    },
)
async def validate_question(
    question_id: uuid.UUID,
    user: CurrentUserDep,
    session: SessionDep,
    _idem: IdempotencyKey = None,
) -> QcmQuestionOut:
    """Le critère de la question doit exister parmi ceux de sa formation."""
    return await svc.validate_question(session, user, question_id)


@criteria_router.get(
    "/{programme_id}",
    response_model=CriteriaOut,
    summary="Critères de notation d'une formation",
    responses={**COMMON, **NOT_FOUND},
)
async def read_criteria(
    programme_id: uuid.UUID, user: CurrentUserDep, session: SessionDep
) -> CriteriaOut:
    return await svc.get_criteria(session, user, programme_id)


@criteria_router.put(
    "/{programme_id}",
    response_model=CriteriaOut,
    summary="Définir les critères de notation (total des poids : 100 %)",
    responses={**COMMON, **NOT_FOUND, 409: _err("CONFLICT (critère encore utilisé)")},
)
async def replace_criteria(
    programme_id: uuid.UUID,
    data: CriteriaPut,
    user: CurrentUserDep,
    session: SessionDep,
    _idem: IdempotencyKey = None,
) -> CriteriaOut:
    return await svc.put_criteria(session, user, programme_id, data)
