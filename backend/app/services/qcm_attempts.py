"""Passation du test QCM (SA-79) : composition, réponses, reprise, remise.

Tout est **déterministe**, sans LLM : le code tire au hasard des questions **validées par un
humain** (SA-78), les copie dans le test et les pose une par une. La correction, la note et le
rapport sont l'objet de SA-80 (`submitted → graded`).

Composition (12 questions, même grille pour tous) :

| Niveau    | Bachelier | Après licence ou prépa | Aptitude | Formation |
|-----------|-----------|------------------------|----------|-----------|
| facile    | 1 et 2    | 3                      | 1        | 2         |
| moyen     | 3         | 4                      | 1        | 2         |
| difficile | 4         | 5                      | 1        | 2         |

puis 3 questions ouvertes de motivation. Chaque critère de la formation a au moins une question,
sinon SA-80 ne pourrait pas calculer la note ; seule exception, un critère mesuré uniquement par les
questions d'une autre spécialité. S'il manque des questions, aucun test n'est créé et
les responsables de l'établissement sont prévenus.

Règles (validées par Yosr le 20/12/2026) : test ouvert dès que le dossier est vérifié, 7 jours pour
le finir sans chronomètre, réponses définitives, un seul essai ; le staff peut en rouvrir un.

États : `assigned → in_progress → submitted` (→ `graded`, SA-80) ; `expired` (délai dépassé,
constaté à la lecture) ; `cancelled` (staff, ou préinscription retirée).
"""

from __future__ import annotations

import random
import uuid
from collections.abc import Sequence
from datetime import UTC, datetime, timedelta
from typing import Any

from sqlalchemy import func, or_, select
from sqlalchemy.ext.asyncio import AsyncSession

from app.core.errors import AppError, ErrorCode
from app.core.pagination import Page, PageParams
from app.core.security import CurrentUser, Role
from app.models import (
    CandidateProfile,
    Institution,
    McqAttempt,
    McqAttemptItem,
    McqCriterion,
    McqQuestion,
    Notification,
    Preregistration,
    Programme,
    StatusHistory,
    UserRole,
)
from app.models import Role as RoleRow
from app.schemas.qcm_attempts import (
    QcmAnswerIn,
    QcmCurrentQuestion,
    QcmOptionOut,
    QcmOut,
    QcmSessionOut,
)
from app.services import preregistrations
from app.services.catalogue.publication import LEAD_ROLES, ROLE_INSTITUTION_CODE
from app.services.qcm_reports.queue import enqueue as enqueue_report

#: Dossier vérifié : le test peut être passé.
TESTABLE_STATUSES = frozenset({"under_review", "interview_stage"})
OPEN = preregistrations.OPEN_QCM
DONE = ("submitted", "graded")
VALIDITY = timedelta(days=7)

BACHELOR_TIERS = ((1, 2), (3,), (4,))
HIGHER_TIERS = ((3,), (4,), (5,))
#: Formations ouvertes après une licence ou un cycle préparatoire.
HIGHER_TYPES = frozenset({"engineering", "master"})
APTITUDE_PER_TIER = 1
PROGRAMME_PER_TIER = 2
OPEN_QUESTIONS = 3
#: Taille du test.
QUESTION_COUNT = 3 * (APTITUDE_PER_TIER + PROGRAMME_PER_TIER) + OPEN_QUESTIONS
#: Tirages essayés pour que chaque critère ait au moins une question.
MAX_DRAWS = 200

_RNG = random.SystemRandom()


def now_utc() -> datetime:
    return datetime.now(UTC)


# --- Erreurs --------------------------------------------------------------------------------------


def not_available(reason: str, message: str | None = None, **details: Any) -> AppError:
    return AppError(
        ErrorCode.QCM_NOT_AVAILABLE, message=message, details={"reason": reason, **details}
    )


def _invalid(field: str, issue: str) -> AppError:
    return AppError(
        ErrorCode.VALIDATION_ERROR,
        details=[{"field": field, "issue": issue, "location": "body"}],
    )


# --- Accès ----------------------------------------------------------------------------------------


def _is_candidate(user: CurrentUser) -> bool:
    return Role.CANDIDATE in user.roles and not user.is_staff


def require_candidate(user: CurrentUser) -> None:
    if not _is_candidate(user):
        raise AppError(ErrorCode.FORBIDDEN)


