"""Banque de questions et critères d'évaluation (SA-78 ; SA-3 P8, contrat SA-5 « QCM »).

Tout est **déterministe** : aucun LLM ici. SA-79 choisira des questions `validated`, SA-80
appliquera les critères et leurs poids.

Machine à états (SA-3 P8) : `draft → validated` (humain obligatoire), `draft → retired`
(question refusée), `validated → retired`. Une question validée ne se modifie plus : on la
retire et on en crée une autre, les passations gardant leur copie figée.

Droits (SA-5) :

| Action                 | Responsable IIT / ISB       | Resp. entretiens | Admin |
|------------------------|-----------------------------|------------------|-------|
| lire                   | ses formations + communes   | tout             | tout  |
| créer, modifier        | ses formations              | tout             | tout  |
| valider                | ses formations              | tout             | non   |
| retirer                | ses formations              | tout             | non   |
| critères : modifier    | ses formations              | tout             | non   |

Une question commune sert aux deux établissements : seuls le responsable entretiens et
l'admin la modifient. Le candidat n'accède à aucune de ces fonctions (corrigé).
"""

from __future__ import annotations

import uuid
from datetime import UTC, datetime
from typing import Any

from sqlalchemy import func, or_, select
from sqlalchemy.ext.asyncio import AsyncSession

from app.core.errors import AppError, ErrorCode
from app.core.pagination import Page, PageParams
from app.core.security import CurrentUser, Role
from app.models import McqCriterion, McqQuestion, Programme, Speciality, StatusHistory
from app.schemas.qcm import (
    CriteriaOut,
    CriteriaPut,
    CriterionIn,
    QcmQuestionCreate,
    QcmQuestionOut,
    QcmQuestionPatch,
    QuestionOption,
    reference_answer_error,
)
from app.services.catalogue.publication import LEAD_ROLES, lead_institution_ids
from app.services.catalogue.tx import flush_or_translate, staff_transaction

WRITER_ROLES = LEAD_ROLES | {Role.INTERVIEW_LEAD, Role.PLATFORM_ADMIN}
#: Décisions humaines sur la banque : l'admin de la plateforme n'en fait pas partie (SA-5).
VALIDATOR_ROLES = LEAD_ROLES | {Role.INTERVIEW_LEAD}


# --- Droits ---------------------------------------------------------------------------------------


async def _scope(
    session: AsyncSession, user: CurrentUser, allowed: frozenset[Role] | set[Role]
) -> set[uuid.UUID] | None:
    """Établissements accessibles : `None` = tous, sinon ceux du responsable académique."""
    roles = user.roles & allowed
    if not roles:
        raise AppError(ErrorCode.FORBIDDEN)
    if roles - LEAD_ROLES:
        return None
    return await lead_institution_ids(session, user)


def _out_of_scope() -> AppError:
    return AppError(ErrorCode.FORBIDDEN, details={"reason": "out_of_scope"})


async def _programme(
    session: AsyncSession, programme_id: uuid.UUID, *, lock: bool = False
) -> Programme:
    stmt = select(Programme).where(Programme.id == programme_id)
    if lock:
        # Sérialise « valider une question » et « changer les critères » d'une formation.
        stmt = stmt.with_for_update()
    programme = await session.scalar(stmt)
    if programme is None:
        raise AppError(ErrorCode.NOT_FOUND, details={"programme_id": str(programme_id)})
    return programme


async def _check_programme(
    session: AsyncSession,
    programme_id: uuid.UUID | None,
    scope: set[uuid.UUID] | None,
    *,
    write: bool = True,
) -> None:
    if programme_id is None:
        if write and scope is not None:
            raise AppError(ErrorCode.FORBIDDEN, details={"reason": "common_question"})
        return
    programme = await _programme(session, programme_id)
    if scope is not None and programme.institution_id not in scope:
        raise _out_of_scope()


