"""Profil candidat déclaré (SA-74) : lecture et remplacement par le candidat ou l'agent.

Règles :
- un profil par compte candidat (1-1, `candidate_profile.user_id` unique) ; créé au premier
  `PUT` ;
- le `PUT` remplace les relevés **déclarés** (`source = declared`) ; ceux qui sont vérifiés
  par le staff ou extraits d'un document restent intacts (ils font foi) ;
- un profil enregistré par le candidat est `confirmed` ; l'agent (SA-76) l'enregistrera en
  `ai_draft` tant que le candidat n'a pas confirmé le récapitulatif.
"""

from __future__ import annotations

import uuid
from datetime import UTC, datetime
from decimal import Decimal

from sqlalchemy import delete, select
from sqlalchemy.ext.asyncio import AsyncSession
from sqlalchemy.orm import selectinload

from app.core.errors import AppError, ErrorCode
from app.core.security import CurrentUser, Role
from app.models import AcademicRecord, AcademicRecordSubject, CandidateProfile
from app.schemas.candidate_profile import (
    AcademicRecordOut,
    CandidateProfileIn,
    CandidateProfileOut,
    HigherDiploma,
)
from app.services.catalogue.programmes import fold

#: Intitulé enregistré devant le libellé du candidat : il porte le type du diplôme (pas de colonne
#: dédiée). Du plus élevé au moins élevé.
HIGHER_DIPLOMA_LABELS = {
    "licence": "Licence",
    "preparatory_cycle": "Cycle préparatoire",
    "other_higher_education": "Autre diplôme du supérieur",
}
#: Débuts reconnus, y compris sur un relevé vérifié ou extrait d'un document.
_DIPLOMA_PREFIXES = {
    "licence": ("licence",),
    "preparatory_cycle": ("cycle preparatoire", "prepa"),
    "other_higher_education": ("autre diplome du superieur",),
}


def _dec(value: Decimal | None) -> str | None:
    return None if value is None else format(value.normalize(), "f")


def ensure_candidate(user: CurrentUser) -> None:
    """Seul un compte candidat a un profil (le staff → 403)."""
    if Role.CANDIDATE not in user.roles:
        raise AppError(ErrorCode.FORBIDDEN)


async def load(
    session: AsyncSession, user_id: uuid.UUID, *, lock: bool = False
) -> CandidateProfile | None:
    """Profil du compte, avec ses relevés et leurs notes (ou None)."""
    stmt = (
        select(CandidateProfile)
        .where(CandidateProfile.user_id == user_id)
        .options(
            selectinload(CandidateProfile.academic_records).selectinload(AcademicRecord.subjects)
        )
        .execution_options(populate_existing=True)
    )
    if lock:
        stmt = stmt.with_for_update(of=CandidateProfile)
    return await session.scalar(stmt)


def higher_diploma(profile: CandidateProfile) -> HigherDiploma | None:
    """Diplôme du supérieur le plus élevé du dossier ; `none` si le candidat a répondu « aucun » ;
    None s'il n'est pas renseigné ou si son intitulé n'est pas reconnu."""
    records = sorted(
        (r for r in profile.academic_records if r.record_type == "other_diploma"),
        key=lambda r: (r.source == "declared", -r.year),
    )
    for kind, prefixes in _DIPLOMA_PREFIXES.items():
        for record in records:
            label = record.diploma_label or ""
            if fold(label).startswith(prefixes):
                return HigherDiploma(
                    diploma=kind,  # type: ignore[arg-type]
                    label=label.removeprefix(f"{HIGHER_DIPLOMA_LABELS[kind]} : "),
                    year=record.year,
                )
    # Champ renseigné sans relevé = « aucun » (un relevé exigerait une année).
    if not records and "higher_diploma" in (profile.field_sources or {}):
        return HigherDiploma(diploma="none")
    return None


