"""Lecture et validation du rapport de test (SA-80).

| Action                  | Resp. académique (son établissement) | Resp. entretiens | Candidat |
|-------------------------|--------------------------------------|------------------|----------|
| lister, lire            | oui                                  | oui              | non      |
| relancer la préparation | oui                                  | oui              | non      |
| valider                 | oui                                  | non              | non      |

Le candidat lit seulement son retour, sans note, après la validation.

« Valider » signifie « rapport lu, l'entretien peut avoir lieu ». Ce n'est pas une décision
d'admission : il n'y a pas de refus, car le test n'est pas éliminatoire.
"""

from __future__ import annotations

import uuid
from typing import Any

from sqlalchemy import func, select
from sqlalchemy.ext.asyncio import AsyncSession

from app.core.config import Settings
from app.core.errors import AppError, ErrorCode
from app.core.pagination import Page, PageParams
from app.core.security import CurrentUser
from app.models import (
    CandidateProfile,
    McqAttempt,
    McqAttemptItem,
    Notification,
    Preregistration,
    Programme,
    StatusHistory,
    UserAccount,
)
from app.schemas.qcm_reports import QcmFeedbackOut, QcmReportSummary, QcmResultOut, ReportItemOut
from app.services import preregistrations
from app.services.catalogue.publication import LEAD_ROLES
from app.services.qcm_attempts import DONE, not_available, now_utc, require_candidate, require_staff
from app.services.qcm_attempts import visible_attempt as _attempt
from app.services.qcm_reports import queue
from app.services.qcm_reports.analysis import UNRELIABLE_REASONS

TO_VALIDATE = "to_validate"
VALIDATED = "validated"


def _rows(scope: Any) -> Any:
    return (
        select(McqAttempt, UserAccount.full_name, Programme.name_fr)
        .join(Preregistration, Preregistration.id == McqAttempt.preregistration_id)
        .join(Programme, Programme.id == Preregistration.programme_id)
        .join(CandidateProfile, CandidateProfile.id == Preregistration.candidate_profile_id)
        .join(UserAccount, UserAccount.id == CandidateProfile.user_id)
        .where(scope, McqAttempt.status.in_(DONE))
    )


async def _summaries(
    session: AsyncSession, settings: Settings, rows: list[Any]
) -> list[QcmReportSummary]:
    waiting = [a.id for a, _, _ in rows if a.status == "submitted"]
    states = await queue.states(session, settings, waiting) if waiting else {}
    out = []
    for attempt, candidate, programme in rows:
        if attempt.status == "submitted":
            state, reason = states[attempt.id]
        else:
            state, reason = (VALIDATED if attempt.reviewed_at else TO_VALIDATE), None
        out.append(
            QcmReportSummary(
                qcm_id=attempt.id,
                preregistration_id=attempt.preregistration_id,
                candidate_name=candidate,
                programme_name=programme,
                submitted_at=attempt.submitted_at,
                state=state,  # type: ignore[arg-type]
                state_reason=reason,
                score=None if attempt.score is None else float(attempt.score),
                level=(attempt.ai_summary or {}).get("level"),
                validated_at=attempt.reviewed_at,
            )
        )
    return out


async def list_(
    session: AsyncSession, user: CurrentUser, settings: Settings, params: PageParams
) -> Page[QcmReportSummary]:
    """Tests terminés de son périmètre : ceux qui attendent une validation d'abord."""
    require_staff(user)
    stmt = _rows(await preregistrations.visibility(session, user))
    total = await session.scalar(select(func.count()).select_from(stmt.subquery()))
    rows = await session.execute(
        stmt.order_by(
            McqAttempt.reviewed_at.is_not(None),
            McqAttempt.status,
            McqAttempt.submitted_at.desc(),
            McqAttempt.id,
        )
        .offset(params.offset)
        .limit(params.limit)
    )
    items = await _summaries(session, settings, list(rows.all()))
    return Page[QcmReportSummary].build(items, int(total or 0), params)


def _item(item: McqAttemptItem) -> ReportItemOut:
    snapshot, evaluation = item.question_snapshot, item.evaluation or {}
    issue = evaluation.get("issue")
    return ReportItemOut(
        position=item.position,
        question_type=snapshot["question_type"],
        criterion_key=snapshot["criterion_key"],
        stem=snapshot["stem"],
        options=snapshot["options"],
        answer_keys=item.answer_keys,
        correct_keys=snapshot["correct_keys"],
        is_correct=item.is_correct,
        answer_text=item.answer_text,
        reliable=evaluation.get("reliable", True),
        issue=UNRELIABLE_REASONS[issue] if issue else None,
        elements=evaluation.get("elements", []),
    )


