"""Créneaux et rendez-vous (SA-75 ; SA-3 P5, contrat SA-5 §5.8).

Tout est **déterministe** : créneaux libres, verrou de réservation, statuts et droits sont du
code. L'agent (SA-76) passe par `bookable_types`, `slot_offer`, `create` et `book` ; il ne fait que
comprendre le choix du candidat (« jeudi matin »).

Règles principales (décisions du 15/12/2026) :

- un créneau = **un** candidat ; il passe `open → closed` dès qu'il est réservé, et revient à
  `open` si le **candidat** annule et que le créneau est encore à venir (« blocage
  automatique ») ; si l'établissement annule, le créneau reste fermé ;
  la base empêche aussi la double réservation (index unique `uq_appointment_active_slot`) ;
- deux façons d'obtenir un rendez-vous : le staff **propose** 1 à 5 créneaux (`proposed`)
  et le candidat en choisit un (`book`), ou le candidat **réserve directement** un créneau
  libre (`scheduled`) ;
- moment autorisé selon le type : entretien si le dossier est `under_review` ou
  `interview_stage` **et que le QCM est terminé**, quel que soit le score (20/12/2026, à
  confirmer par Thamer) ; inscription s'il est `admitted` ; conseiller pour tout dossier non
  final ;
- à la réservation et à l'annulation, une **notification** est enregistrée pour le candidat et
  pour le responsable du créneau (sauf s'il est l'auteur de l'annulation) ;
  l'e-mail viendra quand le worker traitera les jobs `email`.

Machine à états du rendez-vous (SA-3 P5) :

| De                    | Vers       | Qui                                         |
|-----------------------|------------|---------------------------------------------|
| (création)            | proposed   | staff (propose des créneaux)                |
| (création), proposed  | scheduled  | candidat (réservation, verrou)              |
| scheduled             | confirmed  | candidat                                    |
| proposed, scheduled,  | cancelled  | candidat, ou staff avec motif               |
| confirmed             |            |                                             |
| confirmed             | completed  | staff, après l'heure de début               |
| scheduled, confirmed  | no_show    | staff, après l'heure de début               |
"""

from __future__ import annotations

import uuid
from dataclasses import dataclass
from datetime import UTC, datetime
from typing import Any

from sqlalchemy import any_, func, or_, select
from sqlalchemy.exc import IntegrityError
from sqlalchemy.ext.asyncio import AsyncSession

from app.core.errors import AppError, ErrorCode
from app.core.pagination import Page, PageParams
from app.core.security import CurrentUser, Role
from app.models import (
    Appointment,
    AppointmentSlot,
    CandidateProfile,
    Institution,
    McqAttempt,
    Notification,
    Preregistration,
    Programme,
    StatusHistory,
)
from app.schemas.appointments import (
    AppointmentCreate,
    AppointmentOut,
    NotificationOut,
    SlotCreate,
    SlotOut,
    SlotPatch,
)
from app.services import preregistrations as preregs
from app.services.catalogue.publication import LEAD_ROLES, TUNIS, lead_institution_ids

#: Statuts du dossier qui autorisent chaque type de rendez-vous (décision du 15/12/2026).
ALLOWED_PREREG_STATUSES: dict[str, frozenset[str]] = {
    "interview": frozenset({"under_review", "interview_stage"}),
    "enrolment": frozenset({"admitted"}),
    "advisory": frozenset(
        {
            "draft",
            "submitted",
            "incomplete",
            "under_review",
            "interview_stage",
            "decision_pending",
            "waitlisted",
            "admitted",
        }
    ),
}
#: QCM terminé par le candidat ; l'entretien attend ensuite la validation du rapport (SA-80),
#: sans seuil de score (D9).
MCQ_DONE = ("submitted", "graded")
INTERVIEW_BLOCKED = {
    "mcq_required": "Le test (QCM) doit être terminé avant de réserver l'entretien.",
    "mcq_report_pending": "Un responsable doit valider le rapport du test avant l'entretien.",
}
ACTIVE = ("scheduled", "confirmed")
OPEN_APPOINTMENT = ("proposed", "scheduled", "confirmed")
SLOT_MANAGER_ROLES = LEAD_ROLES | {Role.INTERVIEW_LEAD}
CANDIDATE_TRANSITIONS: dict[str, frozenset[str]] = {
    "confirmed": frozenset({"scheduled"}),
    "cancelled": frozenset({"proposed", "scheduled", "confirmed"}),
}
STAFF_TRANSITIONS: dict[str, frozenset[str]] = {
    "cancelled": frozenset({"proposed", "scheduled", "confirmed"}),
    "completed": frozenset({"confirmed"}),
    "no_show": frozenset({"scheduled", "confirmed"}),
}
TYPE_LABEL = {"interview": "entretien", "enrolment": "inscription", "advisory": "conseiller"}


def now_utc() -> datetime:
    return datetime.now(UTC)


@dataclass(frozen=True)
class Channel:
    """Canal de réservation inscrit dans `appointment.booked_via` (agent : `agent_tool`)."""

    booked_via: str = "candidate_ui"


UI = Channel()


def _is_candidate(user: CurrentUser) -> bool:
    return Role.CANDIDATE in user.roles and not user.is_staff


