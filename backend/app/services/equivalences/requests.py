"""Demandes d'équivalence : création, matières confirmées, statuts, décisions, rapport.

Transitions (SA-3 P4) :

| De                           | Vers                                     | Qui                    |
|------------------------------|------------------------------------------|------------------------|
| (création)                   | draft                                    | candidat               |
| draft, incomplete            | submitted                                | candidat               |
| submitted                    | incomplete / analysis_in_progress        | système (complétude)   |
| analysis_in_progress         | analysis_ready                           | agent IA (worker)      |
| analysis_in_progress         | under_review                             | système (échec)        |
| analysis_in_progress         | under_review (examen manuel)             | responsable            |
| analysis_ready               | under_review                             | responsable            |
| under_review                 | incomplete (motif)                       | responsable            |
| under_review                 | approved, partially_approved, rejected   | responsable, HITL      |
| analysis_ready, under_review | analysis_in_progress (relance)           | responsable            |
| tout état non final          | withdrawn                                | candidat               |

L'IA n'écrit que les colonnes `ai_*` ; les colonnes `final_*` viennent du responsable.
"""

from __future__ import annotations

import uuid
from decimal import Decimal
from typing import Any

from sqlalchemy import delete, func, select
from sqlalchemy.ext.asyncio import AsyncSession

from app.core.config import Settings
from app.core.errors import AppError, ErrorCode
from app.core.pagination import Page, PageParams
from app.core.security import CurrentUser
from app.models import (
    CandidateAttachment,
    CandidateProfile,
    Curriculum,
    EquivalenceItem,
    EquivalenceReport,
    EquivalenceRequest,
    Notification,
    Preregistration,
    StatusHistory,
)
from app.schemas.equivalences import (
    AnalysisAccepted,
    CurriculumRef,
    DecisionSummary,
    EquivalenceCreate,
    EquivalenceOut,
    EquivalencePatch,
    EquivalenceStatus,
    LineDecisionIn,
    LineOut,
    Origin,
    OriginSubject,
    Proposal,
    ReportDetails,
    ReportOut,
    SubjectIn,
    SubjectOut,
    SubjectsIn,
    SubjectsOut,
)
from app.schemas.preregistrations import MissingItem
from app.services import candidate_profile as profiles
from app.services.catalogue.publication import today_tunis
from app.services.equivalences import queue
from app.services.equivalences.access import (
    EDITABLE_STATUSES,
    FINAL_STATUSES,
    LINE_ENTITY,
    REQUEST_ENTITY,
    access_filter,
    ensure_editable,
    get_accessible,
    is_owner,
    record,
)
from app.services.equivalences.catalogue import (
    official_curriculum,
    official_subjects,
    subject_names,
)
from app.services.equivalences.comparison import RATE_REASONS
from app.services.equivalences.documents import attach_existing
from app.services.preregistrations import FINAL_STATUSES as FINAL_PREREGISTRATION
from app.services.preregistrations import _programme_summary, now_utc

NON_FINAL = frozenset(
    {
        "draft",
        "submitted",
        "incomplete",
        "analysis_in_progress",
        "analysis_ready",
        "under_review",
    }
)
CANDIDATE_TRANSITIONS: dict[str, frozenset[str]] = {
    "submitted": EDITABLE_STATUSES,
    "withdrawn": NON_FINAL,
}
STAFF_TRANSITIONS: dict[str, frozenset[str]] = {
    "under_review": frozenset({"analysis_ready", "analysis_in_progress"}),
    "incomplete": frozenset({"under_review"}),
    "approved": frozenset({"under_review"}),
    "partially_approved": frozenset({"under_review"}),
    "rejected": frozenset({"under_review"}),
}
DECISIONS = frozenset({"approved", "partially_approved", "rejected"})
REASON_REQUIRED = frozenset({"incomplete", "rejected"})
REANALYSIS_FROM = frozenset({"analysis_ready", "under_review"})
REVIEW_STATES = {
    "approved": "validated",
    "partially_approved": "validated",
    "rejected": "rejected",
    "withdrawn": None,
}
#: Titre de la notification envoyée au candidat.
DECISION_TITLES = {
    "approved": "Équivalence accordée",
    "partially_approved": "Équivalence accordée en partie",
    "rejected": "Équivalence refusée",
}
REPORT_NOTICE = (
    "Estimation indicative préparée automatiquement. Seul le responsable académique décide de "
    "l'équivalence."
)
NO_ANALYSIS_NOTICE = (
    "Aucune analyse automatique pour cette demande : le responsable académique l'examine à la main."
)


