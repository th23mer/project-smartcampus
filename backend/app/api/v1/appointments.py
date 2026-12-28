"""Routes des créneaux, des rendez-vous et des notifications (SA-75 ; SA-5 §5.8, §5.15).

Accès (SA-5 §4) :
- créneaux : le candidat lit les créneaux libres à venir ; les responsables IIT/ISB (leur
  établissement) et le responsable entretiens les créent, les lisent et les modifient ;
- rendez-vous : candidat sur **les siens** (P) ; responsables sur leur établissement (S) ;
  responsable entretiens sur les entretiens ;
- notifications : chacun les siennes.

`Idempotency-Key` obligatoire sur `POST /appointments`, `/book` et `/transitions`.
"""

from __future__ import annotations

import uuid
from typing import Annotated

from fastapi import APIRouter, Depends, Header, Query, Response, status
from pydantic import AwareDatetime
from sqlalchemy.ext.asyncio import AsyncSession

from app.core.db import get_session
from app.core.pagination import Page, PageParamsDep
from app.core.security import CurrentUserDep
from app.schemas.appointments import (
    AppointmentCreate,
    AppointmentOption,
    AppointmentOut,
    AppointmentStatus,
    AppointmentTransitionIn,
    AppointmentType,
    BookIn,
    NotificationOut,
    SlotCreate,
    SlotOut,
    SlotPatch,
    SlotStatus,
)
from app.schemas.common import ErrorResponse
from app.services import appointments as svc

slots_router = APIRouter(prefix="/appointment-slots", tags=["Rendez-vous"])
router = APIRouter(prefix="/appointments", tags=["Rendez-vous"])
notifications_router = APIRouter(prefix="/notifications", tags=["Notifications"])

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


# --- Créneaux -------------------------------------------------------------------------------------


@slots_router.get(
    "",
    response_model=Page[SlotOut],
    summary="Créneaux disponibles (candidat : libres et à venir)",
    responses=COMMON,
)
async def list_slots(
    user: CurrentUserDep,
    session: SessionDep,
    params: PageParamsDep,
    type_: Annotated[AppointmentType | None, Query(alias="type")] = None,
    institution_id: Annotated[uuid.UUID | None, Query()] = None,
    status_: Annotated[SlotStatus | None, Query(alias="status", description="Staff.")] = None,
    date_from: Annotated[AwareDatetime | None, Query(alias="from")] = None,
    date_to: Annotated[AwareDatetime | None, Query(alias="to")] = None,
) -> Page[SlotOut]:
    return await svc.list_slots(
        session,
        user,
        params,
        type_=type_,
        institution_id=institution_id,
        status=status_,
        date_from=date_from,
        date_to=date_to,
    )


@slots_router.post(
    "",
    status_code=status.HTTP_201_CREATED,
    response_model=SlotOut,
    summary="Publier un créneau (staff)",
    responses={**COMMON, **NOT_FOUND, 409: _err("CONFLICT (chevauchement)")},
)
async def create_slot(
    data: SlotCreate, user: CurrentUserDep, session: SessionDep, _idem: IdempotencyKey = None
) -> SlotOut:
    return await svc.create_slot(session, user, data)


@slots_router.patch(
    "/{slot_id}",
    response_model=SlotOut,
    summary="Fermer, rouvrir, annuler ou déplacer un créneau (staff)",
    responses={
        **COMMON,
        **NOT_FOUND,
        409: _err("CONFLICT", "INVALID_STATUS_TRANSITION"),
    },
)
async def update_slot(
    slot_id: uuid.UUID,
    data: SlotPatch,
    user: CurrentUserDep,
    session: SessionDep,
    _idem: IdempotencyKey = None,
) -> SlotOut:
    """Annuler (`status = cancelled`, motif obligatoire) annule aussi le rendez-vous réservé
    sur ce créneau. Un créneau réservé ne se déplace pas : on l'annule."""
    return await svc.update_slot(session, user, slot_id, data)


# --- Rendez-vous ----------------------------------------------------------------------------------


@router.post(
    "",
    status_code=status.HTTP_201_CREATED,
    response_model=AppointmentOut,
    summary="Réserver un créneau (candidat) ou proposer des créneaux (staff)",
    responses={
        **COMMON,
        **NOT_FOUND,
        409: _err("SLOT_UNAVAILABLE", "INVALID_STATUS_TRANSITION", "CONFLICT"),
    },
)
async def create_appointment(
    data: AppointmentCreate,
    user: CurrentUserDep,
    session: SessionDep,
    _idem: IdempotencyKey = None,
) -> AppointmentOut:
    """**Candidat** : `{"preregistration_id", "slot_id"}` réserve directement un créneau libre
    (statut `scheduled`, créneau bloqué). **Staff** : `{"preregistration_id", "type",
    "proposed_slot_ids"}` propose 1 à 5 créneaux (statut `proposed`)."""
    return await svc.create(session, user, data)