def _require_slot_manager(user: CurrentUser) -> None:
    if not user.roles & SLOT_MANAGER_ROLES:
        raise AppError(ErrorCode.FORBIDDEN)


async def _manager_scope(session: AsyncSession, user: CurrentUser) -> set[uuid.UUID] | None:
    """Établissements gérés : None = tous (responsable entretiens), sinon ceux du responsable."""
    if user.has_any_role(Role.INTERVIEW_LEAD):
        return None
    return await lead_institution_ids(session, user)


def _history(
    session: AsyncSession,
    entity: str,
    entity_id: uuid.UUID,
    from_status: str | None,
    to_status: str,
    actor_type: str,
    actor_user_id: uuid.UUID | None,
    *,
    reason: str | None = None,
    metadata: dict[str, Any] | None = None,
) -> None:
    session.add(
        StatusHistory(
            entity_type=entity,
            entity_id=entity_id,
            from_status=from_status,
            to_status=to_status,
            actor_type=actor_type,
            actor_user_id=actor_user_id,
            reason=reason,
            metadata_=metadata or {},
            changed_at=now_utc(),
        )
    )


# --- Sorties ------------------------------------------------------------------------------------


async def _slot_out(session: AsyncSession, slot: AppointmentSlot) -> SlotOut:
    code = await session.scalar(
        select(Institution.code).where(Institution.id == slot.institution_id)
    )
    booked = await session.scalar(
        select(func.count(Appointment.id)).where(
            Appointment.slot_id == slot.id, Appointment.status.in_(ACTIVE)
        )
    )
    return SlotOut(
        id=slot.id,
        type=slot.appointment_type,  # type: ignore[arg-type]
        institution_id=slot.institution_id,
        institution=code or "",
        staff_user_id=slot.staff_user_id,
        starts_at=slot.starts_at,
        ends_at=slot.ends_at,
        mode=slot.mode,  # type: ignore[arg-type]
        location=slot.location,
        booked=int(booked or 0),
        status=slot.status,  # type: ignore[arg-type]
    )


async def appointment_out(session: AsyncSession, appt: Appointment) -> AppointmentOut:
    slot = await session.get(AppointmentSlot, appt.slot_id) if appt.slot_id else None
    return AppointmentOut(
        id=appt.id,
        preregistration_id=appt.preregistration_id,
        candidate_id=appt.candidate_profile_id,
        type=appt.appointment_type,  # type: ignore[arg-type]
        status=appt.status,  # type: ignore[arg-type]
        slot=await _slot_out(session, slot) if slot else None,
        proposed_slot_ids=list(appt.offered_slot_ids or []),
        booked_via=appt.booked_via,  # type: ignore[arg-type]
        confirmed_at=appt.confirmed_at,
        cancelled_at=appt.cancelled_at,
        cancel_reason=appt.cancel_reason,
        created_at=appt.created_at,
        updated_at=appt.updated_at,
    )


# --- Créneaux -------------------------------------------------------------------------------------


async def create_slot(session: AsyncSession, user: CurrentUser, data: SlotCreate) -> SlotOut:
    """Publie une disponibilité (SA-3 P5, étape 1). Pas de chevauchement pour un même
    responsable (contrainte d'exclusion en base) → 409 CONFLICT."""
    _require_slot_manager(user)
    scope = await _manager_scope(session, user)
    institution_id = data.institution_id
    if institution_id is None:
        if scope is None or len(scope) != 1:
            raise AppError(
                ErrorCode.VALIDATION_ERROR,
                details=[{"field": "institution_id", "issue": "required", "location": "body"}],
            )
        institution_id = next(iter(scope))
    if scope is not None and institution_id not in scope:
        raise AppError(ErrorCode.FORBIDDEN, details={"reason": "out_of_scope"})
    if await session.get(Institution, institution_id) is None:
        raise AppError(ErrorCode.NOT_FOUND, details={"institution_id": str(institution_id)})
    if data.starts_at <= now_utc():
        raise AppError(
            ErrorCode.VALIDATION_ERROR,
            details=[{"field": "starts_at", "issue": "must_be_future", "location": "body"}],
        )
    slot = AppointmentSlot(
        institution_id=institution_id,
        appointment_type=data.type,
        staff_user_id=user.id,
        starts_at=data.starts_at,
        ends_at=data.ends_at,
        mode=data.mode,
        location=data.location,
        status="open",
        created_by=user.id,
    )
    session.add(slot)
    try:
        await session.flush()
    except IntegrityError as exc:
        await session.rollback()
        raise _overlap() from exc
    _history(session, "appointment_slot", slot.id, None, "open", "staff", user.id)
    await session.commit()
    await session.refresh(slot)
    return await _slot_out(session, slot)


def _overlap() -> AppError:
    return AppError(
        ErrorCode.CONFLICT,
        message="Ce créneau chevauche un autre de vos créneaux.",
        details={"reason": "staff_overlap"},
    )