def _invalid_field(field: str, issue: str, message: str | None = None) -> AppError:
    return AppError(
        ErrorCode.VALIDATION_ERROR,
        message=message,
        details=[{"field": field, "issue": issue, "location": "body"}],
    )


# --- Lecture -------------------------------------------------------------------------------------


async def _items(session: AsyncSession, request_id: uuid.UUID) -> list[EquivalenceItem]:
    return list(
        await session.scalars(
            select(EquivalenceItem)
            .where(EquivalenceItem.equivalence_request_id == request_id)
            .order_by(EquivalenceItem.position, EquivalenceItem.id)
            .execution_options(populate_existing=True)
        )
    )


async def _documents(session: AsyncSession, request_id: uuid.UUID) -> list[CandidateAttachment]:
    return list(
        await session.scalars(
            select(CandidateAttachment)
            .where(CandidateAttachment.equivalence_request_id == request_id)
            .order_by(CandidateAttachment.created_at, CandidateAttachment.id)
        )
    )


def _missing(
    request: EquivalenceRequest, documents: list[CandidateAttachment], item_count: int
) -> list[MissingItem]:
    """Contrôle de complétude (SA-3 P4 n° 3 et 5)."""
    missing = []
    if not any(d.attachment_type == "grade_transcript" for d in documents):
        missing.append(
            MissingItem(field="transcript_document_ids", message="Relevé de notes manquant.")
        )
    if not item_count or request.subjects_confirmed_at is None:
        missing.append(
            MissingItem(field="subjects", message="Matières suivies à saisir et à confirmer.")
        )
    return missing


def _decision_summary(
    request: EquivalenceRequest, items: list[EquivalenceItem]
) -> DecisionSummary | None:
    if request.status not in DECISIONS:
        return None
    counts = {d: sum(i.decision == d for i in items) for d in ("accepted", "modified", "rejected")}
    granted = Decimal(0)
    if request.status != "rejected":  # demande refusée : les lignes acceptées ne donnent rien
        granted = sum((i.final_credits or Decimal(0) for i in items), Decimal(0))
    return DecisionSummary(**counts, credits_granted=granted)


async def to_out(
    session: AsyncSession, settings: Settings, request: EquivalenceRequest
) -> EquivalenceOut:
    curriculum = await session.get(Curriculum, request.target_curriculum_id)
    assert curriculum is not None  # clé étrangère
    items = await _items(session, request.id)
    documents = await _documents(session, request.id)
    reason = await session.scalar(
        select(StatusHistory.reason)
        .where(StatusHistory.entity_type == REQUEST_ENTITY, StatusHistory.entity_id == request.id)
        .order_by(StatusHistory.changed_at.desc())
        .limit(1)
    )
    return EquivalenceOut(
        id=request.id,
        candidate_id=request.candidate_profile_id,
        preregistration_id=request.preregistration_id,
        target_programme=await _programme_summary(session, curriculum.programme_id),
        target_curriculum=CurriculumRef(
            id=curriculum.id,
            version_label=curriculum.version_label,
            academic_year=curriculum.academic_year,
        ),
        target_level=request.target_level,
        origin=Origin(
            institution_name=request.origin_institution_name,
            programme_name=request.origin_programme_label,
            completed_years=request.origin_completed_years,
        ),
        transcript_document_ids=[d.id for d in documents],
        status=request.status,
        subjects_confirmed_at=request.subjects_confirmed_at,
        missing=_missing(request, documents, len(items))
        if request.status in EDITABLE_STATUSES
        else [],
        analysis=await queue.state(session, settings, queue.COMPARISON, request.id),
        status_reason=reason,
        decision_summary=_decision_summary(request, items),
        submitted_at=request.submitted_at,
        decided_at=request.decided_at,
        created_at=request.created_at,
        updated_at=request.updated_at,
    )


