"""Suivi des candidats par le staff (SA-97) : dossiers, test et rendez-vous sur une même ligne.

Lecture seule. Mêmes périmètres que les préinscriptions (SA-5 règle S) : responsables IIT/ISB sur
leur établissement, sans les brouillons ; responsable entretiens à partir de `interview_stage`, avec
les seuls rendez-vous d'entretien. La direction et l'admin n'ont pas accès : ces lignes portent le
nom et l'e-mail du candidat.
"""

from __future__ import annotations

import uuid
from collections import defaultdict
from collections.abc import Sequence
from datetime import UTC, datetime
from typing import Any

from sqlalchemy import Select, func, or_, select
from sqlalchemy.dialects.postgresql import distinct_on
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
    Preregistration,
    Programme,
    UserAccount,
)
from app.schemas.candidate_tracking import (
    AppointmentFilter,
    TrackedAppointment,
    TrackedCandidate,
    TrackedCandidateDetail,
    TrackedCandidatePage,
)
from app.schemas.preregistrations import ProgrammeSummary
from app.services import candidate_profile as profiles
from app.services import preregistrations
from app.services.appointments import ACTIVE
from app.services.catalogue.publication import LEAD_ROLES

READER_ROLES = LEAD_ROLES | {Role.INTERVIEW_LEAD}


def _require_reader(user: CurrentUser) -> None:
    if not user.roles & READER_ROLES:
        raise AppError(ErrorCode.FORBIDDEN)


def _visible_appointments(user: CurrentUser) -> list[Any]:
    """Le responsable entretiens ne voit que les entretiens (même règle que `/appointments`)."""
    if user.roles & LEAD_ROLES:
        return []
    return [Appointment.appointment_type == "interview"]


def _files(*columns: Any) -> Select[Any]:
    return (
        select(*columns)
        .select_from(Preregistration)
        .join(Programme, Programme.id == Preregistration.programme_id)
        .join(Institution, Institution.id == Programme.institution_id)
        .join(CandidateProfile, CandidateProfile.id == Preregistration.candidate_profile_id)
        .join(UserAccount, UserAccount.id == CandidateProfile.user_id)
    )


ROW = (Preregistration, Programme, Institution.code, UserAccount.full_name, UserAccount.email)


def _appointment_filter(user: CurrentUser, wanted: AppointmentFilter) -> Any:
    mine = (
        select(Appointment.id)
        .outerjoin(AppointmentSlot, AppointmentSlot.id == Appointment.slot_id)
        .where(Appointment.preregistration_id == Preregistration.id, *_visible_appointments(user))
        .correlate(Preregistration)
    )
    upcoming = mine.where(
        Appointment.status.in_(ACTIVE), AppointmentSlot.starts_at > func.now()
    ).exists()
    to_choose = mine.where(Appointment.status == "proposed").exists()
    if wanted == "upcoming":
        return upcoming
    if wanted == "to_choose":
        return to_choose
    return ~upcoming & ~to_choose


async def _appointments(
    session: AsyncSession, user: CurrentUser, ids: Sequence[uuid.UUID]
) -> dict[uuid.UUID, list[TrackedAppointment]]:
    """Rendez-vous de chaque dossier, du plus récent au plus ancien."""
    rows = await session.execute(
        select(Appointment, AppointmentSlot)
        .outerjoin(AppointmentSlot, AppointmentSlot.id == Appointment.slot_id)
        .where(Appointment.preregistration_id.in_(ids), *_visible_appointments(user))
        .order_by(Appointment.created_at.desc(), Appointment.id)
    )
    found: dict[uuid.UUID, list[TrackedAppointment]] = defaultdict(list)
    for appt, slot in rows:
        found[appt.preregistration_id].append(
            TrackedAppointment(
                id=appt.id,
                type=appt.appointment_type,
                status=appt.status,
                starts_at=slot.starts_at if slot else None,
                ends_at=slot.ends_at if slot else None,
                mode=slot.mode if slot else None,
                location=slot.location if slot else None,
            )
        )
    return found


def _main_appointment(rows: list[TrackedAppointment]) -> TrackedAppointment | None:
    now = datetime.now(UTC)
    upcoming = [a for a in rows if a.status in ACTIVE and a.starts_at and a.starts_at > now]
    if upcoming:
        return min(upcoming, key=lambda a: a.starts_at or now)
    return next((a for a in rows if a.status == "proposed"), rows[0] if rows else None)


