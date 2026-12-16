"""Dossiers privés du candidat et pré-analyse sur cursus publié."""

from decimal import Decimal
from typing import Annotated
from uuid import UUID, uuid5

from fastapi import APIRouter, Depends, Header
from fastapi.responses import PlainTextResponse
from pydantic import BaseModel, ConfigDict, Field
from sqlalchemy import select
from sqlalchemy.ext.asyncio import AsyncSession

from app.api.v1.equivalence_documents import AttachmentCorrections, _owned_attachment
from app.core.db import get_session
from app.core.errors import AppError, ErrorCode
from app.core.security import CurrentUserDep
from app.models.catalogue import Curriculum, CurriculumSubject, Subject
from app.models.process import EquivalenceItem, EquivalenceRequest
from app.services import candidate_profile
from app.services.catalogue.curricula import get_programme_curricula
from app.services.catalogue.programmes import get_official_programme, today_tunis
from app.services.equivalence_matching import compare

router = APIRouter(prefix="/equivalences", tags=["Équivalences"])
Session = Annotated[AsyncSession, Depends(get_session)]
Label = Annotated[str, Field(min_length=1, max_length=200, pattern=r"\S")]


class Origin(BaseModel):
    model_config = ConfigDict(extra="forbid", str_strip_whitespace=True)
    origin_subject_label: Label
    origin_hours: int | None = Field(None, ge=0, le=10000)
    origin_credits: Decimal | None = Field(None, ge=0, max_digits=4, decimal_places=1)
    origin_grade: Decimal | None = Field(None, ge=0, le=20, max_digits=4, decimal_places=2)


class RequestData(BaseModel):
    model_config = ConfigDict(extra="forbid", str_strip_whitespace=True)
    target_curriculum_id: UUID
    target_level: int = Field(ge=1, le=10)
    origin_institution_name: Label
    origin_programme_label: Label
    items: list[Origin] = Field(min_length=1, max_length=150)


async def targets(session, cur_id, level):
    cur = await session.get(Curriculum, cur_id)
    if not cur:
        raise AppError(ErrorCode.NOT_FOUND)
    day = today_tunis()
    prog, _ = await get_official_programme(session, cur.programme_id, day)
    public = await get_programme_curricula(session, cur.programme_id, on_date=day)
    if prog.programme_type != "engineering" or not any(c["id"] == cur_id for c in public):
        raise AppError(ErrorCode.NOT_FOUND)
    rows = (
        await session.execute(
            select(CurriculumSubject, Subject)
            .join(Subject, Subject.id == CurriculumSubject.subject_id)
            .where(
                CurriculumSubject.curriculum_id == cur_id,
                CurriculumSubject.semester.in_([2 * level - 1, 2 * level]),
                CurriculumSubject.is_elective.is_(False),
            )
            .order_by(CurriculumSubject.semester, Subject.code)
        )
    ).all()
    if not rows:
        raise AppError(
            ErrorCode.VALIDATION_ERROR, message="Aucune matière obligatoire à ce niveau."
        )
    return rows


async def owned(session, user, key):
    candidate_profile.ensure_candidate(user)
    profile = await candidate_profile.get_mine(session, user)
    req = await session.scalar(
        select(EquivalenceRequest).where(
            EquivalenceRequest.id == key, EquivalenceRequest.candidate_profile_id == profile.id
        )
    )
    if not req:
        raise AppError(ErrorCode.NOT_FOUND)
    items = (
        await session.scalars(
            select(EquivalenceItem)
            .where(EquivalenceItem.equivalence_request_id == key)
            .order_by(EquivalenceItem.id)
        )
    ).all()
    # SA-70 historique : les corrections du relevé restent la source de vérité.
    if not items and req.transcript_attachment_id:
        attachment, _ = await _owned_attachment(session, key, req.transcript_attachment_id, user.id)
        if attachment.attachment_type == "grade_transcript":
            items = corrected_items(attachment)
    return req, items


def corrected_items(attachment):
    corrections = AttachmentCorrections.model_validate(attachment.equivalence_corrections or {})
    return [
        EquivalenceItem(
            id=uuid5(attachment.id, f"{index}:{subject.subject}"),
            equivalence_request_id=attachment.equivalence_request_id,
            origin_subject_label=subject.subject,
            origin_hours=subject.hours,
            origin_credits=subject.credits,
            origin_grade=subject.grade_out_of_20,
        )
        for index, subject in enumerate(corrections.subjects)
    ]


