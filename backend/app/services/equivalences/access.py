"""Accès aux demandes d'équivalence (matrice SA-5 §4) et journal des statuts."""

from __future__ import annotations

import uuid
from typing import Any

from sqlalchemy import ColumnElement, select
from sqlalchemy.ext.asyncio import AsyncSession

from app.core.errors import AppError, ErrorCode
from app.core.security import CurrentUser, Role
from app.models import (
    CandidateProfile,
    Curriculum,
    EquivalenceRequest,
    Programme,
    StatusHistory,
)
from app.services.catalogue.publication import LEAD_ROLES, lead_institution_ids
from app.services.preregistrations import now_utc

REQUEST_ENTITY = "equivalence_request"
LINE_ENTITY = "equivalence_item"
EDITABLE_STATUSES = frozenset({"draft", "incomplete"})
FINAL_STATUSES = frozenset({"approved", "partially_approved", "rejected", "withdrawn"})


def is_owner(user: CurrentUser) -> bool:
    return Role.CANDIDATE in user.roles and not user.is_staff


async def access_filter(session: AsyncSession, user: CurrentUser) -> ColumnElement[bool]:
    """Candidat : ses demandes. Responsable IIT/ISB : son institution, hors brouillons."""
    if is_owner(user):
        return EquivalenceRequest.candidate_profile_id.in_(
            select(CandidateProfile.id).where(CandidateProfile.user_id == user.id)
        )
    if not user.roles & LEAD_ROLES:
        raise AppError(ErrorCode.FORBIDDEN)
    scope = await lead_institution_ids(session, user)
    in_scope = EquivalenceRequest.target_curriculum_id.in_(
        select(Curriculum.id)
        .join(Programme, Programme.id == Curriculum.programme_id)
        .where(Programme.institution_id.in_(scope))
    )
    # Une demande retirée avant tout envoi est restée privée.
    return in_scope & EquivalenceRequest.submitted_at.is_not(None)


async def get_accessible(
    session: AsyncSession,
    user: CurrentUser,
    request_id: uuid.UUID,
    *,
    lock: bool = False,
    owner_only: bool = False,
    staff_only: bool = False,
) -> EquivalenceRequest:
    """Demande visible de l'appelant ; 404 si absente ou hors périmètre, 403 si mauvais rôle."""
    if (owner_only and not is_owner(user)) or (staff_only and is_owner(user)):
        raise AppError(ErrorCode.FORBIDDEN)
    stmt = select(EquivalenceRequest).where(
        EquivalenceRequest.id == request_id, await access_filter(session, user)
    )
    if lock:
        stmt = stmt.with_for_update()
    row = await session.scalar(stmt.execution_options(populate_existing=True))
    if row is None:
        raise AppError(ErrorCode.NOT_FOUND)
    return row


def ensure_editable(request: EquivalenceRequest) -> None:
    if request.status not in EDITABLE_STATUSES:
        raise AppError(
            ErrorCode.INVALID_STATUS_TRANSITION,
            message="Cette demande ne peut plus être modifiée.",
            details={"current_status": request.status, "editable_in": sorted(EDITABLE_STATUSES)},
        )


def record(
    session: AsyncSession,
    entity_type: str,
    entity_id: uuid.UUID,
    from_status: str | None,
    to_status: str,
    actor_type: str,
    actor_user_id: uuid.UUID | None,
    *,
    reason: str | None = None,
    requires_human: bool = False,
    metadata: dict[str, Any] | None = None,
) -> None:
    """Ligne du journal `status_history` (SA-3 : toute transition est journalisée)."""
    session.add(
        StatusHistory(
            entity_type=entity_type,
            entity_id=entity_id,
            from_status=from_status,
            to_status=to_status,
            actor_type=actor_type,
            actor_user_id=actor_user_id,
            requires_human=requires_human,
            reason=reason,
            metadata_=metadata or {},
            changed_at=now_utc(),
        )
    )