async def list_slots(
    session: AsyncSession,
    user: CurrentUser,
    params: PageParams,
    *,
    type_: str | None = None,
    institution_id: uuid.UUID | None = None,
    status: str | None = None,
    date_from: datetime | None = None,
    date_to: datetime | None = None,
) -> Page[SlotOut]:
    """Candidat : créneaux `open` à venir seulement. Staff : son périmètre, tous statuts."""
    where: list[Any] = []
    if _is_candidate(user):
        where += [AppointmentSlot.status == "open", AppointmentSlot.starts_at > now_utc()]
    else:
        _require_slot_manager(user)
        scope = await _manager_scope(session, user)
        if scope is not None:
            where.append(AppointmentSlot.institution_id.in_(scope))
        if status:
            where.append(AppointmentSlot.status == status)
    if type_:
        where.append(AppointmentSlot.appointment_type == type_)
    if institution_id:
        where.append(AppointmentSlot.institution_id == institution_id)
    if date_from:
        where.append(AppointmentSlot.starts_at >= date_from)
    if date_to:
        where.append(AppointmentSlot.starts_at < date_to)
    total = await session.scalar(select(func.count(AppointmentSlot.id)).where(*where))
    rows = await session.scalars(
        select(AppointmentSlot)
        .where(*where)
        .order_by(AppointmentSlot.starts_at, AppointmentSlot.id)
        .offset(params.offset)
        .limit(params.limit)
    )
    return Page[SlotOut].build([await _slot_out(session, s) for s in rows], total or 0, params)


async def _managed_slot(
    session: AsyncSession, user: CurrentUser, slot_id: uuid.UUID, *, lock: bool = False
) -> AppointmentSlot:
    _require_slot_manager(user)
    stmt = select(AppointmentSlot).where(AppointmentSlot.id == slot_id)
    if lock:
        stmt = stmt.with_for_update()
    slot = await session.scalar(stmt.execution_options(populate_existing=True))
    scope = await _manager_scope(session, user)
    if slot is None or (scope is not None and slot.institution_id not in scope):
        raise AppError(ErrorCode.NOT_FOUND)
    return slot


async def update_slot(
    session: AsyncSession, user: CurrentUser, slot_id: uuid.UUID, data: SlotPatch
) -> SlotOut:
    """Fermer, rouvrir, annuler (rendez-vous liés annulés) ou déplacer un créneau libre."""
    slot = await _managed_slot(session, user, slot_id, lock=True)
    if slot.status == "cancelled":
        raise AppError(
            ErrorCode.INVALID_STATUS_TRANSITION,
            details={"current_status": "cancelled", "allowed": []},
        )
    active = await session.scalar(
        select(Appointment)
        .where(Appointment.slot_id == slot.id, Appointment.status.in_(ACTIVE))
        .with_for_update()
    )
    fields = data.model_fields_set
    moves = {"starts_at", "ends_at", "mode", "location"} & fields
    if moves and active is not None:
        raise AppError(
            ErrorCode.CONFLICT,
            message="Ce créneau est réservé : annulez-le plutôt que de le modifier.",
            details={"reason": "slot_booked", "appointment_id": str(active.id)},
        )
    if data.starts_at is not None:
        slot.starts_at = data.starts_at
    if data.ends_at is not None:
        slot.ends_at = data.ends_at
    if slot.ends_at <= slot.starts_at:
        raise AppError(
            ErrorCode.VALIDATION_ERROR,
            details=[{"field": "ends_at", "issue": "before_starts_at", "location": "body"}],
        )
    if data.mode is not None:
        slot.mode = data.mode
    if "location" in fields:
        slot.location = data.location

    target = data.status
    if target and target != slot.status:
        previous = slot.status
        if target == "open" and (active is not None or slot.starts_at <= now_utc()):
            raise AppError(
                ErrorCode.INVALID_STATUS_TRANSITION,
                message="Seul un créneau libre et à venir peut être rouvert.",
                details={"current_status": previous, "target_status": "open"},
            )
        if target == "cancelled":
            if not data.reason or not data.reason.strip():
                raise AppError(
                    ErrorCode.VALIDATION_ERROR,
                    details=[{"field": "reason", "issue": "required", "location": "body"}],
                )
            # Rendez-vous liés (réservés ou proposés sur ce seul créneau) annulés par le code.
            linked = await session.scalars(
                select(Appointment)
                .where(
                    Appointment.status.in_(OPEN_APPOINTMENT),
                    or_(
                        Appointment.slot_id == slot.id,
                        slot.id == any_(Appointment.offered_slot_ids),
                    ),
                )
                .with_for_update()
            )
            for appt in linked:
                remaining = [s for s in (appt.offered_slot_ids or []) if s != slot.id]
                if appt.status == "proposed" and remaining:
                    appt.offered_slot_ids = remaining  # il reste d'autres créneaux au choix
                else:
                    await _cancel(
                        session,
                        appt,
                        "system",
                        None,
                        f"Créneau annulé par l'établissement : {data.reason.strip()}",
                        reopen_slot=False,
                        triggered_by=user.id,
                    )
        slot.status = target
        _history(
            session,
            "appointment_slot",
            slot.id,
            previous,
            target,
            "staff",
            user.id,
            reason=data.reason.strip() if data.reason else None,
        )
    slot.updated_at = now_utc()
    try:
        await session.commit()
    except IntegrityError as exc:
        await session.rollback()
        raise _overlap() from exc
    await session.refresh(slot)
    return await _slot_out(session, slot)