def profile_out(profile: CandidateProfile) -> CandidateProfileOut:
    records = sorted(
        profile.academic_records, key=lambda r: (r.record_type != "bac", r.year, str(r.id))
    )
    return CandidateProfileOut(
        id=profile.id,
        user_id=profile.user_id,
        candidate_type=profile.candidate_type,  # type: ignore[arg-type]
        birth_date=profile.birth_date,
        city=profile.city,
        goals=profile.goals,
        interests=list(profile.interests or []),
        profile_status=profile.profile_status,  # type: ignore[arg-type]
        confirmed_at=profile.confirmed_at,
        academic_records=[
            AcademicRecordOut(
                id=r.id,
                record_type=r.record_type,  # type: ignore[arg-type]
                bac_section=r.bac_section,
                year=r.year,
                institution_name=r.institution_name,
                diploma_label=r.diploma_label,
                overall_average=_dec(r.overall_average),
                subject_grades={
                    s.subject_key or s.subject_label: _dec(s.grade) or ""
                    for s in r.subjects
                    if s.grade is not None
                },
                source=r.source,  # type: ignore[arg-type]
            )
            for r in records
        ],
        higher_diploma=higher_diploma(profile),
        updated_at=profile.updated_at,
    )


async def get_mine(session: AsyncSession, user: CurrentUser) -> CandidateProfileOut:
    ensure_candidate(user)
    profile = await load(session, user.id)
    if profile is None:
        raise AppError(ErrorCode.NOT_FOUND, details={"reason": "profile_missing"})
    return profile_out(profile)


async def replace_mine(
    session: AsyncSession,
    user: CurrentUser,
    data: CandidateProfileIn,
    *,
    confirmed: bool = True,
) -> CandidateProfileOut:
    """Crée ou remplace le profil déclaré du candidat (une transaction)."""
    ensure_candidate(user)
    now = datetime.now(UTC)
    profile = await load(session, user.id, lock=True)
    if profile is None:
        profile = CandidateProfile(user_id=user.id, candidate_type=data.candidate_type)
        session.add(profile)
        await session.flush()
    profile.candidate_type = data.candidate_type
    profile.birth_date = data.birth_date
    profile.city = data.city
    profile.goals = data.goals
    profile.interests = list(data.interests)
    source = "declared"
    profile.field_sources = {
        name: source
        for name in (
            "candidate_type",
            "birth_date",
            "city",
            "goals",
            "interests",
            "higher_diploma",
        )
        if getattr(data, name) not in (None, [])
    }
    if confirmed:
        profile.profile_status = "confirmed"
        profile.confirmed_at = now
    else:
        profile.profile_status = "ai_draft"
        profile.confirmed_at = None

    await session.execute(
        delete(AcademicRecord).where(
            AcademicRecord.candidate_profile_id == profile.id,
            AcademicRecord.source == "declared",
        )
    )
    if data.bac is not None:
        bac = AcademicRecord(
            candidate_profile_id=profile.id,
            record_type="bac",
            bac_section=data.bac.section,
            year=data.bac.year,
            diploma_label="Baccalauréat",
            overall_average=data.bac.average,
            source=source,
        )
        session.add(bac)
        await session.flush()
        for key, grade in data.bac.subject_grades.items():
            session.add(
                AcademicRecordSubject(
                    academic_record_id=bac.id, subject_label=key, subject_key=key, grade=grade
                )
            )
    for uy in data.university_years:
        session.add(
            AcademicRecord(
                candidate_profile_id=profile.id,
                record_type="university_year",
                year=uy.year,
                institution_name=uy.institution_name,
                diploma_label=uy.diploma_label,
                overall_average=uy.average,
                source=source,
            )
        )
    diploma = data.higher_diploma
    if diploma is not None and diploma.diploma != "none":
        session.add(
            AcademicRecord(
                candidate_profile_id=profile.id,
                record_type="other_diploma",
                year=diploma.year,
                diploma_label=f"{HIGHER_DIPLOMA_LABELS[diploma.diploma]} : {diploma.label}",
                source=source,
            )
        )
    profile.updated_at = now
    await session.commit()
    fresh = await load(session, user.id)
    assert fresh is not None
    return profile_out(fresh)