@router.get(
    "",
    response_model=Page[AppointmentOut],
    summary="Lister les rendez-vous",
    responses=COMMON,
)
async def list_appointments(
    user: CurrentUserDep,
    session: SessionDep,
    params: PageParamsDep,
    status_: Annotated[AppointmentStatus | None, Query(alias="status")] = None,
    type_: Annotated[AppointmentType | None, Query(alias="type")] = None,
    preregistration_id: Annotated[uuid.UUID | None, Query()] = None,
) -> Page[AppointmentOut]:
    return await svc.list_(
        session, user, params, status=status_, type_=type_, preregistration_id=preregistration_id
    )


@router.get(
    "/options",
    response_model=list[AppointmentOption],
    summary="Types de rendez-vous réservables pour un dossier",
    responses={**COMMON, **NOT_FOUND},
)
async def list_appointment_options(
    user: CurrentUserDep, session: SessionDep, preregistration_id: Annotated[uuid.UUID, Query()]
) -> list[AppointmentOption]:
    """Même règle que l'agent (`bookable_types`) ; la réservation refait tous les contrôles."""
    found = await svc.bookable_types(session, user, preregistration_id)
    return [AppointmentOption(type=t, blocked_reason=r) for t, r in found.items()]  # type: ignore[arg-type]


@router.get(
    "/{appointment_id}",
    response_model=AppointmentOut,
    summary="Lire un rendez-vous",
    responses={**COMMON, **NOT_FOUND},
)
async def read_appointment(
    appointment_id: uuid.UUID, user: CurrentUserDep, session: SessionDep
) -> AppointmentOut:
    return await svc.get(session, user, appointment_id)


@router.post(
    "/{appointment_id}/book",
    response_model=AppointmentOut,
    summary="Choisir un des créneaux proposés (réservation avec verrou)",
    responses={**COMMON, **NOT_FOUND, 409: _err("SLOT_UNAVAILABLE", "INVALID_STATUS_TRANSITION")},
)
async def book_appointment(
    appointment_id: uuid.UUID,
    data: BookIn,
    user: CurrentUserDep,
    session: SessionDep,
    _idem: IdempotencyKey = None,
) -> AppointmentOut:
    return await svc.book(session, user, appointment_id, data.slot_id)


@router.post(
    "/{appointment_id}/transitions",
    response_model=AppointmentOut,
    summary="Confirmer, annuler, marquer effectué ou absent",
    responses={
        **COMMON,
        **NOT_FOUND,
        409: _err("INVALID_STATUS_TRANSITION"),
        422: _err("VALIDATION_ERROR (motif obligatoire pour le staff)"),
    },
)
async def transition_appointment(
    appointment_id: uuid.UUID,
    data: AppointmentTransitionIn,
    user: CurrentUserDep,
    session: SessionDep,
    _idem: IdempotencyKey = None,
) -> AppointmentOut:
    """`confirmed` : candidat. `cancelled` : candidat, ou staff avec motif (le créneau est
    libéré s'il est à venir). `completed` / `no_show` : staff, après l'heure prévue."""
    return await svc.transition(session, user, appointment_id, data.target_status, data.reason)


@router.get(
    "/{appointment_id}/calendar.ics",
    summary="Export calendrier (iCalendar)",
    response_class=Response,
    responses={
        **COMMON,
        **NOT_FOUND,
        200: {"content": {"text/calendar": {}}, "description": "Fichier .ics"},
        409: _err("CONFLICT (pas de créneau réservé)"),
    },
)
async def appointment_calendar(
    appointment_id: uuid.UUID, user: CurrentUserDep, session: SessionDep
) -> Response:
    body = await svc.calendar(session, user, appointment_id)
    return Response(
        content=body,
        media_type="text/calendar; charset=utf-8",
        headers={"Content-Disposition": f'attachment; filename="rendez-vous-{appointment_id}.ics"'},
    )


# --- Notifications --------------------------------------------------------------------------------


@notifications_router.get(
    "", response_model=Page[NotificationOut], summary="Mes notifications", responses=COMMON
)
async def list_notifications(
    user: CurrentUserDep,
    session: SessionDep,
    params: PageParamsDep,
    unread: Annotated[bool, Query(description="Non lues seulement.")] = False,
) -> Page[NotificationOut]:
    return await svc.list_notifications(session, user, params, unread)


@notifications_router.post(
    "/{notification_id}/read",
    status_code=status.HTTP_204_NO_CONTENT,
    summary="Marquer une notification comme lue",
    responses={**COMMON, **NOT_FOUND},
)
async def read_notification(
    notification_id: uuid.UUID, user: CurrentUserDep, session: SessionDep
) -> Response:
    await svc.mark_read(session, user, notification_id)
    return Response(status_code=status.HTTP_204_NO_CONTENT)