async def list_(
    session: AsyncSession,
    settings: Settings,
    user: CurrentUser,
    params: PageParams,
    status: EquivalenceStatus | None,
) -> Page[EquivalenceOut]:
    where = [await access_filter(session, user)]
    if status is not None:
        where.append(EquivalenceRequest.status == status)
    total = await session.scalar(select(func.count(EquivalenceRequest.id)).where(*where))
    rows = await session.scalars(
        select(EquivalenceRequest)
        .where(*where)
        .order_by(EquivalenceRequest.created_at.desc(), EquivalenceRequest.id)
        .offset(params.offset)
        .limit(params.limit)
    )
    items = [await to_out(session, settings, row) for row in rows]
    return Page[EquivalenceOut].build(items, total or 0, params)


async def get(
    session: AsyncSession, settings: Settings, user: CurrentUser, request_id: uuid.UUID
) -> EquivalenceOut:
    return await to_out(session, settings, await get_accessible(session, user, request_id))


# --- Brouillon -----------------------------------------------------------------------------------


async def _preregistration(
    session: AsyncSession, profile_id: uuid.UUID, data: EquivalenceCreate
) -> Preregistration | None:
    if data.preregistration_id is None:
        return None
    row = await session.scalar(
        select(Preregistration).where(
            Preregistration.id == data.preregistration_id,
            Preregistration.candidate_profile_id == profile_id,
        )
    )
    if row is None:
        raise _invalid_field("preregistration_id", "not_found")
    if row.programme_id != data.target_programme_id:
        raise _invalid_field("preregistration_id", "programme_mismatch")
    if row.status in FINAL_PREREGISTRATION:
        raise AppError(
            ErrorCode.CONFLICT,
            message="Cette pré-inscription est terminée.",
            details={"reason": "preregistration_closed", "current_status": row.status},
        )
    return row


async def create(
    session: AsyncSession, settings: Settings, user: CurrentUser, data: EquivalenceCreate
) -> EquivalenceOut:
    """Ouvre un brouillon vers le cursus publié de la formation visée."""
    profiles.ensure_candidate(user)
    # Le verrou du profil sérialise deux créations simultanées du même candidat.
    profile_id = await session.scalar(
        select(CandidateProfile.id).where(CandidateProfile.user_id == user.id).with_for_update()
    )
    if profile_id is None:
        raise AppError(
            ErrorCode.CONFLICT,
            message="Complétez d'abord votre profil candidat.",
            details={"reason": "profile_required", "hint": "PUT /candidates/me/profile"},
        )
    prereg = await _preregistration(session, profile_id, data)
    level = data.target_level or (prereg.entry_level if prereg else None)
    if level is None or level < 2:
        raise _invalid_field(
            "target_level",
            "required",
            "Indiquez l'année d'entrée visée (à partir de la 2e année) : les matières des années "
            "antérieures sont comparées.",
        )
    speciality_id = data.speciality_id or (prereg.speciality_id if prereg else None)
    curriculum = await official_curriculum(
        session, data.target_programme_id, speciality_id, today_tunis()
    )
    if not await official_subjects(session, curriculum.id, level):
        raise AppError(
            ErrorCode.CONFLICT,
            message="Le programme publié ne contient aucune matière avant cette année.",
            details={"reason": "no_official_subjects"},
        )
    existing = await session.scalar(
        select(EquivalenceRequest.id).where(
            EquivalenceRequest.candidate_profile_id == profile_id,
            EquivalenceRequest.target_curriculum_id == curriculum.id,
            EquivalenceRequest.status.not_in(FINAL_STATUSES),
        )
    )
    if existing is not None:
        raise AppError(
            ErrorCode.CONFLICT,
            message="Une demande d'équivalence est déjà en cours pour cette formation.",
            details={"reason": "active_request_exists", "existing_request_id": str(existing)},
        )
    request = EquivalenceRequest(
        candidate_profile_id=profile_id,
        preregistration_id=data.preregistration_id,
        target_curriculum_id=curriculum.id,
        target_level=level,
        status="draft",
    )
    _set_origin(request, data.origin)
    session.add(request)
    await session.flush()
    await attach_existing(session, request, data.transcript_document_ids)
    record(session, REQUEST_ENTITY, request.id, None, "draft", "candidate", user.id)
    return await _commit(session, settings, request)