def require_staff(user: CurrentUser) -> None:
    if not user.roles & (LEAD_ROLES | {Role.INTERVIEW_LEAD}):
        raise AppError(ErrorCode.FORBIDDEN)


async def visible_attempt(
    session: AsyncSession, user: CurrentUser, attempt_id: uuid.UUID, *, lock: bool = False
) -> tuple[McqAttempt, Preregistration]:
    """Test visible de l'appelant (droits de la préinscription) ; 404 sinon."""
    stmt = select(McqAttempt).where(McqAttempt.id == attempt_id)
    if lock:
        stmt = stmt.with_for_update()
    attempt = await session.scalar(stmt.execution_options(populate_existing=True))
    if attempt is None:
        # Un rôle sans accès aux dossiers reçoit 403, que le test existe ou non.
        if not _is_candidate(user):
            require_staff(user)
        raise AppError(ErrorCode.NOT_FOUND)
    prereg = await preregistrations.get_accessible(session, user, attempt.preregistration_id)
    return attempt, prereg


def _due(attempt: McqAttempt) -> bool:
    return attempt.status in OPEN and attempt.expires_at <= now_utc()


def _history(
    session: AsyncSession,
    attempt: McqAttempt,
    previous: str | None,
    actor_type: str,
    actor_id: uuid.UUID | None,
    *,
    reason: str | None = None,
    **metadata: Any,
) -> None:
    session.add(
        StatusHistory(
            entity_type="mcq_attempt",
            entity_id=attempt.id,
            from_status=previous,
            to_status=attempt.status,
            actor_type=actor_type,
            actor_user_id=actor_id,
            reason=reason,
            metadata_=metadata,
        )
    )


def _expire(session: AsyncSession, attempt: McqAttempt) -> None:
    previous = attempt.status
    attempt.status = "expired"
    _history(session, attempt, previous, "system", None, rule="expires_at")


async def _ensure_usable(
    session: AsyncSession, attempt: McqAttempt, prereg: Preregistration
) -> None:
    """Test ouvert, dans les délais, pour un dossier toujours à l'étude."""
    if _due(attempt):
        _expire(session, attempt)
        await session.commit()
    if attempt.status == "expired":
        raise AppError(ErrorCode.QCM_EXPIRED)
    if attempt.status not in OPEN:
        raise not_available(
            f"status_{attempt.status}",
            status=attempt.status,
            report_validated=attempt.reviewed_at is not None,
        )
    if prereg.status not in TESTABLE_STATUSES:
        raise not_available("preregistration_status", preregistration_status=prereg.status)


# --- Lecture --------------------------------------------------------------------------------------


async def _answered(session: AsyncSession, ids: Sequence[uuid.UUID]) -> dict[uuid.UUID, int]:
    rows = await session.execute(
        select(McqAttemptItem.mcq_attempt_id, func.count())
        .where(McqAttemptItem.mcq_attempt_id.in_(ids), McqAttemptItem.answered_at.is_not(None))
        .group_by(McqAttemptItem.mcq_attempt_id)
    )
    return {attempt_id: count for attempt_id, count in rows}


def _out(attempt: McqAttempt, programme_id: uuid.UUID, answered: int) -> QcmOut:
    return QcmOut(
        id=attempt.id,
        preregistration_id=attempt.preregistration_id,
        programme_id=programme_id,
        # Délai dépassé mais pas encore constaté par une écriture : même réponse.
        status="expired" if _due(attempt) else attempt.status,  # type: ignore[arg-type]
        question_count=attempt.question_count,
        answered_count=answered,
        expires_at=attempt.expires_at,
        started_at=attempt.started_at,
        submitted_at=attempt.submitted_at,
        assigned_by=attempt.assigned_by,
        report_validated=attempt.reviewed_at is not None,
    )


async def _current_item(session: AsyncSession, attempt_id: uuid.UUID) -> McqAttemptItem | None:
    """Première question sans réponse : c'est elle qui porte la progression."""
    return await session.scalar(
        select(McqAttemptItem)
        .where(McqAttemptItem.mcq_attempt_id == attempt_id, McqAttemptItem.answered_at.is_(None))
        .order_by(McqAttemptItem.position)
        .limit(1)
    )


