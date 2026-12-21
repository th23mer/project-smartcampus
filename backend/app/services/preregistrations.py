"""Service des pré-inscriptions (SA-74 ; SA-3 P3, contrat SA-5 §5.6).

Tout est **déterministe** (règle n° 3 du projet) : dates de campagne, unicité, complétude,
transitions et permissions sont du code. L'agent (SA-76) appellera ces mêmes fonctions comme
outils, au nom du candidat, et n'écrira jamais sans confirmation explicite.

Périmètre SA-74 de la machine à états (décision du 15/12/2026) :

| De                       | Vers           | Qui                             |
|--------------------------|----------------|---------------------------------|
| (création)               | draft          | système (demande du candidat)   |
| draft, incomplete        | submitted      | candidat                        |
| submitted                | under_review   | système : dossier complet       |
| submitted                | incomplete     | système : liste des manques     |
| under_review             | incomplete     | responsable IIT/ISB, motif      |
| under_review             | rejected       | responsable IIT/ISB, motif, HITL|
| tout état non final      | withdrawn      | candidat                        |

Les transitions suivantes (interview_stage, decision_pending, admitted, waitlisted, enrolled,
abandoned) arrivent avec l'entretien et la décision (SA-77, SA-80, sprint 3).

« Campagne ouverte » (décision du 15/12/2026) : la formation a une condition d'admission
**publiée et valide** pour l'année universitaire visée. Pas de table de campagne.
"""

from __future__ import annotations

import uuid
from dataclasses import dataclass
from datetime import UTC, date, datetime
from typing import Any

from sqlalchemy import and_, func, or_, select, update
from sqlalchemy.exc import IntegrityError
from sqlalchemy.ext.asyncio import AsyncSession

from app.core.config import Settings
from app.core.errors import AppError, ErrorCode
from app.core.pagination import Page, PageParams
from app.core.security import CurrentUser, Role
from app.models import (
    AcademicRecord,
    AdmissionCondition,
    CandidateAttachment,
    CandidateProfile,
    Consent,
    Institution,
    Interview,
    McqAttempt,
    Preregistration,
    Programme,
    Recommendation,
    RecommendationItem,
    StatusHistory,
    UserAccount,
)
from app.schemas.admission import BacProfile, EligibilityResult
from app.schemas.preregistrations import (
    Completeness,
    Consents,
    MissingItem,
    PreregistrationCreate,
    PreregistrationOut,
    PreregistrationPatch,
    ProgrammeSummary,
    TransitionOut,
)
from app.services import candidate_profile as profiles
from app.services.catalogue.admission import _spec_scope, check_eligibility
from app.services.catalogue.publication import (
    LEAD_ROLES,
    academic_year_required,
    ensure_official_programme,
    lead_institution_ids,
    official_academic_years,
    today_tunis,
)