def _set_origin(request: EquivalenceRequest, origin: Origin) -> None:
    request.origin_institution_name = origin.institution_name
    request.origin_programme_label = origin.programme_name
    request.origin_completed_years = origin.completed_years


async def _commit(
    session: AsyncSession, settings: Settings, request: EquivalenceRequest
) -> EquivalenceOut:
    await session.commit()
    await session.refresh(request)
    return await to_out(session, settings, request)


async def update_draft(
    session: AsyncSession,
    settings: Settings,
    user: CurrentUser,
    request_id: uuid.UUID,
    data: EquivalencePatch,
) -> EquivalenceOut:
    request = await get_accessible(session, user, request_id, lock=True, owner_only=True)
    ensure_editable(request)
    if data.origin is not None:
        _set_origin(request, data.origin)
    if data.transcript_document_ids is not None:
        await attach_existing(session, request, data.transcript_document_ids)
    return await _commit(session, settings, request)


# --- Matières confirmées par le candidat ---------------------------------------------------------


def _subject_out(item: EquivalenceItem) -> SubjectOut:
    return SubjectOut(
        id=item.id,
        name=item.origin_subject_label,
        hours=item.origin_hours,
        credits=item.origin_credits,
        grade=item.origin_grade,
        content=item.origin_content,
        competencies=item.origin_competencies,
        source=item.origin_source,
        source_document_id=item.origin_attachment_id,
        locked=item.decision != "proposed",
    )


async def get_subjects(
    session: AsyncSession, user: CurrentUser, request_id: uuid.UUID
) -> SubjectsOut:
    request = await get_accessible(session, user, request_id)
    items = await _items(session, request.id)
    return SubjectsOut(
        confirmed_at=request.subjects_confirmed_at, subjects=[_subject_out(i) for i in items]
    )


def _is_extracted(subject: SubjectIn, document: CandidateAttachment | None) -> bool:
    """Vrai si la ligne est restée identique à une ligne lue dans cette pièce."""
    if document is None:
        return False

    def number(value: Any) -> Decimal | None:
        return None if value is None else Decimal(str(value))

    def values(line: dict[str, Any]) -> tuple[Any, ...]:
        texts = (line.get(k) for k in ("name", "content", "competencies"))
        return (
            *(None if t is None else " ".join(t.split()) for t in texts),
            *(number(line.get(k)) for k in ("hours", "credits", "grade")),
        )

    wanted = values(subject.model_dump())
    return any(wanted == values(line) for line in (document.extraction or {}).get("subjects", []))


async def put_subjects(
    session: AsyncSession, user: CurrentUser, request_id: uuid.UUID, data: SubjectsIn
) -> SubjectsOut:
    """Enregistre les matières relues par le candidat (remplace les lignes non examinées)."""
    request = await get_accessible(session, user, request_id, lock=True, owner_only=True)
    ensure_editable(request)
    documents = {d.id: d for d in await _documents(session, request.id)}
    for index, subject in enumerate(data.subjects):
        if subject.source_document_id and subject.source_document_id not in documents:
            raise _invalid_field(f"subjects.{index}.source_document_id", "not_found")
    await session.execute(
        delete(EquivalenceItem).where(
            EquivalenceItem.equivalence_request_id == request.id,
            EquivalenceItem.decision == "proposed",
        )
    )
    last = await session.scalar(
        select(func.max(EquivalenceItem.position)).where(
            EquivalenceItem.equivalence_request_id == request.id
        )
    )
    for position, subject in enumerate(data.subjects, start=(last or 0) + 1):
        document = documents.get(subject.source_document_id)
        session.add(
            EquivalenceItem(
                equivalence_request_id=request.id,
                position=position,
                origin_subject_label=subject.name,
                origin_hours=subject.hours,
                origin_credits=subject.credits,
                origin_grade=subject.grade,
                origin_content=subject.content,
                origin_competencies=subject.competencies,
                origin_source="extracted_from_document"
                if _is_extracted(subject, document)
                else "declared",
                origin_attachment_id=subject.source_document_id,
            )
        )
    request.subjects_confirmed_at = now_utc()
    await session.commit()
    return await get_subjects(session, user, request_id)