async def _session_out(
    session: AsyncSession, attempt: McqAttempt, prereg: Preregistration
) -> QcmSessionOut:
    item = await _current_item(session, attempt.id) if attempt.status == "in_progress" else None
    question = None
    if item is not None:
        snapshot = item.question_snapshot
        question = QcmCurrentQuestion(
            id=item.id,
            position=item.position,
            question_type=snapshot["question_type"],
            topic=snapshot["topic"],
            stem=snapshot["stem"],
            options=[QcmOptionOut(key=o["key"], text=o["text"]) for o in snapshot["options"]],
        )
    answered = (await _answered(session, [attempt.id])).get(attempt.id, 0)
    return QcmSessionOut(qcm=_out(attempt, prereg.programme_id, answered), question=question)


async def get(session: AsyncSession, user: CurrentUser, attempt_id: uuid.UUID) -> QcmOut:
    attempt, prereg = await visible_attempt(session, user, attempt_id)
    answered = (await _answered(session, [attempt.id])).get(attempt.id, 0)
    return _out(attempt, prereg.programme_id, answered)


async def list_(
    session: AsyncSession,
    user: CurrentUser,
    params: PageParams,
    *,
    preregistration_id: uuid.UUID | None = None,
) -> Page[QcmOut]:
    """Tests visibles : les siens (candidat), ceux de son périmètre (staff)."""
    if not _is_candidate(user):
        require_staff(user)
    scope = await preregistrations.visibility(session, user)
    stmt = (
        select(McqAttempt, Preregistration.programme_id)
        .join(Preregistration, Preregistration.id == McqAttempt.preregistration_id)
        .join(Programme, Programme.id == Preregistration.programme_id)
        .join(CandidateProfile, CandidateProfile.id == Preregistration.candidate_profile_id)
        .where(scope)
    )
    if preregistration_id:
        stmt = stmt.where(McqAttempt.preregistration_id == preregistration_id)
    total = await session.scalar(select(func.count()).select_from(stmt.subquery()))
    rows = (
        await session.execute(
            stmt.order_by(McqAttempt.created_at.desc(), McqAttempt.id)
            .offset(params.offset)
            .limit(params.limit)
        )
    ).all()
    answered = await _answered(session, [a.id for a, _ in rows])
    return Page[QcmOut].build(
        [_out(a, pid, answered.get(a.id, 0)) for a, pid in rows], int(total or 0), params
    )


async def latest_by_preregistration(
    session: AsyncSession, user: CurrentUser, preregistration_ids: Sequence[uuid.UUID]
) -> dict[uuid.UUID, QcmOut]:
    """Dernier test de chaque dossier du candidat (absent : jamais passé)."""
    require_candidate(user)
    rows = (
        await session.execute(
            select(McqAttempt, Preregistration.programme_id)
            .join(Preregistration, Preregistration.id == McqAttempt.preregistration_id)
            .join(CandidateProfile, CandidateProfile.id == Preregistration.candidate_profile_id)
            .where(
                CandidateProfile.user_id == user.id,
                McqAttempt.preregistration_id.in_(preregistration_ids),
            )
            .order_by(McqAttempt.created_at, McqAttempt.id)
        )
    ).all()
    answered = await _answered(session, [a.id for a, _ in rows])
    return {a.preregistration_id: _out(a, pid, answered.get(a.id, 0)) for a, pid in rows}


# --- Composition ----------------------------------------------------------------------------------


def _pick(
    pool: list[McqQuestion], count: int, speciality_id: uuid.UUID | None, rng: random.Random
) -> list[McqQuestion]:
    """Tire `count` questions, dont au moins une de la spécialité du candidat s'il y en a."""
    own = [q for q in pool if speciality_id and q.speciality_id == speciality_id]
    first = [rng.choice(own)] if own else []
    rest = [q for q in pool if q not in first]
    picked = first + rng.sample(rest, count - len(first))
    rng.shuffle(picked)
    return picked