# --- Rendez-vous : accès --------------------------------------------------------------------------


async def _staff_appointment_filter(session: AsyncSession, user: CurrentUser) -> Any:
    parts = []
    if user.roles & LEAD_ROLES:
        scope = await lead_institution_ids(session, user)
        parts.append(
            Appointment.preregistration_id.in_(
                select(Preregistration.id)
                .join(Programme, Programme.id == Preregistration.programme_id)
                .where(Programme.institution_id.in_(scope))
            )
        )
    if user.has_any_role(Role.INTERVIEW_LEAD):
        parts.append(Appointment.appointment_type == "interview")
    if not parts:
        raise AppError(ErrorCode.FORBIDDEN)
    return or_(*parts)


async def _get_appointment(
    session: AsyncSession, user: CurrentUser, appointment_id: uuid.UUID, *, lock: bool = False
) -> Appointment:
    stmt = select(Appointment).where(Appointment.id == appointment_id)
    if _is_candidate(user):
        stmt = stmt.join(
            CandidateProfile, CandidateProfile.id == Appointment.candidate_profile_id
        ).where(CandidateProfile.user_id == user.id)
    else:
        stmt = stmt.where(await _staff_appointment_filter(session, user))
    if lock:
        stmt = stmt.with_for_update(of=Appointment)
    appt = await session.scalar(stmt.execution_options(populate_existing=True))
    if appt is None:
        raise AppError(ErrorCode.NOT_FOUND)
    return appt


# --- Rendez-vous : règles -------------------------------------------------------------------------


async def _interview_blocker(session: AsyncSession, prereg_id: uuid.UUID) -> str | None:
    """`mcq_required` (test à passer), `mcq_report_pending` (rapport à valider) ou `None`."""
    reviews = list(
        await session.scalars(
            select(McqAttempt.reviewed_at).where(
                McqAttempt.preregistration_id == prereg_id, McqAttempt.status.in_(MCQ_DONE)
            )
        )
    )
    if not reviews:
        return "mcq_required"
    return None if any(reviews) else "mcq_report_pending"


async def _check_prereg_allows(session: AsyncSession, prereg: Preregistration, type_: str) -> None:
    allowed = ALLOWED_PREREG_STATUSES[type_]
    if prereg.status not in allowed:
        raise AppError(
            ErrorCode.INVALID_STATUS_TRANSITION,
            message=f"Le dossier ne permet pas encore un rendez-vous « {TYPE_LABEL[type_]} ».",
            details={
                "preregistration_status": prereg.status,
                "appointment_type": type_,
                "allowed_preregistration_statuses": sorted(allowed),
            },
        )
    if type_ == "interview" and (reason := await _interview_blocker(session, prereg.id)):
        raise AppError(
            ErrorCode.CONFLICT,
            message=INTERVIEW_BLOCKED[reason],
            details={"reason": reason, "appointment_type": type_},
        )


async def _programme_institution(session: AsyncSession, prereg: Preregistration) -> uuid.UUID:
    return await session.scalar(  # type: ignore[return-value]
        select(Programme.institution_id).where(Programme.id == prereg.programme_id)
    )


async def _ensure_no_open_of_type(
    session: AsyncSession, prereg: Preregistration, type_: str
) -> None:
    existing = await session.scalar(
        select(Appointment.id).where(
            Appointment.preregistration_id == prereg.id,
            Appointment.appointment_type == type_,
            Appointment.status.in_(OPEN_APPOINTMENT),
        )
    )
    if existing is not None:
        raise AppError(
            ErrorCode.CONFLICT,
            message="Un rendez-vous de ce type est déjà en cours pour ce dossier.",
            details={"reason": "appointment_exists", "appointment_id": str(existing)},
        )


def _slot_unavailable(slot_id: uuid.UUID, reason: str) -> AppError:
    return AppError(ErrorCode.SLOT_UNAVAILABLE, details={"slot_id": str(slot_id), "reason": reason})


async def _lock_bookable_slot(
    session: AsyncSession,
    slot_id: uuid.UUID,
    type_: str | None,
    institution_id: uuid.UUID,
) -> AppointmentSlot:
    """Verrouille le créneau (`FOR UPDATE`) et vérifie qu'il est libre, à venir et adapté."""
    slot = await session.scalar(
        select(AppointmentSlot)
        .where(AppointmentSlot.id == slot_id)
        .with_for_update()
        .execution_options(populate_existing=True)
    )
    if slot is None:
        raise _slot_unavailable(slot_id, "not_found")
    if slot.status != "open":
        raise _slot_unavailable(
            slot_id, "already_booked" if slot.status == "closed" else "cancelled"
        )
    if slot.starts_at <= now_utc():
        raise _slot_unavailable(slot_id, "past")
    if type_ is not None and slot.appointment_type != type_:
        raise _slot_unavailable(slot_id, "type_mismatch")
    if slot.institution_id != institution_id:
        raise _slot_unavailable(slot_id, "other_institution")
    return slot


def _notify(
    session: AsyncSession, user_id: uuid.UUID, appt: Appointment, type_: str, title: str, body: str
) -> None:
    session.add(
        Notification(
            user_id=user_id,
            type=type_,
            title=title,
            body=body,
            link=f"/candidat/rendez-vous/{appt.id}",
            entity_type="appointment",
            entity_id=appt.id,
        )
    )