# --- Transitions ---------------------------------------------------------------------------------


def _invalid_transition(
    request: EquivalenceRequest, target: str, table: dict[str, frozenset[str]]
) -> AppError:
    return AppError(
        ErrorCode.INVALID_STATUS_TRANSITION,
        details={
            "current_status": request.status,
            "target_status": target,
            "allowed": sorted(t for t, sources in table.items() if request.status in sources),
        },
    )


async def _submit(session: AsyncSession, user: CurrentUser, request: EquivalenceRequest) -> None:
    previous = request.status
    request.submitted_at = now_utc()
    record(session, REQUEST_ENTITY, request.id, previous, "submitted", "candidate", user.id)
    documents = await _documents(session, request.id)
    items = await _items(session, request.id)
    missing = _missing(request, documents, len(items))
    if missing:
        request.status = "incomplete"
        record(
            session,
            REQUEST_ENTITY,
            request.id,
            "submitted",
            "incomplete",
            "system",
            None,
            reason="Éléments manquants : " + " ; ".join(m.message for m in missing),
            metadata={
                "rule": "completeness_check",
                "missing": [m.model_dump() for m in missing],
            },
        )
        return
    await _start_analysis(session, request, "submitted", "system", None, requested_by=user.id)


async def _start_analysis(
    session: AsyncSession,
    request: EquivalenceRequest,
    previous: str,
    actor_type: str,
    actor_user_id: uuid.UUID | None,
    *,
    requested_by: uuid.UUID,
) -> uuid.UUID:
    request.status = "analysis_in_progress"
    job_id = await queue.enqueue(
        session,
        queue.COMPARISON,
        request.id,
        request_id=request.id,
        requested_by=requested_by,
    )
    record(
        session,
        REQUEST_ENTITY,
        request.id,
        previous,
        "analysis_in_progress",
        actor_type,
        actor_user_id,
        metadata={"job_id": str(job_id)},
    )
    return job_id


async def _decide(
    session: AsyncSession,
    user: CurrentUser,
    request: EquivalenceRequest,
    target: str,
    reason: str | None,
) -> None:
    """Décision officielle : toutes les lignes doivent avoir été décidées par un humain."""
    items = await _items(session, request.id)
    pending = sum(item.decision == "proposed" for item in items)
    granted = any(item.decision in ("accepted", "modified") for item in items)
    failed = []
    if pending:
        failed.append("lines_pending")
    if target != "rejected" and not granted:
        failed.append("no_line_granted")
    if failed:
        raise AppError(
            ErrorCode.INVALID_STATUS_TRANSITION,
            message="Décidez d'abord chaque ligne."
            if pending
            else "Aucune ligne n'est acceptée : la demande ne peut pas être accordée.",
            details={
                "current_status": request.status,
                "target_status": target,
                "failed_guards": failed,
                "pending_lines": pending,
            },
        )
    request.decided_by = user.id
    request.decided_at = now_utc()
    request.decision_note = reason


async def _notify_decision(
    session: AsyncSession, request: EquivalenceRequest, target: str, reason: str | None
) -> None:
    owner = await session.scalar(
        select(CandidateProfile.user_id).where(CandidateProfile.id == request.candidate_profile_id)
    )
    session.add(
        Notification(
            user_id=owner,
            type="equivalence_decided",
            title=DECISION_TITLES[target],
            body=reason or "Le détail des matières est visible dans votre demande.",
            link="/candidat/pre-inscription",
            entity_type=REQUEST_ENTITY,
            entity_id=request.id,
        )
    )