def draw(
    questions: Sequence[McqQuestion],
    criteria: set[str],
    tiers: Sequence[tuple[int, ...]],
    speciality_id: uuid.UUID | None,
    rng: random.Random | None = None,
) -> list[McqQuestion]:
    """Tire le test dans des questions déjà filtrées (validées, formation, spécialité).

    Lève `QCM_NOT_AVAILABLE` avec le détail de ce qui manque.
    """
    rng = rng or _RNG
    if not criteria:
        raise not_available("criteria_not_defined")
    usable = [q for q in questions if q.criterion_key in criteria]
    closed = [q for q in usable if q.question_type == "choice"]
    opened = [q for q in usable if q.question_type == "open"]

    groups: list[tuple[list[McqQuestion], int]] = []
    missing: list[dict[str, Any]] = []
    for levels in tiers:
        level = [q for q in closed if q.difficulty in levels]
        for group, pool, needed in (
            ("aptitude", [q for q in level if q.programme_id is None], APTITUDE_PER_TIER),
            ("programme", [q for q in level if q.programme_id is not None], PROGRAMME_PER_TIER),
        ):
            groups.append((pool, needed))
            if len(pool) < needed:
                missing.append(
                    {
                        "group": group,
                        "levels": list(levels),
                        "needed": needed,
                        "available": len(pool),
                    }
                )
    groups.append((opened, OPEN_QUESTIONS))
    if len(opened) < OPEN_QUESTIONS:
        missing.append({"group": "motivation", "needed": OPEN_QUESTIONS, "available": len(opened)})
    if missing:
        raise not_available("not_enough_questions", missing=missing)

    for _ in range(MAX_DRAWS):
        test = [q for pool, n in groups for q in _pick(pool, n, speciality_id, rng)]
        if {q.criterion_key for q in test} >= criteria:
            return test
    covered = {q.criterion_key for q in usable}
    raise not_available("criterion_not_covered", criteria=sorted(criteria - covered))


def _snapshot(question: McqQuestion) -> dict[str, Any]:
    """Copie figée, avec le corrigé (jamais renvoyé au candidat) : sert à SA-80."""
    return {
        "question_type": question.question_type,
        "topic": question.topic,
        "criterion_key": question.criterion_key,
        "difficulty": question.difficulty,
        "stem": question.stem,
        "options": question.options,
        "correct_keys": question.correct_keys,
        "expected_points": question.expected_points,
        "explanation": question.explanation,
    }


async def _compose(session: AsyncSession, prereg: Preregistration) -> list[McqQuestion]:
    programme = await session.get_one(Programme, prereg.programme_id)
    criteria = set(
        await session.scalars(
            select(McqCriterion.key).where(McqCriterion.programme_id == programme.id)
        )
    )
    questions = list(
        await session.scalars(
            select(McqQuestion).where(
                McqQuestion.status == "validated",
                or_(McqQuestion.programme_id.is_(None), McqQuestion.programme_id == programme.id),
                or_(
                    McqQuestion.speciality_id.is_(None),
                    McqQuestion.speciality_id == prereg.speciality_id,
                ),
            )
        )
    )
    # Critère mesuré seulement par les questions d'une **autre** spécialité : il ne concerne pas ce
    # candidat (sinon aucun test ne serait possible). SA-80 répartit son poids sur les autres.
    elsewhere = set(
        await session.scalars(
            select(McqQuestion.criterion_key).where(
                McqQuestion.status == "validated",
                McqQuestion.programme_id == programme.id,
                McqQuestion.speciality_id.is_not(None),
            )
        )
    )
    criteria -= elsewhere - {q.criterion_key for q in questions}
    tiers = HIGHER_TIERS if programme.programme_type in HIGHER_TYPES else BACHELOR_TIERS
    try:
        return draw(questions, criteria, tiers, prereg.speciality_id)
    except AppError:
        await _alert_leads(session, programme)
        raise


async def lead_ids(session: AsyncSession, programme: Programme) -> set[uuid.UUID]:
    """Comptes des responsables académiques de l'établissement de la formation."""
    institution = await session.scalar(
        select(Institution.code).where(Institution.id == programme.institution_id)
    )
    roles = [role.value for role, code in ROLE_INSTITUTION_CODE.items() if code == institution]
    leads = await session.scalars(
        select(UserRole.user_id)
        .join(RoleRow, RoleRow.id == UserRole.role_id)
        .where(RoleRow.code.in_(roles), UserRole.revoked_at.is_(None))
        .distinct()
    )
    return set(leads)


async def _alert_leads(session: AsyncSession, programme: Programme) -> None:
    """Prévient les responsables qu'un test n'a pas pu être créé (une alerte non lue à la fois)."""
    warned = set(
        await session.scalars(
            select(Notification.user_id).where(
                Notification.type == "qcm_bank_incomplete",
                Notification.entity_id == programme.id,
                Notification.read_at.is_(None),
            )
        )
    )
    for user_id in await lead_ids(session, programme) - warned:
        session.add(
            Notification(
                user_id=user_id,
                type="qcm_bank_incomplete",
                title=f"Test impossible à créer : {programme.name_fr}",
                body="Un candidat attend son test : il manque des questions validées ou des "
                "critères de notation pour cette formation.",
                entity_type="programme",
                entity_id=programme.id,
            )
        )
    await session.commit()