def _notify_slot_owner(
    session: AsyncSession, slot: AppointmentSlot, appt: Appointment, type_: str, title: str
) -> None:
    """Prévient le responsable du créneau. Ni nom ni lien : le détail se lit par `entity_id`, avec
    les droits du responsable (la page staff des rendez-vous n'existe pas encore)."""
    if slot.staff_user_id is None:
        return
    session.add(
        Notification(
            user_id=slot.staff_user_id,
            type=type_,
            title=title,
            body=f"Créneau concerné : {_when(slot)}.",
            entity_type="appointment",
            entity_id=appt.id,
        )
    )


def _when(slot: AppointmentSlot) -> str:
    local = slot.starts_at.astimezone(TUNIS)
    where = f", {slot.location}" if slot.location else ""
    mode = "en ligne" if slot.mode == "online" else "sur place"
    return f"le {local:%d/%m/%Y à %H:%M} (heure de Tunis), {mode}{where}"


async def _owner_user(session: AsyncSession, appt: Appointment) -> uuid.UUID:
    return await session.scalar(  # type: ignore[return-value]
        select(CandidateProfile.user_id).where(CandidateProfile.id == appt.candidate_profile_id)
    )


async def _take_slot(
    session: AsyncSession,
    appt: Appointment,
    slot: AppointmentSlot,
    actor_type: str,
    actor_id: uuid.UUID | None,
    from_status: str | None,
) -> None:
    """Réserve : rendez-vous `scheduled`, créneau `closed` (bloqué), historique, notification."""
    appt.slot_id = slot.id
    appt.status = "scheduled"
    slot.status = "closed"
    try:
        await session.flush()
    except IntegrityError as exc:  # course : un autre candidat a pris le créneau
        await session.rollback()
        raise _slot_unavailable(slot.id, "already_booked") from exc
    _history(session, "appointment", appt.id, from_status, "scheduled", actor_type, actor_id)
    _history(
        session,
        "appointment_slot",
        slot.id,
        "open",
        "closed",
        "system",
        None,
        metadata={"rule": "book_appointment", "appointment_id": str(appt.id)},
    )
    _notify(
        session,
        await _owner_user(session, appt),
        appt,
        "appointment_confirmed",
        f"Rendez-vous {TYPE_LABEL[appt.appointment_type]} réservé",
        f"Votre rendez-vous est réservé {_when(slot)}. Pensez à le confirmer.",
    )
    _notify_slot_owner(
        session,
        slot,
        appt,
        "appointment_confirmed",
        f"Un candidat a réservé un rendez-vous {TYPE_LABEL[appt.appointment_type]}",
    )


async def _cancel(
    session: AsyncSession,
    appt: Appointment,
    actor_type: str,
    actor_id: uuid.UUID | None,
    reason: str | None,
    *,
    reopen_slot: bool = True,
    triggered_by: uuid.UUID | None = None,
) -> None:
    """Annule le rendez-vous et prévient le candidat et le responsable du créneau.

    `reopen_slot` : libère le créneau encore à venir (SA-3 P5, `closed → open`). Faux quand c'est
    l'établissement qui annule : le responsable n'est sans doute pas disponible, il rouvre
    lui-même son créneau si besoin. `triggered_by` : auteur réel d'une annulation en cascade.
    """
    previous = appt.status
    appt.status = "cancelled"
    appt.cancelled_at = now_utc()
    appt.cancel_reason = reason
    _history(
        session, "appointment", appt.id, previous, "cancelled", actor_type, actor_id, reason=reason
    )
    if appt.slot_id:
        slot = await session.scalar(
            select(AppointmentSlot).where(AppointmentSlot.id == appt.slot_id).with_for_update()
        )
        if (
            reopen_slot
            and slot is not None
            and slot.status == "closed"
            and slot.starts_at > now_utc()
        ):
            slot.status = "open"
            _history(
                session,
                "appointment_slot",
                slot.id,
                "closed",
                "open",
                "system",
                None,
                metadata={"rule": "appointment_cancelled", "appointment_id": str(appt.id)},
            )
        if slot is not None and slot.staff_user_id not in (actor_id, triggered_by):
            _notify_slot_owner(
                session,
                slot,
                appt,
                "appointment_cancelled",
                f"Rendez-vous {TYPE_LABEL[appt.appointment_type]} annulé",
            )
    _notify(
        session,
        await _owner_user(session, appt),
        appt,
        "appointment_cancelled",
        f"Rendez-vous {TYPE_LABEL[appt.appointment_type]} annulé",
        reason or "Votre rendez-vous a été annulé.",
    )


async def release_for_preregistration(session: AsyncSession, prereg_id: uuid.UUID) -> None:
    """Retrait du dossier (SA-74) : annule ses rendez-vous ouverts et libère les créneaux."""
    rows = await session.scalars(
        select(Appointment)
        .where(
            Appointment.preregistration_id == prereg_id,
            Appointment.status.in_(OPEN_APPOINTMENT),
        )
        .with_for_update()
    )
    for appt in rows:
        await _cancel(session, appt, "system", None, "Pré-inscription retirée par le candidat.")