async def transition(
    session: AsyncSession,
    settings: Settings,
    user: CurrentUser,
    request_id: uuid.UUID,
    target: str,
    reason: str | None,
) -> EquivalenceOut:
    request = await get_accessible(session, user, request_id, lock=True)
    owner = is_owner(user)
    table, other = (
        (CANDIDATE_TRANSITIONS, STAFF_TRANSITIONS)
        if owner
        else (STAFF_TRANSITIONS, CANDIDATE_TRANSITIONS)
    )
    if target not in table:
        if target in other:
            raise AppError(ErrorCode.FORBIDDEN, details={"target_status": target})
        raise _invalid_transition(request, target, table)
    if request.status not in table[target]:
        raise _invalid_transition(request, target, table)
    if target in REASON_REQUIRED and reason is None:
        raise _invalid_field("reason", "required")

    if target == "submitted":
        await _submit(session, user, request)
        return await _commit(session, settings, request)
    if target in DECISIONS:
        await _decide(session, user, request, target, reason)
        await _notify_decision(session, request, target, reason)
    elif target == "withdrawn":
        await queue.cancel_pending(session, queue.COMPARISON, request.id)
    elif target == "under_review" and request.status == "analysis_in_progress":
        await queue.cancel_pending(session, queue.COMPARISON, request.id)
        reason = reason or "Examen manuel, sans attendre l'analyse automatique."
    previous, request.status = request.status, target
    record(
        session,
        REQUEST_ENTITY,
        request.id,
        previous,
        target,
        "candidate" if owner else "staff",
        user.id,
        reason=reason,
        requires_human=target in DECISIONS,
    )
    return await _commit(session, settings, request)


async def restart_analysis(
    session: AsyncSession, settings: Settings, user: CurrentUser, request_id: uuid.UUID
) -> AnalysisAccepted:
    """Relance demandée par un responsable ; les lignes déjà décidées ne changent pas."""
    request = await get_accessible(session, user, request_id, lock=True, staff_only=True)
    if request.status not in REANALYSIS_FROM:
        raise _invalid_transition(request, "analysis_in_progress", STAFF_TRANSITIONS)
    missing = queue.missing_model(settings, queue.COMPARISON)
    if missing is not None:
        raise AppError(
            ErrorCode.CONFLICT,
            message="Analyse impossible pour l'instant : aucun modèle disponible. Le dossier reste "
            "en l'état.",
            details={"reason": missing, "current_status": request.status},
        )
    job_id = await _start_analysis(
        session, request, request.status, "staff", user.id, requested_by=user.id
    )
    await session.commit()
    return AnalysisAccepted(request_id=request.id, status=request.status, job_id=job_id)


# --- Lignes --------------------------------------------------------------------------------------


def _line_out(item: EquivalenceItem, names: dict[uuid.UUID, str]) -> LineOut:
    criteria = item.ai_criteria
    proposal = None
    if criteria is not None:
        proposal = Proposal(
            target_subject_id=item.ai_target_subject_id,
            target_subject_name=names.get(item.ai_target_subject_id),
            similarity=criteria["similarity"],
            score=item.ai_confidence,
            verdict=item.ai_verdict,
            scores=criteria["scores"],
            missing_criteria=criteria["missing"],
            warnings=criteria["warnings"],
            rationale=item.ai_rationale,
        )
    return LineOut(
        id=item.id,
        origin_subject=OriginSubject(
            name=item.origin_subject_label,
            hours=item.origin_hours,
            credits=item.origin_credits,
            grade=item.origin_grade,
            content=item.origin_content,
            competencies=item.origin_competencies,
        ),
        proposal=proposal,
        decision=item.decision,
        target_subject_id=item.final_target_subject_id,
        target_subject_name=names.get(item.final_target_subject_id),
        verdict=item.final_verdict,
        decided_credits=item.final_credits,
        decided_by=item.decided_by,
        comment=item.staff_comment,
    )