async def result(
    session: AsyncSession, user: CurrentUser, settings: Settings, attempt_id: uuid.UUID
) -> QcmResultOut:
    """Rapport complet ; 409 avec l'état et sa raison tant qu'il n'est pas prêt."""
    require_staff(user)
    attempt, _ = await _attempt(session, user, attempt_id)
    if attempt.status not in DONE:
        raise not_available(f"status_{attempt.status}", status=attempt.status)
    row = (await session.execute(_rows(McqAttempt.id == attempt.id))).one()
    [summary] = await _summaries(session, settings, [row])
    if attempt.status != "graded":
        raise not_available("report_not_ready", summary.state_reason, state=summary.state)
    items = await session.scalars(
        select(McqAttemptItem)
        .where(McqAttemptItem.mcq_attempt_id == attempt.id)
        .order_by(McqAttemptItem.position)
        .execution_options(populate_existing=True)
    )
    report = {k: v for k, v in (attempt.ai_summary or {}).items() if k != "level"}
    return QcmResultOut.model_validate(
        {
            **summary.model_dump(),
            **report,
            "max_score": int(attempt.max_score or 0),
            "items": [_item(i) for i in items],
            "generated_by_model": attempt.generator_model,
            "prompt_version": attempt.prompt_version,
        }
    )


async def validate(
    session: AsyncSession, user: CurrentUser, settings: Settings, attempt_id: uuid.UUID
) -> QcmResultOut:
    """Décision **humaine** : l'entretien devient réservable et le candidat est prévenu."""
    if not user.roles & LEAD_ROLES:
        raise AppError(ErrorCode.FORBIDDEN)
    attempt, prereg = await _attempt(session, user, attempt_id, lock=True)
    if attempt.status != "graded" or attempt.reviewed_at is not None:
        raise AppError(
            ErrorCode.INVALID_STATUS_TRANSITION,
            details={
                "current_status": attempt.status,
                "reason": "already_validated" if attempt.reviewed_at else "report_not_ready",
            },
        )
    attempt.reviewed_by = user.id
    attempt.reviewed_at = attempt.candidate_feedback_released_at = now_utc()
    session.add(
        StatusHistory(
            entity_type="mcq_attempt",
            entity_id=attempt.id,
            from_status="graded",
            to_status="graded",
            actor_type="staff",
            actor_user_id=user.id,
            requires_human=True,
            metadata_={"action": "report_validated"},
        )
    )
    owner = await session.scalar(
        select(CandidateProfile.user_id).where(CandidateProfile.id == prereg.candidate_profile_id)
    )
    session.add(
        Notification(
            user_id=owner,
            type="qcm_report_validated",
            title="Vous pouvez réserver votre entretien",
            body="Votre test a été étudié. Choisissez un créneau depuis le chat.",
            entity_type="mcq_attempt",
            entity_id=attempt.id,
        )
    )
    await session.commit()
    return await result(session, user, settings, attempt_id)


async def retry(
    session: AsyncSession, user: CurrentUser, settings: Settings, attempt_id: uuid.UUID
) -> QcmReportSummary:
    """Relance une préparation en échec (ou jamais lancée)."""
    require_staff(user)
    attempt, _ = await _attempt(session, user, attempt_id, lock=True)
    if attempt.status != "submitted":
        raise AppError(
            ErrorCode.INVALID_STATUS_TRANSITION, details={"current_status": attempt.status}
        )
    await queue.enqueue(session, attempt.id, user.id)
    await session.commit()
    row = (await session.execute(_rows(McqAttempt.id == attempt_id))).one()
    return (await _summaries(session, settings, [row]))[0]


async def feedback(
    session: AsyncSession, user: CurrentUser, attempt_id: uuid.UUID
) -> QcmFeedbackOut:
    """Retour qualitatif du candidat, publié à la validation du rapport."""
    require_candidate(user)
    attempt, _ = await _attempt(session, user, attempt_id)
    if attempt.candidate_feedback_released_at is None:
        raise not_available("feedback_not_released", status=attempt.status)
    return QcmFeedbackOut(
        qcm_id=attempt.id,
        status=attempt.status,  # type: ignore[arg-type]
        candidate_feedback=attempt.candidate_feedback,
        candidate_feedback_released_at=attempt.candidate_feedback_released_at,
    )