# --- Rendez-vous : cas d'usage --------------------------------------------------------------------


async def bookable_types(
    session: AsyncSession, user: CurrentUser, preregistration_id: uuid.UUID
) -> dict[str, str | None]:
    """Types de rendez-vous du dossier → `None` si réservable, sinon la raison du blocage.

    Raisons : `status` (dossier pas au bon stade), `mcq_required`, `mcq_report_pending`,
    `appointment_exists`. Une proposition du staff en attente est réservable (`slot_offer` en donne
    les créneaux).
    Sert à proposer les bons choix ; `create` refait tous les contrôles.
    """
    prereg = await preregs.get_accessible(session, user, preregistration_id)
    open_types = set(
        await session.scalars(
            select(Appointment.appointment_type).where(
                Appointment.preregistration_id == prereg.id,
                Appointment.status.in_(ACTIVE),
            )
        )
    )
    result: dict[str, str | None] = {}
    for type_, statuses in ALLOWED_PREREG_STATUSES.items():
        if type_ in open_types:
            result[type_] = "appointment_exists"
        elif prereg.status not in statuses:
            result[type_] = "status"
        else:
            result[type_] = (
                await _interview_blocker(session, prereg.id) if type_ == "interview" else None
            )
    return result


@dataclass(frozen=True)
class SlotOffer:
    """Créneaux à présenter au candidat ; `appointment_id` : proposition du staff à accepter."""

    slots: list[SlotOut]
    appointment_id: uuid.UUID | None = None


async def slot_offer(
    session: AsyncSession,
    user: CurrentUser,
    preregistration_id: uuid.UUID,
    type_: str,
    params: PageParams,
) -> SlotOffer:
    """Créneaux encore libres pour ce dossier : ceux **proposés par le staff** s'il y a une
    proposition en attente, sinon tous ceux du bon type et du bon établissement."""
    prereg = await preregs.get_accessible(session, user, preregistration_id)
    proposal = await session.scalar(
        select(Appointment).where(
            Appointment.preregistration_id == prereg.id,
            Appointment.appointment_type == type_,
            Appointment.status == "proposed",
        )
    )
    if proposal is not None:
        rows = await session.scalars(
            select(AppointmentSlot)
            .where(
                AppointmentSlot.id.in_(proposal.offered_slot_ids or []),
                AppointmentSlot.status == "open",
                AppointmentSlot.starts_at > now_utc(),
            )
            .order_by(AppointmentSlot.starts_at, AppointmentSlot.id)
        )
        return SlotOffer([await _slot_out(session, s) for s in rows], proposal.id)
    page = await list_slots(
        session,
        user,
        params,
        type_=type_,
        institution_id=await _programme_institution(session, prereg),
    )
    return SlotOffer(page.items)


async def last_staff_cancellation(
    session: AsyncSession, user: CurrentUser, preregistration_ids: list[uuid.UUID]
) -> AppointmentOut | None:
    """Dernier rendez-vous annulé par l'établissement, à signaler au candidat.

    Rien si le candidat a annulé lui-même, s'il a déjà un autre rendez-vous de ce type, ou si la
    date prévue est passée.
    """
    appt = await session.scalar(
        select(Appointment)
        .join(AppointmentSlot, AppointmentSlot.id == Appointment.slot_id)
        .join(CandidateProfile, CandidateProfile.id == Appointment.candidate_profile_id)
        .where(
            CandidateProfile.user_id == user.id,
            Appointment.preregistration_id.in_(preregistration_ids),
            Appointment.status == "cancelled",
            AppointmentSlot.starts_at > now_utc(),
        )
        .order_by(Appointment.cancelled_at.desc())
        .limit(1)
    )
    if appt is None:
        return None
    by_candidate = await session.scalar(
        select(StatusHistory.id)
        .where(
            StatusHistory.entity_type == "appointment",
            StatusHistory.entity_id == appt.id,
            StatusHistory.to_status == "cancelled",
            StatusHistory.actor_type == "candidate",
        )
        .limit(1)
    )
    replaced = await session.scalar(
        select(Appointment.id)
        .where(
            Appointment.preregistration_id == appt.preregistration_id,
            Appointment.appointment_type == appt.appointment_type,
            Appointment.status.in_(ACTIVE),
        )
        .limit(1)
    )
    if by_candidate is not None or replaced is not None:
        return None
    return await appointment_out(session, appt)