async def _tests(
    session: AsyncSession, ids: Sequence[uuid.UUID]
) -> dict[uuid.UUID, tuple[str, bool]]:
    """Dernier test de chaque dossier : (état, rapport validé). Un test non fini dont le délai est
    dépassé est `expired`, même si la base ne l'a pas encore constaté."""
    rows = await session.scalars(
        select(McqAttempt)
        .where(McqAttempt.preregistration_id.in_(ids))
        .ext(distinct_on(McqAttempt.preregistration_id))
        .order_by(McqAttempt.preregistration_id, McqAttempt.created_at.desc())
    )
    now = datetime.now(UTC)
    return {
        a.preregistration_id: (
            "expired"
            if a.status in preregistrations.OPEN_QCM and a.expires_at <= now
            else a.status,
            a.reviewed_at is not None,
        )
        for a in rows
    }


async def _build(
    session: AsyncSession, user: CurrentUser, rows: Sequence[Any]
) -> tuple[list[TrackedCandidate], dict[uuid.UUID, list[TrackedAppointment]]]:
    ids = [row[0].id for row in rows]
    appointments = await _appointments(session, user, ids) if ids else {}
    tests = await _tests(session, ids) if ids else {}
    items = []
    for prereg, programme, institution, full_name, email in rows:
        test_status, report_validated = tests.get(prereg.id, (None, False))
        items.append(
            TrackedCandidate(
                preregistration_id=prereg.id,
                candidate_id=prereg.candidate_profile_id,
                full_name=full_name,
                email=email,
                programme=ProgrammeSummary(
                    id=programme.id,
                    code=programme.code,
                    name=programme.name_fr,
                    institution=institution,
                    level=programme.programme_type,
                ),
                academic_year=prereg.academic_year,
                entry_level=prereg.entry_level,
                status=prereg.status,
                submitted_at=prereg.submitted_at,
                updated_at=prereg.updated_at,
                test_status=test_status,  # type: ignore[arg-type]
                report_validated=report_validated,
                appointment=_main_appointment(appointments.get(prereg.id, [])),
            )
        )
    return items, appointments


async def list_(
    session: AsyncSession,
    user: CurrentUser,
    params: PageParams,
    *,
    search: str | None = None,
    status: str | None = None,
    programme_id: uuid.UUID | None = None,
    academic_year: str | None = None,
    appointment: AppointmentFilter | None = None,
) -> TrackedCandidatePage:
    _require_reader(user)
    where: list[Any] = [await preregistrations.visibility(session, user)]
    # Chaque mot doit se trouver dans le nom ou l'e-mail : « ben ali » trouve « Ali Ben Salah ».
    for word in (search or "").split():
        where.append(
            or_(
                UserAccount.full_name.icontains(word, autoescape=True),
                UserAccount.email.icontains(word, autoescape=True),
            )
        )
    if programme_id:
        where.append(Preregistration.programme_id == programme_id)
    if academic_year:
        where.append(Preregistration.academic_year == academic_year)
    if appointment:
        where.append(_appointment_filter(user, appointment))
    counted = await session.execute(
        _files(Preregistration.status, func.count()).where(*where).group_by(Preregistration.status)
    )
    counts = {code: number for code, number in counted}
    total = counts.get(status, 0) if status else sum(counts.values())
    if status:
        where.append(Preregistration.status == status)
    rows = await session.execute(
        _files(*ROW)
        .where(*where)
        .order_by(Preregistration.updated_at.desc(), Preregistration.id)
        .offset(params.offset)
        .limit(params.limit)
    )
    items, _ = await _build(session, user, rows.all())
    page = Page[TrackedCandidate].build(items, total, params)
    return TrackedCandidatePage(items=page.items, meta=page.meta, counts=counts)


async def get(
    session: AsyncSession, user: CurrentUser, preregistration_id: uuid.UUID
) -> TrackedCandidateDetail:
    _require_reader(user)
    row = (
        await session.execute(
            _files(*ROW, CandidateProfile.user_id).where(
                await preregistrations.visibility(session, user),
                Preregistration.id == preregistration_id,
            )
        )
    ).one_or_none()
    if row is None:
        raise AppError(ErrorCode.NOT_FOUND)
    items, appointments = await _build(session, user, [row[:5]])
    profile = await profiles.load(session, row[5])
    assert profile is not None  # la préinscription référence ce profil
    return TrackedCandidateDetail(
        **items[0].model_dump(),
        profile=profiles.profile_out(profile),
        appointments=appointments.get(preregistration_id, []),
    )