# --- Écriture -------------------------------------------------------------------------------------


async def _create(
    session: AsyncSession,
    user: CurrentUser,
    preregistration_id: uuid.UUID,
    reason: str | None,
    actor_type: str,
) -> tuple[McqAttempt, Preregistration]:
    """Ouvre un test, sans valider la transaction. Verrou sur le dossier : un seul test ouvert."""
    candidate = _is_candidate(user)
    if not candidate:
        require_staff(user)
        if reason is None:
            raise _invalid("reason", "required")
    prereg = await preregistrations.get_accessible(session, user, preregistration_id, lock=True)
    if prereg.status not in TESTABLE_STATUSES:
        raise not_available("preregistration_status", preregistration_status=prereg.status)
    previous = list(
        await session.scalars(
            select(McqAttempt)
            .where(McqAttempt.preregistration_id == prereg.id)
            .order_by(McqAttempt.created_at.desc())
            .with_for_update()
            .execution_options(populate_existing=True)
        )
    )
    for attempt in previous:
        if _due(attempt):
            _expire(session, attempt)
            await session.flush()
    opened = next((a for a in previous if a.status in OPEN), None)
    if opened is not None:
        if candidate:
            return opened, prereg
        raise AppError(
            ErrorCode.CONFLICT,
            message="Un test est déjà ouvert pour ce dossier.",
            details={"reason": "qcm_open", "qcm_id": str(opened.id)},
        )
    if candidate and previous:
        # Un seul essai : un nouveau test est une décision du staff.
        status = previous[0].status
        await session.commit()
        raise not_available("single_attempt", status=status)

    questions = await _compose(session, prereg)
    attempt = McqAttempt(
        preregistration_id=prereg.id,
        status="assigned",
        question_count=len(questions),
        assigned_by=None if candidate else user.id,
        expires_at=now_utc() + VALIDITY,
    )
    session.add(attempt)
    await session.flush()
    for position, question in enumerate(questions, start=1):
        session.add(
            McqAttemptItem(
                mcq_attempt_id=attempt.id,
                position=position,
                mcq_question_id=question.id,
                question_snapshot=_snapshot(question),
            )
        )
    _history(
        session, attempt, None, "staff" if not candidate else actor_type, user.id, reason=reason
    )
    if not candidate:
        owner = await session.scalar(
            select(CandidateProfile.user_id).where(
                CandidateProfile.id == prereg.candidate_profile_id
            )
        )
        session.add(
            Notification(
                user_id=owner,
                type="qcm_assigned",
                title="Un test est ouvert pour votre préinscription",
                body="Vous avez 7 jours pour le passer, depuis le chat.",
                entity_type="mcq_attempt",
                entity_id=attempt.id,
            )
        )
    await session.flush()
    return attempt, prereg


def _start(session: AsyncSession, attempt: McqAttempt, user: CurrentUser, actor_type: str) -> None:
    if attempt.status != "in_progress":
        previous = attempt.status
        attempt.status = "in_progress"
        attempt.started_at = now_utc()
        _history(session, attempt, previous, actor_type, user.id)


async def create(
    session: AsyncSession, user: CurrentUser, preregistration_id: uuid.UUID, reason: str | None
) -> QcmOut:
    attempt, prereg = await _create(session, user, preregistration_id, reason, "candidate")
    await session.commit()
    await session.refresh(attempt)
    answered = (await _answered(session, [attempt.id])).get(attempt.id, 0)
    return _out(attempt, prereg.programme_id, answered)


async def begin(
    session: AsyncSession, user: CurrentUser, preregistration_id: uuid.UUID
) -> QcmSessionOut:
    """Outil de l'agent : crée le test du candidat et le démarre, en une seule transaction."""
    require_candidate(user)
    attempt, prereg = await _create(session, user, preregistration_id, None, "ai_agent")
    _start(session, attempt, user, "ai_agent")
    await session.commit()
    await session.refresh(attempt)
    return await _session_out(session, attempt, prereg)