# --- Outils ---------------------------------------------------------------------------------------


def _invalid(field: str, issue: str) -> AppError:
    return AppError(
        ErrorCode.VALIDATION_ERROR,
        details=[{"field": field, "issue": issue, "location": "body"}],
    )


def _transition_error(question: McqQuestion, reason: str) -> AppError:
    return AppError(
        ErrorCode.INVALID_STATUS_TRANSITION,
        details={"current_status": question.status, "reason": reason},
    )


def _history(
    session: AsyncSession,
    question: McqQuestion,
    from_status: str | None,
    user: CurrentUser,
    *,
    requires_human: bool = False,
    reason: str | None = None,
) -> None:
    session.add(
        StatusHistory(
            entity_type="mcq_question",
            entity_id=question.id,
            from_status=from_status,
            to_status=question.status,
            actor_type="staff",
            actor_user_id=user.id,
            requires_human=requires_human,
            reason=reason,
            metadata_={},
        )
    )


def _out(question: McqQuestion, programme_code: str | None) -> QcmQuestionOut:
    return QcmQuestionOut.model_validate(
        {
            **{
                name: getattr(question, name)
                for name in QcmQuestionOut.model_fields
                if name != "programme_code"
            },
            "programme_code": programme_code,
        }
    )


async def _reload(session: AsyncSession, question: McqQuestion) -> QcmQuestionOut:
    await session.refresh(question)
    code = None
    if question.programme_id:
        code = await session.scalar(
            select(Programme.code).where(Programme.id == question.programme_id)
        )
    return _out(question, code)


async def _locked(session: AsyncSession, question_id: uuid.UUID) -> McqQuestion:
    question = await session.scalar(
        select(McqQuestion)
        .where(McqQuestion.id == question_id)
        .with_for_update()
        .execution_options(populate_existing=True)
    )
    if question is None:
        raise AppError(ErrorCode.NOT_FOUND, details={"question_id": str(question_id)})
    return question


async def _ensure_unique(
    session: AsyncSession,
    programme_id: uuid.UUID | None,
    stem: str,
    exclude: uuid.UUID | None = None,
) -> None:
    """Le même énoncé ne doit pas être posé deux fois pour une formation (hors questions
    retirées) : contrôle d'aide à la saisie, sans contrainte en base."""
    stmt = select(McqQuestion.id).where(
        func.lower(McqQuestion.stem) == func.lower(stem),
        McqQuestion.status != "retired",
        McqQuestion.programme_id.is_(None)
        if programme_id is None
        else McqQuestion.programme_id == programme_id,
    )
    if exclude:
        stmt = stmt.where(McqQuestion.id != exclude)
    existing = await session.scalar(stmt.limit(1))
    if existing:
        raise AppError(
            ErrorCode.CONFLICT,
            message="Cette question existe déjà dans la banque.",
            details={"reason": "duplicate_question", "question_id": str(existing)},
        )


# --- Questions ------------------------------------------------------------------------------------