async def lines(
    session: AsyncSession, user: CurrentUser, request_id: uuid.UUID, params: PageParams
) -> Page[LineOut]:
    request = await get_accessible(session, user, request_id)
    if is_owner(user) and request.status not in DECISIONS:
        raise AppError(
            ErrorCode.FORBIDDEN,
            message="Le détail des lignes sera visible après la décision du responsable.",
            details={"reason": "decision_pending"},
        )
    items = await _items(session, request.id)
    page = items[params.offset : params.offset + params.limit]
    names = await subject_names(
        session, [i for x in page for i in (x.ai_target_subject_id, x.final_target_subject_id)]
    )
    return Page[LineOut].build([_line_out(i, names) for i in page], len(items), params)


async def decide_line(
    session: AsyncSession,
    user: CurrentUser,
    request_id: uuid.UUID,
    line_id: uuid.UUID,
    data: LineDecisionIn,
) -> LineOut:
    """Décision humaine sur une ligne (SA-3 : `proposed` → accepted / modified / rejected)."""
    request = await get_accessible(session, user, request_id, lock=True, staff_only=True)
    item = await session.scalar(
        select(EquivalenceItem)
        .where(EquivalenceItem.id == line_id, EquivalenceItem.equivalence_request_id == request.id)
        .with_for_update()
        .execution_options(populate_existing=True)
    )
    if item is None:
        raise AppError(ErrorCode.NOT_FOUND)
    if request.status != "under_review" or item.decision != "proposed":
        raise AppError(
            ErrorCode.INVALID_STATUS_TRANSITION,
            message="Cette ligne ne peut pas être décidée maintenant.",
            details={"current_status": request.status, "current_decision": item.decision},
        )
    if data.decision != "accepted" and data.comment is None:
        raise _invalid_field("comment", "required")
    if data.decision == "rejected":
        target_id, verdict, credits = None, "not_equivalent", None
    else:
        target_id, verdict, credits = await _granted(session, request, item, data)
    item.decision = data.decision
    item.final_target_subject_id = target_id
    item.final_verdict = verdict
    item.final_credits = credits
    item.staff_comment = data.comment
    item.decided_by = user.id
    item.decided_at = now_utc()
    record(
        session,
        LINE_ENTITY,
        item.id,
        "proposed",
        data.decision,
        "staff",
        user.id,
        reason=data.comment,
        requires_human=True,
        metadata={"equivalence_request_id": str(request.id)},
    )
    await session.commit()
    await session.refresh(item)
    names = await subject_names(session, [item.ai_target_subject_id, item.final_target_subject_id])
    return _line_out(item, names)


async def _granted(
    session: AsyncSession,
    request: EquivalenceRequest,
    item: EquivalenceItem,
    data: LineDecisionIn,
) -> tuple[uuid.UUID, str, Decimal]:
    """Matière, verdict et crédits accordés. Rien n'est supposé : ce qui manque est demandé."""
    target_id = data.target_subject_id
    credits = data.decided_credits
    official = {
        s.id: s
        for s in await official_subjects(
            session, request.target_curriculum_id, request.target_level
        )
    }
    if data.decision == "accepted":
        if item.ai_target_subject_id is None or item.ai_verdict not in ("equivalent", "partial"):
            raise _invalid_field(
                "decision",
                "nothing_to_accept",
                "Aucune équivalence n'est proposée pour cette ligne : utilisez « modified ».",
            )
        if target_id not in (None, item.ai_target_subject_id):
            raise _invalid_field("target_subject_id", "differs_from_proposal")
        target_id = item.ai_target_subject_id
        if credits is None and item.ai_verdict == "equivalent" and target_id in official:
            credits = official[target_id].credits
    if target_id is None:
        raise _invalid_field("target_subject_id", "required")
    if target_id not in official:
        raise _invalid_field("target_subject_id", "not_in_curriculum")
    if credits is None:
        raise _invalid_field("decided_credits", "required")
    maximum = official[target_id].credits
    if maximum is not None and credits > maximum:
        raise _invalid_field("decided_credits", "above_official_credits")
    used = await session.scalar(
        select(EquivalenceItem.id).where(
            EquivalenceItem.equivalence_request_id == request.id,
            EquivalenceItem.final_target_subject_id == target_id,
            EquivalenceItem.id != item.id,
        )
    )
    if used is not None:
        raise AppError(
            ErrorCode.CONFLICT,
            message="Cette matière du programme est déjà accordée sur une autre ligne.",
            details={"reason": "target_already_granted", "line_id": str(used)},
        )
    if maximum is None:  # rien à comparer : le responsable dit si l'équivalence est complète
        if data.verdict is None:
            raise _invalid_field(
                "verdict",
                "required",
                "Les crédits officiels de cette matière ne sont pas renseignés : précisez si "
                "l'équivalence est complète ou partielle.",
            )
        return target_id, data.verdict, credits
    verdict = "equivalent" if credits == maximum else "partial"
    if data.verdict not in (None, verdict):
        raise _invalid_field("verdict", "differs_from_credits")
    return target_id, verdict, credits


