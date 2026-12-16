"""Retours sur les réponses de l'agent (SA-5 ; ADR-07 §6 : collecte pour le RLHF).

- `POST /conversations/{cid}/messages/{mid}/feedback` : visiteur ou candidat sur **ses**
  conversations (même résolution de l'appelant que le chat) ; 201 au premier retour, 200 quand
  il remplace le précédent ; staff → 403 ; conversation d'un autre → 404.
- `GET /staff/feedback/summary` : lecture agrégée pour les responsables (taux 👍/👎 par jour et
  par raison), sans texte des conversations ni commentaires (D-F).
"""

from __future__ import annotations

import uuid
from datetime import date
from typing import Annotated

from fastapi import APIRouter, Depends, Header, Query, Response, status
from sqlalchemy.ext.asyncio import AsyncSession

from app.api.v1.conversations import get_chat_caller
from app.core.db import get_session
from app.core.security import CurrentUser, Role, require_roles
from app.schemas.common import ErrorResponse
from app.schemas.feedback import FeedbackIn, FeedbackOut, FeedbackSummary
from app.services import feedback as svc
from app.services.conversations import ChatCaller

router = APIRouter(tags=["Conversations et chat"])

SessionDep = Annotated[AsyncSession, Depends(get_session)]
CallerDep = Annotated[ChatCaller, Depends(get_chat_caller)]
StaffDep = Annotated[
    CurrentUser,
    Depends(
        require_roles(
            Role.IIT_ACADEMIC_LEAD,
            Role.ISB_ACADEMIC_LEAD,
            Role.INTERVIEW_LEAD,
            Role.DIRECTION,
            Role.PLATFORM_ADMIN,
        )
    ),
]


@router.post(
    "/conversations/{conversation_id}/messages/{message_id}/feedback",
    status_code=status.HTTP_201_CREATED,
    response_model=FeedbackOut,
    summary="Noter une réponse de l'agent (pouce haut/bas)",
    responses={
        200: {"model": FeedbackOut, "description": "Retour précédent remplacé."},
        401: {"model": ErrorResponse, "description": "Codes : UNAUTHENTICATED"},
        403: {"model": ErrorResponse, "description": "Codes : FORBIDDEN"},
        404: {"model": ErrorResponse, "description": "Codes : NOT_FOUND"},
        410: {"model": ErrorResponse, "description": "Codes : SESSION_EXPIRED"},
    },
)
async def post_feedback(
    conversation_id: uuid.UUID,
    message_id: uuid.UUID,
    data: FeedbackIn,
    caller: CallerDep,
    session: SessionDep,
    response: Response,
    _key: Annotated[str | None, Header(alias="Idempotency-Key")] = None,
) -> FeedbackOut:
    result = await svc.submit(session, caller, conversation_id, message_id, data)
    if not result.created:
        response.status_code = status.HTTP_200_OK
    return result.feedback


@router.get(
    "/staff/feedback/summary",
    response_model=FeedbackSummary,
    summary="Retours sur l'agent : taux par jour et par raison (staff, agrégé)",
    tags=["Pilotage"],
    responses={
        401: {"model": ErrorResponse, "description": "Codes : UNAUTHENTICATED"},
        403: {"model": ErrorResponse, "description": "Codes : FORBIDDEN"},
    },
)
async def feedback_summary(
    _user: StaffDep,
    session: SessionDep,
    date_from: Annotated[date | None, Query(alias="from")] = None,
    date_to: Annotated[date | None, Query(alias="to")] = None,
) -> FeedbackSummary:
    return await svc.summary(session, date_from, date_to)