async def list_questions(
    session: AsyncSession,
    user: CurrentUser,
    params: PageParams,
    *,
    programme_id: uuid.UUID | None = None,
    speciality_id: uuid.UUID | None = None,
    common: bool | None = None,
    status: str | None = None,
    question_type: str | None = None,
    difficulty: int | None = None,
    criterion_key: str | None = None,
    topic: str | None = None,
    search: str | None = None,
) -> Page[QcmQuestionOut]:
    scope = await _scope(session, user, WRITER_ROLES)
    where: list[Any] = []
    if scope is not None:
        where.append(or_(McqQuestion.programme_id.is_(None), Programme.institution_id.in_(scope)))
    if programme_id:
        where.append(McqQuestion.programme_id == programme_id)
    if common is not None:
        where.append(
            McqQuestion.programme_id.is_(None) if common else McqQuestion.programme_id.is_not(None)
        )
    for column, value in (
        (McqQuestion.speciality_id, speciality_id),
        (McqQuestion.status, status),
        (McqQuestion.question_type, question_type),
        (McqQuestion.difficulty, difficulty),
        (McqQuestion.criterion_key, criterion_key),
    ):
        if value is not None:
            where.append(column == value)
    if topic:
        where.append(func.lower(McqQuestion.topic) == topic.strip().lower())
    if search:
        where.append(McqQuestion.stem.icontains(search.strip(), autoescape=True))

    base = select(McqQuestion, Programme.code).outerjoin(
        Programme, Programme.id == McqQuestion.programme_id
    )
    total = await session.scalar(select(func.count()).select_from(base.where(*where).subquery()))
    rows = await session.execute(
        base.where(*where)
        .order_by(
            Programme.code.nulls_first(), McqQuestion.difficulty, McqQuestion.topic, McqQuestion.id
        )
        .offset(params.offset)
        .limit(params.limit)
    )
    return Page[QcmQuestionOut].build([_out(q, code) for q, code in rows], int(total or 0), params)


async def get_question(
    session: AsyncSession, user: CurrentUser, question_id: uuid.UUID
) -> QcmQuestionOut:
    scope = await _scope(session, user, WRITER_ROLES)
    question = await session.get(McqQuestion, question_id)
    if question is None:
        raise AppError(ErrorCode.NOT_FOUND, details={"question_id": str(question_id)})
    await _check_programme(session, question.programme_id, scope, write=False)
    return await _reload(session, question)


async def create_question(
    session: AsyncSession, user: CurrentUser, data: QcmQuestionCreate
) -> QcmQuestionOut:
    scope = await _scope(session, user, WRITER_ROLES)
    async with staff_transaction(session, user):
        await _check_programme(session, data.programme_id, scope)
        if data.speciality_id:
            owner = await session.scalar(
                select(Speciality.programme_id).where(Speciality.id == data.speciality_id)
            )
            if owner != data.programme_id:
                raise _invalid("speciality_id", "la spécialité n'appartient pas à la formation")
        await _ensure_unique(session, data.programme_id, data.stem)
        question = McqQuestion(**data.model_dump(), status="draft", created_by=user.id)
        session.add(question)
        await flush_or_translate(session)
        _history(session, question, None, user)
    return await _reload(session, question)


async def update_question(
    session: AsyncSession, user: CurrentUser, question_id: uuid.UUID, data: QcmQuestionPatch
) -> QcmQuestionOut:
    """Corrige un brouillon, ou retire une question (`status = retired`)."""
    scope = await _scope(session, user, VALIDATOR_ROLES if data.status else WRITER_ROLES)
    async with staff_transaction(session, user):
        question = await _locked(session, question_id)
        await _check_programme(session, question.programme_id, scope)
        if data.status == "retired":
            if question.status == "retired":
                raise _transition_error(question, "already_retired")
            previous = question.status
            question.status = "retired"
            question.retired_at = datetime.now(UTC)
            _history(session, question, previous, user, reason=data.reason)
        else:
            if question.status != "draft":
                raise _transition_error(question, "only_draft_is_editable")
            for name, value in data.model_dump(
                exclude_unset=True, exclude={"status", "reason"}
            ).items():
                setattr(question, name, value)
            error = reference_answer_error(
                question.question_type,
                [QuestionOption.model_validate(o) for o in question.options],
                question.correct_keys,
                question.expected_points,
            )
            if error:
                raise _invalid("question_type", error)
            await _ensure_unique(session, question.programme_id, question.stem, question.id)
        await flush_or_translate(session)
    return await _reload(session, question)