@router.post("", status_code=201)
async def create(
    data: RequestData,
    user: CurrentUserDep,
    session: Session,
    _idem: Annotated[UUID, Header(alias="Idempotency-Key")],
):
    candidate_profile.ensure_candidate(user)
    profile = await candidate_profile.get_mine(session, user)
    await targets(session, data.target_curriculum_id, data.target_level)
    req = EquivalenceRequest(candidate_profile_id=profile.id, **data.model_dump(exclude={"items"}))
    session.add(req)
    await session.flush()
    key = req.id
    session.add_all(
        [EquivalenceItem(equivalence_request_id=key, **i.model_dump()) for i in data.items]
    )
    await session.commit()
    return {"id": key, "status": "draft"}


@router.get("/{key}")
async def read(key: UUID, user: CurrentUserDep, session: Session):
    req, items = await owned(session, user, key)
    return dict(
        id=key,
        status=req.status,
        target_curriculum_id=req.target_curriculum_id,
        target_level=req.target_level,
        origin_institution_name=req.origin_institution_name,
        origin_programme_label=req.origin_programme_label,
        items=[
            dict(
                id=i.id,
                origin_subject_label=i.origin_subject_label,
                origin_grade=i.origin_grade,
                origin_credits=i.origin_credits,
                origin_hours=i.origin_hours,
            )
            for i in items
        ],
    )


class Details(BaseModel):
    model_config = ConfigDict(extra="forbid")
    content: str = Field(default="", max_length=1500)
    skills: str = Field(default="", max_length=1500)


@router.post("/{key}/comparison")
async def comparison(
    key: UUID, user: CurrentUserDep, session: Session, details: dict[UUID, Details] | None = None
):
    """Compléments par matière du dossier. Aucun changement de décision."""
    req, items = await owned(session, user, key)
    if not items:
        raise AppError(
            ErrorCode.CONFLICT,
            message="Confirmez les matières du relevé via PUT /corrections avant la comparaison.",
        )
    rows = await targets(session, req.target_curriculum_id, req.target_level)
    details = details or {}
    if details.keys() - {i.id for i in items}:
        raise AppError(ErrorCode.VALIDATION_ERROR, message="Matière étrangère au dossier.")
    origin = [
        dict(
            id=str(i.id),
            name=i.origin_subject_label,
            credits=i.origin_credits,
            hours=i.origin_hours,
            **details.get(i.id, Details()).model_dump(),
        )
        for i in items
    ]
    official = [
        dict(
            id=str(row.id),
            name=s.name_fr,
            content=s.description_fr,
            skills=s.learning_outcomes_fr,
            hours=row.hours_total,
            credits=row.ects_credits,
        )
        for row, s in rows
    ]
    try:
        result = compare(origin, official)
    except ValueError as exc:
        raise AppError(ErrorCode.VALIDATION_ERROR, message=str(exc)) from exc
    labels = {item["id"]: item["name"] for item in origin}
    for line, (_, subject) in zip(result["lines"], rows, strict=True):
        line["subject_id"] = subject.id
        line["origin_label"] = labels.get(line["origin"])
    return dict(
        request_id=key, curriculum_id=req.target_curriculum_id, level=req.target_level, **result
    )


@router.post("/{key}/report", response_class=PlainTextResponse)
async def report(
    key: UUID, user: CurrentUserDep, session: Session, details: dict[UUID, Details] | None = None
):
    """Rapport texte indicatif. Seul un responsable habilité peut décider."""
    result = await comparison(key, user, session, details)
    lines = [
        f"Dossier {key} — pré-analyse indicative",
        f"Cursus {result['curriculum_id']} • année {result['level']}",
        f"Taux de correspondance {result['rate']} %",
        "",
    ]
    for row in result["lines"]:
        lines.append(
            f"{row['name']} ← {row['origin_label'] or 'aucune correspondance'}"
            f" | {row['verdict']} | {row['score']:.1%}"
        )
        lines.append(", ".join(f"{k} {v:.1%}" for k, v in row["criteria"].items()))
    lines.extend(
        [
            "Matières manquantes : " + (", ".join(result["missing"]) or "aucune"),
            "Vérifier les contenus, les crédits et les justificatifs avant toute décision.",
            "Avis motivé du responsable : ____________________",
        ]
    )
    return "\n".join(lines)