async def start(session: AsyncSession, user: CurrentUser, attempt_id: uuid.UUID) -> QcmSessionOut:
    """Démarre le test, ou le **reprend** à la première question sans réponse."""
    require_candidate(user)
    attempt, prereg = await visible_attempt(session, user, attempt_id, lock=True)
    await _ensure_usable(session, attempt, prereg)
    _start(session, attempt, user, "candidate")
    await session.commit()
    await session.refresh(attempt)
    return await _session_out(session, attempt, prereg)


async def current(session: AsyncSession, user: CurrentUser, attempt_id: uuid.UUID) -> QcmSessionOut:
    """Question courante d'un test en cours (lecture)."""
    require_candidate(user)
    attempt, prereg = await visible_attempt(session, user, attempt_id)
    await _ensure_usable(session, attempt, prereg)
    return await _session_out(session, attempt, prereg)


async def answer(
    session: AsyncSession,
    user: CurrentUser,
    attempt_id: uuid.UUID,
    data: QcmAnswerIn,
    *,
    submit_when_complete: bool = False,
) -> QcmSessionOut:
    """Enregistre la réponse à la question courante ; elle est définitive.

    `submit_when_complete` : la dernière réponse remet aussi le test, dans la même transaction.
    """
    require_candidate(user)
    attempt, prereg = await visible_attempt(session, user, attempt_id, lock=True)
    await _ensure_usable(session, attempt, prereg)
    if attempt.status != "in_progress":
        raise not_available("not_started", status=attempt.status)
    item = await _current_item(session, attempt.id)
    if item is None or item.id != data.question_id:
        raise not_available(
            "not_current_question",
            message="Cette question n'est plus la question en cours.",
            current_question_id=str(item.id) if item else None,
        )
    snapshot = item.question_snapshot
    if snapshot["question_type"] == "open":
        if data.answer_text is None:
            raise _invalid("answer_text", "required")
        item.answer_text = data.answer_text
    else:
        if data.answer_key not in {o["key"] for o in snapshot["options"]}:
            raise _invalid("answer_key", "unknown_option")
        item.answer_keys = [data.answer_key]
    item.answered_at = now_utc()
    await session.flush()
    if submit_when_complete and await _current_item(session, attempt.id) is None:
        await _submit(session, attempt, user)
    await session.commit()
    await session.refresh(attempt)
    return await _session_out(session, attempt, prereg)


async def _submit(session: AsyncSession, attempt: McqAttempt, user: CurrentUser) -> None:
    """Remise : le rapport est préparé en arrière-plan (SA-80)."""
    previous = attempt.status
    attempt.status = "submitted"
    attempt.submitted_at = now_utc()
    _history(session, attempt, previous, "candidate", user.id)
    await enqueue_report(session, attempt.id, user.id)


async def submit(session: AsyncSession, user: CurrentUser, attempt_id: uuid.UUID) -> QcmOut:
    """Remet le test complet. L'entretien attend la validation du rapport (SA-80)."""
    require_candidate(user)
    attempt, prereg = await visible_attempt(session, user, attempt_id, lock=True)
    await _ensure_usable(session, attempt, prereg)
    answered = (await _answered(session, [attempt.id])).get(attempt.id, 0)
    if attempt.status != "in_progress" or answered < attempt.question_count:
        raise not_available(
            "unanswered_questions", answered=answered, question_count=attempt.question_count
        )
    await _submit(session, attempt, user)
    await session.commit()
    await session.refresh(attempt)
    return _out(attempt, prereg.programme_id, answered)


async def cancel(
    session: AsyncSession, user: CurrentUser, attempt_id: uuid.UUID, reason: str
) -> QcmOut:
    """Annulation par le staff (motif obligatoire) ; un autre test peut ensuite être ouvert."""
    require_staff(user)
    attempt, prereg = await visible_attempt(session, user, attempt_id, lock=True)
    if _due(attempt):
        _expire(session, attempt)
        await session.commit()
    if attempt.status not in OPEN:
        raise AppError(
            ErrorCode.INVALID_STATUS_TRANSITION,
            details={"current_status": attempt.status, "target_status": "cancelled"},
        )
    previous = attempt.status
    attempt.status = "cancelled"
    _history(session, attempt, previous, "staff", user.id, reason=reason)
    await session.commit()
    await session.refresh(attempt)
    answered = (await _answered(session, [attempt.id])).get(attempt.id, 0)
    return _out(attempt, prereg.programme_id, answered)