async def validate_question(
    session: AsyncSession, user: CurrentUser, question_id: uuid.UUID
) -> QcmQuestionOut:
    """Validation **humaine** : la question devient utilisable dans les tests."""
    scope = await _scope(session, user, VALIDATOR_ROLES)
    async with staff_transaction(session, user):
        question = await _locked(session, question_id)
        await _check_programme(session, question.programme_id, scope)
        if question.status != "draft":
            raise _transition_error(question, "only_draft_can_be_validated")
        if question.programme_id:
            await _programme(session, question.programme_id, lock=True)
            keys = {c.key for c in await _criteria(session, question.programme_id)}
            if question.criterion_key not in keys:
                raise AppError(
                    ErrorCode.CONFLICT,
                    message="Le critère de cette question n'est pas défini pour la formation.",
                    details={
                        "reason": "unknown_criterion" if keys else "criteria_not_defined",
                        "criterion_key": question.criterion_key,
                        "defined": sorted(keys),
                    },
                )
        question.status = "validated"
        question.validated_by = user.id
        question.validated_at = datetime.now(UTC)
        await flush_or_translate(session)
        _history(session, question, "draft", user, requires_human=True)
    return await _reload(session, question)


# --- Critères d'évaluation ------------------------------------------------------------------------


async def _criteria(session: AsyncSession, programme_id: uuid.UUID) -> list[McqCriterion]:
    rows = await session.scalars(
        select(McqCriterion)
        .where(McqCriterion.programme_id == programme_id)
        .order_by(McqCriterion.position)
    )
    return list(rows)


async def _criteria_out(session: AsyncSession, programme: Programme) -> CriteriaOut:
    items = [
        CriterionIn(
            key=c.key,
            label_fr=c.label_fr,
            description_fr=c.description_fr,
            weight_percent=c.weight_percent,
        )
        for c in await _criteria(session, programme.id)
    ]
    return CriteriaOut(
        programme_id=programme.id,
        programme_code=programme.code,
        items=items,
        total_percent=sum(i.weight_percent for i in items),
    )


async def get_criteria(
    session: AsyncSession, user: CurrentUser, programme_id: uuid.UUID
) -> CriteriaOut:
    scope = await _scope(session, user, WRITER_ROLES)
    programme = await _programme(session, programme_id)
    if scope is not None and programme.institution_id not in scope:
        raise _out_of_scope()
    return await _criteria_out(session, programme)


async def put_criteria(
    session: AsyncSession, user: CurrentUser, programme_id: uuid.UUID, data: CriteriaPut
) -> CriteriaOut:
    """Remplace les critères d'une formation. Un critère utilisé par une question validée ne
    peut pas disparaître (409) : il faut d'abord retirer la question."""
    scope = await _scope(session, user, VALIDATOR_ROLES)
    async with staff_transaction(session, user):
        programme = await _programme(session, programme_id, lock=True)
        if scope is not None and programme.institution_id not in scope:
            raise _out_of_scope()
        new_keys = {c.key for c in data.items}
        existing = {c.key: c for c in await _criteria(session, programme_id)}
        removed = set(existing) - new_keys
        if removed:
            used = await session.scalars(
                select(McqQuestion.criterion_key)
                .where(
                    McqQuestion.programme_id == programme_id,
                    McqQuestion.status == "validated",
                    McqQuestion.criterion_key.in_(removed),
                )
                .distinct()
            )
            if blocked := sorted(k for k in used if k):
                raise AppError(
                    ErrorCode.CONFLICT,
                    message="Un critère supprimé est encore utilisé par des questions validées.",
                    details={"reason": "criterion_in_use", "criterion_keys": blocked},
                )
            for key in removed:
                await session.delete(existing[key])
        for position, item in enumerate(data.items, start=1):
            row = existing.get(item.key)
            if row is None:
                row = McqCriterion(programme_id=programme_id, key=item.key)
                session.add(row)
            row.label_fr = item.label_fr
            row.description_fr = item.description_fr
            row.weight_percent = item.weight_percent
            row.position = position
            row.updated_by = user.id
        await flush_or_translate(session)
    return await _criteria_out(session, programme)