async def create(
    session: AsyncSession, user: CurrentUser, data: AppointmentCreate, channel: Channel = UI
) -> AppointmentOut:
    """Candidat : réservation directe (`slot_id`). Staff : proposition (`proposed_slot_ids`)."""
    if _is_candidate(user):
        if data.slot_id is None:
            raise AppError(
                ErrorCode.FORBIDDEN,
                message="Le candidat réserve un créneau (slot_id) ; seul le staff propose.",
            )
        prereg = await preregs.get_accessible(session, user, data.preregistration_id, lock=True)
        slot_type = await session.scalar(
            select(AppointmentSlot.appointment_type).where(AppointmentSlot.id == data.slot_id)
        )
        if slot_type is None:
            raise _slot_unavailable(data.slot_id, "not_found")
        if data.type is not None and data.type != slot_type:
            raise _slot_unavailable(data.slot_id, "type_mismatch")
        await _check_prereg_allows(session, prereg, slot_type)
        await _ensure_no_open_of_type(session, prereg, slot_type)
        slot = await _lock_bookable_slot(
            session, data.slot_id, slot_type, await _programme_institution(session, prereg)
        )
        appt = Appointment(
            appointment_type=slot_type,
            candidate_profile_id=prereg.candidate_profile_id,
            preregistration_id=prereg.id,
            offered_slot_ids=[],
            status="proposed",
            booked_via=channel.booked_via,
            booked_by=user.id,
        )
        session.add(appt)
        await session.flush()
        await _take_slot(session, appt, slot, "candidate", user.id, None)
    else:
        _require_slot_manager(user)
        if data.proposed_slot_ids is None or data.type is None:
            raise AppError(
                ErrorCode.VALIDATION_ERROR,
                details=[{"field": "proposed_slot_ids", "issue": "required", "location": "body"}],
            )
        prereg = await preregs.get_accessible(session, user, data.preregistration_id, lock=True)
        await _check_prereg_allows(session, prereg, data.type)
        await _ensure_no_open_of_type(session, prereg, data.type)
        institution = await _programme_institution(session, prereg)
        ids = list(dict.fromkeys(data.proposed_slot_ids))
        for slot_id in ids:
            await _lock_bookable_slot(session, slot_id, data.type, institution)
        appt = Appointment(
            appointment_type=data.type,
            candidate_profile_id=prereg.candidate_profile_id,
            preregistration_id=prereg.id,
            offered_slot_ids=ids,
            status="proposed",
            booked_via="staff",
            booked_by=user.id,
        )
        session.add(appt)
        try:
            await session.flush()
        except IntegrityError as exc:
            await session.rollback()
            raise AppError(ErrorCode.CONFLICT, details={"reason": "appointment_exists"}) from exc
        _history(
            session,
            "appointment",
            appt.id,
            None,
            "proposed",
            "staff",
            user.id,
            metadata={"proposed_slot_ids": [str(i) for i in ids]},
        )
        _notify(
            session,
            await _owner_user(session, appt),
            appt,
            "appointment_reminder",
            f"Choisissez votre créneau ({TYPE_LABEL[data.type]})",
            f"{len(ids)} créneau(x) vous sont proposés : choisissez-en un.",
        )
    await session.commit()
    await session.refresh(appt)
    return await appointment_out(session, appt)


async def book(
    session: AsyncSession,
    user: CurrentUser,
    appointment_id: uuid.UUID,
    slot_id: uuid.UUID,
    channel: Channel = UI,
) -> AppointmentOut:
    """Le candidat choisit l'un des créneaux proposés (réservation avec verrou)."""
    if not _is_candidate(user):
        raise AppError(ErrorCode.FORBIDDEN)
    appt = await _get_appointment(session, user, appointment_id, lock=True)
    if appt.status != "proposed":
        raise AppError(
            ErrorCode.INVALID_STATUS_TRANSITION,
            details={"current_status": appt.status, "target_status": "scheduled", "allowed": []},
        )
    if slot_id not in (appt.offered_slot_ids or []):
        raise _slot_unavailable(slot_id, "not_proposed")
    prereg = await session.get(Preregistration, appt.preregistration_id)
    assert prereg is not None
    await _check_prereg_allows(session, prereg, appt.appointment_type)
    slot = await _lock_bookable_slot(
        session, slot_id, appt.appointment_type, await _programme_institution(session, prereg)
    )
    appt.booked_via = channel.booked_via
    await _take_slot(session, appt, slot, "candidate", user.id, "proposed")
    await session.commit()
    await session.refresh(appt)
    return await appointment_out(session, appt)


async def transition(
    session: AsyncSession,
    user: CurrentUser,
    appointment_id: uuid.UUID,
    target: str,
    reason: str | None,
) -> AppointmentOut:
    appt = await _get_appointment(session, user, appointment_id, lock=True)
    candidate = _is_candidate(user)
    table = CANDIDATE_TRANSITIONS if candidate else STAFF_TRANSITIONS
    if target not in table:
        raise AppError(ErrorCode.FORBIDDEN, details={"target_status": target})
    if appt.status not in table[target]:
        raise AppError(
            ErrorCode.INVALID_STATUS_TRANSITION,
            details={
                "current_status": appt.status,
                "target_status": target,
                "allowed": sorted(t for t, src in table.items() if appt.status in src),
            },
        )
    clean = reason.strip() if reason and reason.strip() else None
    if target == "cancelled":
        if not candidate and clean is None:
            raise AppError(
                ErrorCode.VALIDATION_ERROR,
                details=[{"field": "reason", "issue": "required", "location": "body"}],
            )
        await _cancel(
            session,
            appt,
            "candidate" if candidate else "staff",
            user.id,
            clean or "Annulé par le candidat.",
            reopen_slot=candidate,
        )
    else:
        if target in ("completed", "no_show"):
            slot = await session.get(AppointmentSlot, appt.slot_id) if appt.slot_id else None
            if slot is None or slot.starts_at > now_utc():
                raise AppError(
                    ErrorCode.INVALID_STATUS_TRANSITION,
                    message="On ne peut constater la tenue ou l'absence qu'après l'heure prévue.",
                    details={"current_status": appt.status, "target_status": target},
                )
        previous = appt.status
        appt.status = target
        if target == "confirmed":
            appt.confirmed_at = now_utc()
        _history(
            session,
            "appointment",
            appt.id,
            previous,
            target,
            "candidate" if candidate else "staff",
            user.id,
            reason=clean,
        )
    appt.updated_at = now_utc()
    await session.commit()
    await session.refresh(appt)
    return await appointment_out(session, appt)