ENTITY = "preregistration"
FINAL_STATUSES = frozenset({"enrolled", "rejected", "withdrawn", "abandoned"})
EDITABLE_STATUSES = frozenset({"draft", "incomplete"})
#: Statuts visibles du responsable entretiens (SA-5 : `interview_stage` ou au-delà).
INTERVIEW_LEAD_STATUSES = (
    "interview_stage",
    "decision_pending",
    "waitlisted",
    "admitted",
    "enrolled",
)
#: Transitions SA-74 : cible → (statuts de départ, qui).
CANDIDATE_TRANSITIONS: dict[str, frozenset[str]] = {
    "submitted": EDITABLE_STATUSES,
    "withdrawn": frozenset(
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
STAFF_TRANSITIONS: dict[str, frozenset[str]] = {
    "incomplete": frozenset({"under_review"}),
    "rejected": frozenset({"under_review"}),
}
#: Statuts « ouverts » annulés par le code quand le candidat se retire (SA-3 P3 n° 16).
OPEN_QCM = ("generated", "assigned", "in_progress")
OPEN_INTERVIEW = ("awaiting_scheduling", "scheduled", "complement_requested")
APPLICANT_CATEGORY = {"new_bachelor": "new_bachelor", "transfer": "transfer_student"}
#: Pièces d'une pré-inscription : `attachment_type` → libellé montré au candidat.
DOCUMENT_LABELS = {
    "bac_transcript": "Relevé de notes du bac",
    "diploma": "Diplôme du bac",
    "grade_transcript": "Relevés de notes des études supérieures",
}
SOURCE_RANK = {"staff_verified": 0, "extracted_from_document": 1, "declared": 2}


def now_utc() -> datetime:
    return datetime.now(UTC)


@dataclass(frozen=True)
class Actor:
    """Auteur d'une action : le candidat lui-même (`candidate`) ou l'agent en son nom
    (`ai_agent`, SA-76) ; `channel` est inscrit au journal des consentements."""

    actor_type: str = "candidate"
    channel: str = "web_form"


CANDIDATE_ACTOR = Actor()


# --- Accès et lecture ---------------------------------------------------------------------------


def _is_lead(user: CurrentUser) -> bool:
    return bool(user.roles & LEAD_ROLES)


async def _profile_id(session: AsyncSession, user: CurrentUser) -> uuid.UUID | None:
    return await session.scalar(
        select(CandidateProfile.id).where(CandidateProfile.user_id == user.id)
    )


async def _staff_filter(session: AsyncSession, user: CurrentUser) -> Any:
    """Filtre SQL du périmètre staff (SA-5 §1.3 règle S). Les brouillons restent privés."""
    parts = []
    if _is_lead(user):
        scope = await lead_institution_ids(session, user)
        parts.append(and_(Programme.institution_id.in_(scope), Preregistration.status != "draft"))
    if user.has_any_role(Role.INTERVIEW_LEAD):
        parts.append(Preregistration.status.in_(INTERVIEW_LEAD_STATUSES))
    if user.has_any_role(Role.DIRECTION):
        parts.append(Preregistration.status != "draft")
    if not parts:
        return None
    return or_(*parts)


async def _get_accessible(
    session: AsyncSession,
    user: CurrentUser,
    preregistration_id: uuid.UUID,
    *,
    lock: bool = False,
    detail: bool = True,
) -> Preregistration:
    """Pré-inscription visible de l'appelant ; 404 si absente ou hors périmètre."""
    stmt = (
        select(Preregistration)
        .join(Programme, Programme.id == Preregistration.programme_id)
        .where(Preregistration.id == preregistration_id)
    )
    if Role.CANDIDATE in user.roles and not user.is_staff:
        stmt = stmt.join(
            CandidateProfile, CandidateProfile.id == Preregistration.candidate_profile_id
        ).where(CandidateProfile.user_id == user.id)
    else:
        # SA-5 §4 : la direction ne lit que les listes (pas la fiche), l'admin rien.
        if detail and not (_is_lead(user) or user.has_any_role(Role.INTERVIEW_LEAD)):
            raise AppError(ErrorCode.FORBIDDEN)
        where = await _staff_filter(session, user)
        if where is None:
            raise AppError(ErrorCode.FORBIDDEN)
        stmt = stmt.where(where)
    if lock:
        stmt = stmt.with_for_update(of=Preregistration)
    row = await session.scalar(stmt.execution_options(populate_existing=True))
    if row is None:
        raise AppError(ErrorCode.NOT_FOUND)
    return row


async def _programme_summary(session: AsyncSession, programme_id: uuid.UUID) -> ProgrammeSummary:
    row = (
        await session.execute(
            select(Programme, Institution.code)
            .join(Institution, Institution.id == Programme.institution_id)
            .where(Programme.id == programme_id)
        )
    ).one()
    prog, inst_code = row
    return ProgrammeSummary(
        id=prog.id,
        code=prog.code,
        name=prog.name_fr,
        institution=inst_code,
        level=prog.programme_type,
    )


async def _latest_consent(
    session: AsyncSession, user_id: uuid.UUID, consent_type: str
) -> bool | None:
    return await session.scalar(
        select(Consent.granted)
        .where(Consent.user_id == user_id, Consent.consent_type == consent_type)
        .order_by(Consent.recorded_at.desc(), Consent.created_at.desc())
        .limit(1)
    )


async def owner_user_id(session: AsyncSession, prereg: Preregistration) -> uuid.UUID:
    return await session.scalar(  # type: ignore[return-value]
        select(CandidateProfile.user_id).where(CandidateProfile.id == prereg.candidate_profile_id)
    )


def _transition_out(h: StatusHistory) -> TransitionOut:
    return TransitionOut(
        from_status=h.from_status,
        to_status=h.to_status,
        actor_type=h.actor_type,  # type: ignore[arg-type]
        actor_id=h.actor_user_id,
        reason=h.reason,
        requires_human=h.requires_human,
        metadata=dict(h.metadata_ or {}),
        occurred_at=h.changed_at,
    )


async def _last_transition(session: AsyncSession, prereg_id: uuid.UUID) -> TransitionOut | None:
    h = await session.scalar(
        select(StatusHistory)
        .where(StatusHistory.entity_type == ENTITY, StatusHistory.entity_id == prereg_id)
        .order_by(StatusHistory.changed_at.desc(), StatusHistory.created_at.desc())
        .limit(1)
    )
    return _transition_out(h) if h else None


# --- Règles déterministes -----------------------------------------------------------------------


def _best(records: list[AcademicRecord], record_type: str) -> list[AcademicRecord]:
    """Relevés d'un type, le plus fiable d'abord (vérifié > extrait > déclaré), puis récent."""
    rows = [r for r in records if r.record_type == record_type]
    return sorted(rows, key=lambda r: (SOURCE_RANK.get(r.source, 9), -r.year))


def bac_profile(profile: CandidateProfile, entry_level: int) -> BacProfile:
    """Profil scolaire pour `check_eligibility` (même outil que le catalogue, SA-21)."""
    records = list(profile.academic_records)
    bacs = _best(records, "bac")
    years = _best(records, "university_year")
    bac = bacs[0] if bacs else None
    diploma = profiles.higher_diploma(profile)
    return BacProfile(
        applicant_category=APPLICANT_CATEGORY.get(profile.candidate_type, "new_bachelor"),  # type: ignore[arg-type]
        entry_level=entry_level,
        bac_section=bac.bac_section if bac else None,
        bac_average=bac.overall_average if bac else None,
        subject_grades={
            s.subject_key: s.grade
            for s in (bac.subjects if bac else [])
            if s.subject_key and s.grade is not None
        },
        highest_diploma=diploma.diploma if diploma and diploma.diploma != "none" else None,  # type: ignore[arg-type]
        # Une même année peut être déclarée puis vérifiée : elle ne compte qu'une fois.
        validated_years=len({r.year for r in years}) if years else None,
        last_year_average=max(years, key=lambda r: r.year).overall_average if years else None,
    )


def required_documents(profile: CandidateProfile | None) -> list[str]:
    """Pièces exigées : relevé et diplôme du bac, plus les relevés du supérieur s'il y en a."""
    required = ["bac_transcript", "diploma"]
    if profile is not None and (
        profile.candidate_type == "transfer"
        or any(
            r.record_type in ("university_year", "other_diploma") for r in profile.academic_records
        )
    ):
        required.append("grade_transcript")
    return required


async def deposited_documents(session: AsyncSession, profile_id: uuid.UUID) -> set[str]:
    """Types de pièces déposés par le candidat (une pièce refusée ou supprimée ne compte pas).

    Les pièces appartiennent au candidat : elles servent à toutes ses pré-inscriptions.
    """
    rows = await session.scalars(
        select(CandidateAttachment.attachment_type)
        .where(
            CandidateAttachment.candidate_profile_id == profile_id,
            CandidateAttachment.attachment_type.in_(DOCUMENT_LABELS),
            CandidateAttachment.review_status != "rejected",
            CandidateAttachment.deleted_at.is_(None),
        )
        .distinct()
    )
    return set(rows)


def completeness(
    profile: CandidateProfile | None, data_processing: bool | None, deposited: set[str]
) -> Completeness:
    """Contrôle de complétude (SA-3 P3 n° 5) : profil, bac, études, pièces, consentement.

    Le code vérifie que chaque pièce est présente ; son contenu est lu par le responsable.
    """
    missing: list[MissingItem] = []
    if profile is None:
        missing.append(MissingItem(field="profile", message="Profil candidat non renseigné."))
    else:
        if profile.birth_date is None:
            missing.append(
                MissingItem(field="profile.birth_date", message="Date de naissance manquante.")
            )
        bacs = _best(list(profile.academic_records), "bac")
        if not bacs:
            missing.append(
                MissingItem(
                    field="profile.bac",
                    message="Baccalauréat manquant (série, année et moyenne).",
                )
            )
        elif bacs[0].overall_average is None:
            missing.append(
                MissingItem(field="profile.bac.average", message="Moyenne du bac manquante.")
            )
        if profile.candidate_type == "transfer" and not _best(
            list(profile.academic_records), "university_year"
        ):
            missing.append(
                MissingItem(
                    field="profile.university_years",
                    message="Au moins une année d'études supérieures est attendue (transfert).",
                )
            )
    missing.extend(
        MissingItem(field=f"documents.{kind}", message=f"{DOCUMENT_LABELS[kind]} à déposer (PDF).")
        for kind in required_documents(profile)
        if kind not in deposited
    )
    if not data_processing:
        missing.append(
            MissingItem(
                field="consents.data_processing",
                message="Consentement au traitement des données manquant.",
            )
        )
    return Completeness(complete=not missing, missing=missing)


async def ensure_campaign_open(
    session: AsyncSession,
    programme_id: uuid.UUID,
    speciality_id: uuid.UUID | None,
    academic_year: str | None,
    as_of: date,
) -> str:
    """Formation officielle + année demandée + condition publiée pour cette année.

    - formation ou spécialité non publiée → 404 NOT_FOUND ;
    - année absente → 422 ACADEMIC_YEAR_REQUIRED (`available_academic_years`, D-J) ;
    - aucune condition publiée pour l'année → 409 CAMPAIGN_CLOSED.
    """
    await ensure_official_programme(session, programme_id, as_of, speciality_id)
    available = await official_academic_years(
        session,
        AdmissionCondition,
        as_of,
        AdmissionCondition.programme_id == programme_id,
        _spec_scope(speciality_id),
    )
    if not academic_year:
        raise academic_year_required(available)
    if academic_year not in available:
        raise AppError(
            ErrorCode.CAMPAIGN_CLOSED,
            details={"academic_year": academic_year, "available_academic_years": available},
        )
    return academic_year


async def _check_recommendation_item(
    session: AsyncSession,
    profile_id: uuid.UUID,
    item_id: uuid.UUID,
    programme_id: uuid.UUID,
) -> None:
    """Le parcours choisi doit appartenir à une recommandation du candidat, même formation."""
    prog = await session.scalar(
        select(RecommendationItem.programme_id)
        .join(Recommendation, Recommendation.id == RecommendationItem.recommendation_id)
        .where(
            RecommendationItem.id == item_id,
            Recommendation.candidate_profile_id == profile_id,
        )
    )
    if prog is None or prog != programme_id:
        raise AppError(
            ErrorCode.VALIDATION_ERROR,
            details=[
                {
                    "field": "recommendation_item_id",
                    "issue": "not_found" if prog is None else "programme_mismatch",
                    "location": "body",
                }
            ],
        )


async def _active_duplicate(
    session: AsyncSession,
    profile_id: uuid.UUID,
    programme_id: uuid.UUID,
    academic_year: str,
    exclude: uuid.UUID | None = None,
) -> uuid.UUID | None:
    stmt = select(Preregistration.id).where(
        Preregistration.candidate_profile_id == profile_id,
        Preregistration.programme_id == programme_id,
        Preregistration.academic_year == academic_year,
        Preregistration.status.not_in(("withdrawn", "abandoned", "rejected")),
    )
    if exclude is not None:
        stmt = stmt.where(Preregistration.id != exclude)
    return await session.scalar(stmt.limit(1))


def _duplicate(existing: uuid.UUID | None) -> AppError:
    return AppError(
        ErrorCode.DUPLICATE_PREREGISTRATION,
        details={"existing_preregistration_id": str(existing) if existing else None},
    )


def _history(
    session: AsyncSession,
    prereg: Preregistration,
    from_status: str | None,
    to_status: str,
    actor_type: str,
    actor_user_id: uuid.UUID | None,
    *,
    reason: str | None = None,
    requires_human: bool = False,
    metadata: dict[str, Any] | None = None,
) -> None:
    session.add(
        StatusHistory(
            entity_type=ENTITY,
            entity_id=prereg.id,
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


# --- Sorties ------------------------------------------------------------------------------------


async def to_out(
    session: AsyncSession, prereg: Preregistration, *, detail: bool = True
) -> PreregistrationOut:
    owner = await owner_user_id(session, prereg)
    contact = await _latest_consent(session, owner, "contact_by_email")
    eligibility: EligibilityResult | None = None
    check: Completeness | None = None
    if detail:
        profile = await profiles.load(session, owner)
        if profile is not None:
            try:
                eligibility = await check_eligibility(
                    session,
                    prereg.programme_id,
                    prereg.academic_year,
                    today_tunis(),
                    bac_profile(profile, prereg.entry_level),
                    speciality_id=prereg.speciality_id,
                )
            except AppError:
                eligibility = None  # formation retirée du catalogue : rien d'officiel
        if prereg.status in EDITABLE_STATUSES:
            check = completeness(
                profile,
                await _latest_consent(session, owner, "data_processing"),
                await deposited_documents(session, prereg.candidate_profile_id),
            )
    return PreregistrationOut(
        id=prereg.id,
        candidate_id=prereg.candidate_profile_id,
        programme=await _programme_summary(session, prereg.programme_id),
        speciality_id=prereg.speciality_id,
        academic_year=prereg.academic_year,
        entry_level=prereg.entry_level,
        status=prereg.status,  # type: ignore[arg-type]
        recommendation_item_id=prereg.recommendation_item_id,
        consents=Consents(data_processing=True, contact_by_email=contact),
        eligibility=eligibility,
        completeness=check,
        decision_note=prereg.decision_note,
        submitted_at=prereg.submitted_at,
        created_at=prereg.created_at,
        updated_at=prereg.updated_at,
        last_transition=await _last_transition(session, prereg.id) if detail else None,
    )


# --- Cas d'usage ----------------------------------------------------------------------------------


async def create(
    session: AsyncSession,
    settings: Settings,
    user: CurrentUser,
    data: PreregistrationCreate,
    actor: Actor = CANDIDATE_ACTOR,
) -> PreregistrationOut:
    """Crée un brouillon pré-rempli depuis le profil (SA-3 P3 n° 3, `create_preregistration`)."""
    profiles.ensure_candidate(user)
    if not data.consents.data_processing:
        raise AppError(
            ErrorCode.CONSENT_REQUIRED,
            details={"consent_type": "data_processing"},
        )
    profile_id = await _profile_id(session, user)
    if profile_id is None:
        raise AppError(
            ErrorCode.CONFLICT,
            message="Complétez d'abord votre profil candidat.",
            details={"reason": "profile_required", "hint": "PUT /candidates/me/profile"},
        )
    academic_year = await ensure_campaign_open(
        session, data.programme_id, data.speciality_id, data.academic_year, today_tunis()
    )
    if data.recommendation_item_id is not None:
        await _check_recommendation_item(
            session, profile_id, data.recommendation_item_id, data.programme_id
        )
    existing = await _active_duplicate(session, profile_id, data.programme_id, academic_year)
    if existing is not None:
        raise _duplicate(existing)

    consent = Consent(
        user_id=user.id,
        consent_type="data_processing",
        granted=True,
        policy_version=settings.consent_policy_version,
        channel=actor.channel,
        recorded_at=now_utc(),
    )
    session.add(consent)
    if data.consents.contact_by_email is not None:
        session.add(
            Consent(
                user_id=user.id,
                consent_type="contact_by_email",
                granted=data.consents.contact_by_email,
                policy_version=settings.consent_policy_version,
                channel=actor.channel,
                recorded_at=now_utc(),
            )
        )
    await session.flush()
    prereg = Preregistration(
        candidate_profile_id=profile_id,
        programme_id=data.programme_id,
        speciality_id=data.speciality_id,
        academic_year=academic_year,
        entry_level=data.entry_level,
        status="draft",
        recommendation_item_id=data.recommendation_item_id,
        consent_id=consent.id,
    )
    session.add(prereg)
    try:
        await session.flush()
    except IntegrityError as exc:  # course : deux créations simultanées
        await session.rollback()
        raise _duplicate(None) from exc
    _history(
        session,
        prereg,
        None,
        "draft",
        "system",
        user.id,
        metadata={"rule": "create_preregistration", "requested_by": actor.actor_type},
    )
    await session.commit()
    await session.refresh(prereg)
    return await to_out(session, prereg)


async def list_(
    session: AsyncSession,
    user: CurrentUser,
    params: PageParams,
    status: str | None = None,
    programme_id: uuid.UUID | None = None,
    academic_year: str | None = None,
) -> Page[PreregistrationOut]:
    where: list[Any] = []
    stmt = select(Preregistration).join(Programme, Programme.id == Preregistration.programme_id)
    if Role.CANDIDATE in user.roles and not user.is_staff:
        stmt = stmt.join(
            CandidateProfile, CandidateProfile.id == Preregistration.candidate_profile_id
        )
        where.append(CandidateProfile.user_id == user.id)
    else:
        scope = await _staff_filter(session, user)
        if scope is None:
            raise AppError(ErrorCode.FORBIDDEN)
        where.append(scope)
    if status:
        where.append(Preregistration.status == status)
    if programme_id:
        where.append(Preregistration.programme_id == programme_id)
    if academic_year:
        where.append(Preregistration.academic_year == academic_year)
    total = await session.scalar(select(func.count()).select_from(stmt.where(*where).subquery()))
    rows = await session.scalars(
        stmt.where(*where)
        .order_by(Preregistration.created_at.desc(), Preregistration.id)
        .offset(params.offset)
        .limit(params.limit)
    )
    items = [await to_out(session, r, detail=False) for r in rows]
    return Page[PreregistrationOut].build(items, total or 0, params)


async def get(
    session: AsyncSession, user: CurrentUser, preregistration_id: uuid.UUID
) -> PreregistrationOut:
    return await to_out(session, await _get_accessible(session, user, preregistration_id))


async def update_draft(
    session: AsyncSession,
    settings: Settings,
    user: CurrentUser,
    preregistration_id: uuid.UUID,
    data: PreregistrationPatch,
    actor: Actor = CANDIDATE_ACTOR,
) -> PreregistrationOut:
    """Modifie un brouillon ou un dossier incomplet (SA-5 : sinon 409)."""
    profiles.ensure_candidate(user)
    prereg = await _get_accessible(session, user, preregistration_id, lock=True)
    if prereg.status not in EDITABLE_STATUSES:
        raise AppError(
            ErrorCode.INVALID_STATUS_TRANSITION,
            message="Ce dossier ne peut plus être modifié.",
            details={"current_status": prereg.status, "editable_in": sorted(EDITABLE_STATUSES)},
        )
    fields = data.model_fields_set
    speciality_id = data.speciality_id if "speciality_id" in fields else prereg.speciality_id
    academic_year = (
        data.academic_year
        if "academic_year" in fields and data.academic_year
        else prereg.academic_year
    )
    if {"speciality_id", "academic_year"} & fields:
        await ensure_campaign_open(
            session, prereg.programme_id, speciality_id, academic_year, today_tunis()
        )
        existing = await _active_duplicate(
            session,
            prereg.candidate_profile_id,
            prereg.programme_id,
            academic_year,
            exclude=prereg.id,
        )
        if existing is not None:
            raise _duplicate(existing)
    if "recommendation_item_id" in fields and data.recommendation_item_id is not None:
        await _check_recommendation_item(
            session, prereg.candidate_profile_id, data.recommendation_item_id, prereg.programme_id
        )
    prereg.speciality_id = speciality_id
    prereg.academic_year = academic_year
    if data.entry_level is not None:
        prereg.entry_level = data.entry_level
    if "recommendation_item_id" in fields:
        prereg.recommendation_item_id = data.recommendation_item_id
    if data.consents is not None:
        session.add(
            Consent(
                user_id=user.id,
                consent_type="contact_by_email",
                granted=data.consents.contact_by_email,
                policy_version=settings.consent_policy_version,
                channel=actor.channel,
                recorded_at=now_utc(),
            )
        )
    prereg.updated_at = now_utc()
    try:
        await session.commit()
    except IntegrityError as exc:
        await session.rollback()
        raise _duplicate(None) from exc
    await session.refresh(prereg)
    return await to_out(session, prereg)


def _invalid(prereg: Preregistration, target: str, allowed: list[str]) -> AppError:
    return AppError(
        ErrorCode.INVALID_STATUS_TRANSITION,
        details={
            "current_status": prereg.status,
            "target_status": target,
            "allowed": allowed,
        },
    )


def _allowed_targets(prereg: Preregistration, table: dict[str, frozenset[str]]) -> list[str]:
    return sorted(t for t, sources in table.items() if prereg.status in sources)


async def _submit(
    session: AsyncSession, settings: Settings, user: CurrentUser, prereg: Preregistration
) -> None:
    account = await session.get(UserAccount, user.id)
    if account is None:
        raise AppError(ErrorCode.UNAUTHENTICATED, details={"reason": "unknown_user"})
    if settings.preregistration_requires_verified_email and account.email_verified_at is None:
        raise AppError(ErrorCode.ACCOUNT_NOT_VERIFIED)
    # La campagne peut avoir fermé depuis le brouillon : le dossier reste en brouillon.
    await ensure_campaign_open(
        session, prereg.programme_id, prereg.speciality_id, prereg.academic_year, today_tunis()
    )
    previous = prereg.status
    prereg.status = "submitted"
    prereg.submitted_at = now_utc()
    _history(session, prereg, previous, "submitted", "candidate", user.id)

    profile = await profiles.load(session, user.id)
    check = completeness(
        profile,
        await _latest_consent(session, user.id, "data_processing"),
        await deposited_documents(session, prereg.candidate_profile_id),
    )
    if check.complete:
        prereg.status = "under_review"
        _history(
            session,
            prereg,
            "submitted",
            "under_review",
            "system",
            None,
            metadata={"rule": "completeness_check", "complete": True},
        )
    else:
        prereg.status = "incomplete"
        _history(
            session,
            prereg,
            "submitted",
            "incomplete",
            "system",
            None,
            reason="Éléments manquants : " + " ; ".join(m.message for m in check.missing),
            metadata={
                "rule": "completeness_check",
                "complete": False,
                "missing": [m.model_dump() for m in check.missing],
            },
        )


async def _withdraw(session: AsyncSession, user: CurrentUser, prereg: Preregistration) -> None:
    """Retrait par le candidat ; QCM, rendez-vous et entretien ouverts annulés par le code."""
    previous = prereg.status
    prereg.status = "withdrawn"
    _history(session, prereg, previous, "withdrawn", "candidate", user.id)
    now = now_utc()
    # Rendez-vous : annulés et créneaux libérés par le service des rendez-vous (SA-75).
    from app.services import appointments

    await appointments.release_for_preregistration(session, prereg.id)
    cascades = (
        (McqAttempt, "mcq_attempt", OPEN_QCM, {}),
        (Interview, "interview", OPEN_INTERVIEW, {}),
    )
    for model, entity, open_statuses, extra in cascades:
        rows = (
            await session.execute(
                update(model)
                .where(model.preregistration_id == prereg.id, model.status.in_(open_statuses))
                .values(status="cancelled", **extra)
                .returning(model.id, model.status)
            )
        ).all()
        for row_id, _ in rows:
            session.add(
                StatusHistory(
                    entity_type=entity,
                    entity_id=row_id,
                    from_status=None,
                    to_status="cancelled",
                    actor_type="system",
                    reason="Pré-inscription retirée par le candidat.",
                    metadata_={
                        "rule": "preregistration_withdrawn",
                        "preregistration_id": str(prereg.id),
                    },
                    changed_at=now,
                )
            )


async def transition(
    session: AsyncSession,
    settings: Settings,
    user: CurrentUser,
    preregistration_id: uuid.UUID,
    target: str,
    reason: str | None,
) -> PreregistrationOut:
    """Applique une transition SA-74 ; 409 INVALID_STATUS_TRANSITION sinon (avec `allowed`)."""
    prereg = await _get_accessible(session, user, preregistration_id, lock=True)
    is_owner = Role.CANDIDATE in user.roles and not user.is_staff
    if is_owner:
        table = CANDIDATE_TRANSITIONS
    elif _is_lead(user):
        table = STAFF_TRANSITIONS
    else:
        table = {}
    if target not in table:
        other = STAFF_TRANSITIONS if is_owner else CANDIDATE_TRANSITIONS
        if target in other:
            raise AppError(ErrorCode.FORBIDDEN, details={"target_status": target})
        raise _invalid(prereg, target, _allowed_targets(prereg, table))
    if prereg.status not in table[target]:
        raise _invalid(prereg, target, _allowed_targets(prereg, table))

    if target == "submitted":
        await _submit(session, settings, user, prereg)
    elif target == "withdrawn":
        await _withdraw(session, user, prereg)
    else:  # décisions staff : motif obligatoire (SA-3 P3 n° 6 et 8)
        if not reason or not reason.strip():
            raise AppError(
                ErrorCode.VALIDATION_ERROR,
                details=[{"field": "reason", "issue": "required", "location": "body"}],
            )
        previous = prereg.status
        prereg.status = target
        human = target == "rejected"
        if human:
            prereg.decided_by = user.id
            prereg.decided_at = now_utc()
            prereg.decision_note = reason.strip()
        _history(
            session,
            prereg,
            previous,
            target,
            "staff",
            user.id,
            reason=reason.strip(),
            requires_human=human,
        )
    prereg.updated_at = now_utc()
    await session.commit()
    await session.refresh(prereg)
    return await to_out(session, prereg)


async def history(
    session: AsyncSession,
    user: CurrentUser,
    preregistration_id: uuid.UUID,
    params: PageParams,
) -> Page[TransitionOut]:
    prereg = await _get_accessible(session, user, preregistration_id)
    where = (StatusHistory.entity_type == ENTITY, StatusHistory.entity_id == prereg.id)
    total = await session.scalar(select(func.count(StatusHistory.id)).where(*where))
    rows = await session.scalars(
        select(StatusHistory)
        .where(*where)
        .order_by(StatusHistory.changed_at, StatusHistory.created_at)
        .offset(params.offset)
        .limit(params.limit)
    )
    return Page[TransitionOut].build([_transition_out(h) for h in rows], total or 0, params)


async def eligibility(
    session: AsyncSession, user: CurrentUser, preregistration_id: uuid.UUID
) -> EligibilityResult:
    """Éligibilité indicative (code, conditions publiées) ; jamais un refus (SA-3 D7)."""
    prereg = await _get_accessible(session, user, preregistration_id)
    profile = await profiles.load(session, await owner_user_id(session, prereg))
    if profile is None:
        raise AppError(ErrorCode.NOT_FOUND, details={"reason": "profile_missing"})
    return await check_eligibility(
        session,
        prereg.programme_id,
        prereg.academic_year,
        today_tunis(),
        bac_profile(profile, prereg.entry_level),
        speciality_id=prereg.speciality_id,
    )


async def visibility(session: AsyncSession, user: CurrentUser) -> Any:
    """Filtre SQL des dossiers visibles (requête jointe à `Programme` et `CandidateProfile`) : les
    siens pour un candidat, son périmètre pour le staff ; 403 sinon. Pour les tests (SA-79)."""
    if Role.CANDIDATE in user.roles and not user.is_staff:
        return CandidateProfile.user_id == user.id
    scope = await _staff_filter(session, user)
    if scope is None:
        raise AppError(ErrorCode.FORBIDDEN)
    return scope


async def get_accessible(
    session: AsyncSession,
    user: CurrentUser,
    preregistration_id: uuid.UUID,
    *,
    lock: bool = False,
) -> Preregistration:
    """Dossier visible de l'appelant (404 sinon) ; pour les rendez-vous (SA-75) et l'agent."""
    return await _get_accessible(session, user, preregistration_id, lock=lock)