# --- Rapport -------------------------------------------------------------------------------------


async def report(session: AsyncSession, user: CurrentUser, request_id: uuid.UUID) -> ReportOut:
    """Rapport du dernier envoi ; le candidat n'y voit pas les propositions ligne à ligne.

    Analyse en échec ou abandonnée : rapport sans partie calculée, avec l'état et la décision.
    """
    request = await get_accessible(session, user, request_id)
    row = await session.scalar(
        select(EquivalenceReport)
        .join(EquivalenceRequest, EquivalenceRequest.id == EquivalenceReport.equivalence_request_id)
        .where(
            EquivalenceRequest.id == request.id,
            # Un rapport antérieur au dernier envoi décrit un dossier qui a changé depuis.
            EquivalenceReport.created_at >= EquivalenceRequest.submitted_at,
        )
        .order_by(EquivalenceReport.created_at.desc())
        .limit(1)
    )
    if row is None and request.status != "under_review" and request.status not in DECISIONS:
        raise AppError(
            ErrorCode.NOT_FOUND,
            message="Aucun rapport : l'analyse n'est pas terminée.",
            details={"reason": "report_not_ready"},
        )
    items = await _items(session, request.id)
    review: dict[str, Any] = {
        "request_id": request.id,
        "review_state": REVIEW_STATES.get(request.status, "to_review"),
        "decision_summary": _decision_summary(request, items),
        "decision_note": request.decision_note,
    }
    if row is None:
        return ReportOut(analysis_available=False, notice=NO_ANALYSIS_NOTICE, **review)
    content = row.content
    granted: set[str] = set()
    if request.status in ("approved", "partially_approved"):
        granted = {str(i.final_target_subject_id) for i in items if i.final_target_subject_id}
    reason_code = content.get("rate_reason")
    details = None
    if not is_owner(user):
        details = ReportDetails(
            llm_model=row.llm_model,
            embedding_model=row.embedding_model,
            prompt_version=row.prompt_version,
            total_credits=content["total_credits"],
            covered_credits=content["covered_credits"],
            settings=content["settings"],
        )
    return ReportOut(
        id=row.id,
        analysis_available=True,
        notice=REPORT_NOTICE,
        indicative_rate=row.indicative_rate,
        rate_reason_code=reason_code,
        rate_reason=RATE_REASONS.get(reason_code),
        missing_subjects=[s for s in content["missing_subjects"] if s["id"] not in granted],
        unassessed_subjects=[s for s in content["unassessed_subjects"] if s["id"] not in granted],
        details=details,
        created_at=row.created_at,
        **review,
    )


__all__ = [
    "create",
    "decide_line",
    "get",
    "get_subjects",
    "lines",
    "list_",
    "put_subjects",
    "report",
    "restart_analysis",
    "transition",
    "update_draft",
]