async def list_(
    session: AsyncSession,
    user: CurrentUser,
    params: PageParams,
    *,
    status: str | None = None,
    type_: str | None = None,
    preregistration_id: uuid.UUID | None = None,
) -> Page[AppointmentOut]:
    stmt = select(Appointment)
    where: list[Any] = []
    if _is_candidate(user):
        stmt = stmt.join(CandidateProfile, CandidateProfile.id == Appointment.candidate_profile_id)
        where.append(CandidateProfile.user_id == user.id)
    else:
        where.append(await _staff_appointment_filter(session, user))
    if status:
        where.append(Appointment.status == status)
    if type_:
        where.append(Appointment.appointment_type == type_)
    if preregistration_id:
        where.append(Appointment.preregistration_id == preregistration_id)
    total = await session.scalar(select(func.count()).select_from(stmt.where(*where).subquery()))
    rows = await session.scalars(
        stmt.where(*where)
        .order_by(Appointment.created_at.desc(), Appointment.id)
        .offset(params.offset)
        .limit(params.limit)
    )
    return Page[AppointmentOut].build(
        [await appointment_out(session, a) for a in rows], total or 0, params
    )


async def get(
    session: AsyncSession, user: CurrentUser, appointment_id: uuid.UUID
) -> AppointmentOut:
    return await appointment_out(session, await _get_appointment(session, user, appointment_id))


def _ics_text(value: str) -> str:
    return value.replace("\\", "\\\\").replace(";", "\\;").replace(",", "\\,").replace("\n", "\\n")


async def calendar(session: AsyncSession, user: CurrentUser, appointment_id: uuid.UUID) -> str:
    """Export iCalendar (RFC 5545) d'un rendez-vous réservé ou confirmé."""
    appt = await _get_appointment(session, user, appointment_id)
    slot = await session.get(AppointmentSlot, appt.slot_id) if appt.slot_id else None
    if slot is None or appt.status not in ACTIVE:
        raise AppError(
            ErrorCode.CONFLICT,
            message="Aucun créneau réservé pour ce rendez-vous.",
            details={"reason": "not_scheduled", "current_status": appt.status},
        )
    code = await session.scalar(
        select(Institution.code).where(Institution.id == slot.institution_id)
    )
    fmt = "%Y%m%dT%H%M%SZ"
    lines = [
        "BEGIN:VCALENDAR",
        "VERSION:2.0",
        "PRODID:-//SmartCampus AI//Rendez-vous//FR",
        "CALSCALE:GREGORIAN",
        "METHOD:PUBLISH",
        "BEGIN:VEVENT",
        f"UID:{appt.id}@smartcampus.example",
        f"DTSTAMP:{now_utc().strftime(fmt)}",
        f"DTSTART:{slot.starts_at.astimezone(UTC).strftime(fmt)}",
        f"DTEND:{slot.ends_at.astimezone(UTC).strftime(fmt)}",
        "SUMMARY:" + _ics_text(f"Rendez-vous {TYPE_LABEL[appt.appointment_type]} ({code})"),
        "LOCATION:" + _ics_text(slot.location or ("En ligne" if slot.mode == "online" else "")),
        "STATUS:" + ("CONFIRMED" if appt.status == "confirmed" else "TENTATIVE"),
        "END:VEVENT",
        "END:VCALENDAR",
    ]
    return "\r\n".join(lines) + "\r\n"


# --- Notifications --------------------------------------------------------------------------------


async def list_notifications(
    session: AsyncSession, user: CurrentUser, params: PageParams, unread_only: bool = False
) -> Page[NotificationOut]:
    where: list[Any] = [Notification.user_id == user.id]
    if unread_only:
        where.append(Notification.read_at.is_(None))
    total = await session.scalar(select(func.count(Notification.id)).where(*where))
    rows = await session.scalars(
        select(Notification)
        .where(*where)
        .order_by(Notification.created_at.desc(), Notification.id)
        .offset(params.offset)
        .limit(params.limit)
    )
    items = [
        NotificationOut(
            id=n.id,
            type=n.type,
            title=n.title,
            body=n.body,
            link=n.link,
            entity_type=n.entity_type,
            entity_id=n.entity_id,
            read_at=n.read_at,
            created_at=n.created_at,
        )
        for n in rows
    ]
    return Page[NotificationOut].build(items, total or 0, params)


async def mark_read(session: AsyncSession, user: CurrentUser, notification_id: uuid.UUID) -> None:
    n = await session.scalar(
        select(Notification).where(
            Notification.id == notification_id, Notification.user_id == user.id
        )
    )
    if n is None:
        raise AppError(ErrorCode.NOT_FOUND)
    if n.read_at is None:
        n.read_at = now_utc()
        await session.commit()
