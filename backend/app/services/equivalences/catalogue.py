"""Programme officiel d'une demande : cursus publié et matières des années antérieures (SA-71)."""

from __future__ import annotations

import uuid
from collections.abc import Sequence
from datetime import date

from sqlalchemy import or_, select
from sqlalchemy.ext.asyncio import AsyncSession

from app.core.errors import AppError, ErrorCode
from app.models import Curriculum, CurriculumSubject, Subject
from app.services.catalogue.publication import (
    ensure_official_programme,
    official_filter,
    today_tunis,
)
from app.services.equivalences.comparison import SubjectFacts


async def official_curriculum(
    session: AsyncSession,
    programme_id: uuid.UUID,
    speciality_id: uuid.UUID | None,
    as_of: date,
) -> Curriculum:
    """Cursus publié et valide : celui de la spécialité demandée, sinon le tronc commun.

    Seuls les programmes d'ingénieur sont comparés (SA-71).
    """
    programme = await ensure_official_programme(session, programme_id, as_of, speciality_id)
    if programme.programme_type != "engineering":
        raise AppError(
            ErrorCode.VALIDATION_ERROR,
            message="Les équivalences concernent seulement les formations d'ingénieur.",
            details=[
                {"field": "target_programme_id", "issue": "not_engineering", "location": "body"}
            ],
        )
    scope = Curriculum.speciality_id.is_(None)
    if speciality_id is not None:
        scope = or_(scope, Curriculum.speciality_id == speciality_id)
    curriculum = await session.scalar(
        select(Curriculum)
        .where(Curriculum.programme_id == programme_id, scope, official_filter(Curriculum, as_of))
        .order_by(Curriculum.speciality_id.is_(None))
        .limit(1)
    )
    if curriculum is None:
        raise AppError(
            ErrorCode.NOT_FOUND,
            message="Aucun programme d'études publié pour cette formation.",
            details={"reason": "no_published_curriculum", "programme_id": str(programme_id)},
        )
    return curriculum


async def official_subjects(
    session: AsyncSession, curriculum_id: uuid.UUID, target_level: int
) -> list[SubjectFacts]:
    """Matières des années qui précèdent l'année visée (2 semestres par an).

    Pour le cursus d'une spécialité, le tronc commun publié de la formation s'y ajoute ; une
    matière présente dans les deux garde les valeurs de la spécialité.
    """
    curriculum = await session.get_one(Curriculum, curriculum_id)
    scope = Curriculum.id == curriculum_id
    if curriculum.speciality_id is not None:
        scope |= (
            (Curriculum.programme_id == curriculum.programme_id)
            & Curriculum.speciality_id.is_(None)
            & official_filter(Curriculum, today_tunis())
        )
    found = await session.execute(
        select(CurriculumSubject, Subject)
        .join(Subject, Subject.id == CurriculumSubject.subject_id)
        .join(Curriculum, Curriculum.id == CurriculumSubject.curriculum_id)
        .where(scope)
        .order_by(
            Curriculum.speciality_id.is_(None),
            CurriculumSubject.semester,
            Subject.name_fr,
            Subject.id,
        )
    )
    unique: dict[uuid.UUID, tuple[CurriculumSubject, Subject]] = {}
    for line, subject in found:
        unique.setdefault(subject.id, (line, subject))
    rows = sorted(
        (r for r in unique.values() if r[0].semester <= 2 * (target_level - 1)),
        key=lambda r: r[0].semester,
    )
    return [
        SubjectFacts(
            id=subject.id,
            name=subject.name_fr,
            content=subject.description_fr,
            competencies=subject.learning_outcomes_fr,
            # 0 = non renseigné dans le catalogue : jamais comparé comme une vraie valeur.
            credits=line.ects_credits or None,
            hours=line.hours_total or None,
            semester=line.semester,
            is_elective=line.is_elective,
        )
        for line, subject in rows
    ]


async def subject_names(
    session: AsyncSession, subject_ids: Sequence[uuid.UUID | None]
) -> dict[uuid.UUID, str]:
    ids = {i for i in subject_ids if i is not None}
    if not ids:
        return {}
    rows = await session.execute(select(Subject.id, Subject.name_fr).where(Subject.id.in_(ids)))
    return {row.id: row.name_fr for row in rows}
