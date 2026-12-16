"""Création d'un brouillon d'équivalence par le candidat (SA-70)."""

import re
from hashlib import sha256
from pathlib import Path
from typing import Annotated, Literal
from uuid import UUID, uuid4

from fastapi import APIRouter, Depends, Form, UploadFile, status
from pydantic import BaseModel, ConfigDict, Field, StringConstraints
from pypdf import PdfReader
from pypdf.errors import PdfReadError
from sqlalchemy import select
from sqlalchemy.exc import IntegrityError
from sqlalchemy.ext.asyncio import AsyncSession
from starlette.concurrency import run_in_threadpool

from app.core.db import get_session
from app.core.errors import AppError, ErrorCode
from app.core.security import CurrentUser, Role, require_roles
from app.models import CandidateAttachment, CandidateProfile, Curriculum, EquivalenceRequest
from app.models.documents import MAX_FILE_BYTES

router = APIRouter(prefix="/equivalence-requests", tags=["Équivalences"])

SessionDep = Annotated[AsyncSession, Depends(get_session)]
CandidateDep = Annotated[CurrentUser, Depends(require_roles(Role.CANDIDATE))]
Name = Annotated[str, StringConstraints(strip_whitespace=True, min_length=1)]


class EquivalenceDraftCreate(BaseModel):
    model_config = ConfigDict(extra="forbid")

    target_curriculum_id: UUID
    target_level: int = Field(ge=1, le=32767)
    origin_institution_name: Name
    origin_programme_label: Name


class EquivalenceDraft(BaseModel):
    model_config = ConfigDict(from_attributes=True)

    id: UUID
    status: str


@router.post("", status_code=status.HTTP_201_CREATED, summary="Créer un dossier d'équivalence")
async def create_equivalence_draft(
    payload: EquivalenceDraftCreate, candidate: CandidateDep, session: SessionDep
) -> EquivalenceDraft:
    profile_id = await session.scalar(
        select(CandidateProfile.id).where(CandidateProfile.user_id == candidate.id)
    )
    if profile_id is None:
        raise AppError(ErrorCode.FORBIDDEN, message="Un profil candidat est requis.")

    curriculum = await session.get(Curriculum, payload.target_curriculum_id)
    if curriculum is None or curriculum.publication_status != "published":
        raise AppError(ErrorCode.NOT_FOUND, message="Cursus cible introuvable.")

    draft = EquivalenceRequest(candidate_profile_id=profile_id, **payload.model_dump())
    session.add(draft)
    await session.flush()
    result = EquivalenceDraft.model_validate(draft)
    await session.commit()
    return result


class EquivalenceAttachment(BaseModel):
    id: UUID
    attachment_type: Literal["grade_transcript", "syllabus"]


@router.post(
    "/{request_id}/attachments",
    status_code=status.HTTP_201_CREATED,
    summary="Déposer un relevé ou un descriptif de matière en PDF",
)
async def upload_equivalence_attachment(
    request_id: UUID,
    attachment_type: Annotated[Literal["grade_transcript", "syllabus"], Form()],
    file: UploadFile,
    candidate: CandidateDep,
    session: SessionDep,
) -> EquivalenceAttachment:
    draft = await session.scalar(
        select(EquivalenceRequest)
        .join(CandidateProfile)
        .where(EquivalenceRequest.id == request_id, CandidateProfile.user_id == candidate.id)
        .with_for_update(of=EquivalenceRequest)
    )
    if draft is None:
        raise AppError(ErrorCode.NOT_FOUND, message="Dossier introuvable.")
    if draft.status != "draft":
        raise AppError(ErrorCode.CONFLICT, message="Le dossier doit être au statut brouillon.")
    if attachment_type == "grade_transcript" and draft.transcript_attachment_id is not None:
        raise AppError(ErrorCode.CONFLICT, message="Un relevé est déjà rattaché à ce dossier.")

    content = await file.read(MAX_FILE_BYTES + 1)
    if len(content) > MAX_FILE_BYTES:
        raise AppError(ErrorCode.PAYLOAD_TOO_LARGE)
    if file.content_type != "application/pdf" or not content.startswith(b"%PDF-"):
        raise AppError(ErrorCode.UNSUPPORTED_MEDIA_TYPE, message="Un PDF est requis.")

    attachment_id = uuid4()
    storage_dir = Path("/app/.private/equivalences")
    await run_in_threadpool(storage_dir.mkdir, mode=0o700, parents=True, exist_ok=True)
    path = storage_dir / f"{attachment_id}.pdf"
    attachment = CandidateAttachment(
        id=attachment_id,
        candidate_profile_id=draft.candidate_profile_id,
        equivalence_request_id=draft.id,
        attachment_type=attachment_type,
        content_sha256=sha256(content).hexdigest(),
        storage_path=str(path),
        original_filename=Path((file.filename or "document.pdf").replace(chr(92), "/")).name
        or "document.pdf",
        mime_type="application/pdf",
        size_bytes=len(content),
        uploaded_by=candidate.id,
    )
    session.add(attachment)
    try:
        await session.flush()
        if attachment_type == "grade_transcript":
            draft.transcript_attachment_id = attachment.id
        await run_in_threadpool(path.write_bytes, content)
        await session.commit()
    except IntegrityError as exc:
        await run_in_threadpool(path.unlink, missing_ok=True)
        if getattr(exc.orig, "sqlstate", None) == "23505":
            raise AppError(ErrorCode.CONFLICT, message="Cette pièce a déjà été déposée.") from exc
        raise
    except Exception:
        await run_in_threadpool(path.unlink, missing_ok=True)
        raise

    return EquivalenceAttachment(id=attachment_id, attachment_type=attachment_type)


_TRANSCRIPT_LINE = re.compile(
    r"(?P<subject>.+?)\s*[-–—]\s*(?P<grade>\d+(?:[.,]\d+)?)\s*/\s*20"
    r"\s*[-–—]\s*(?P<credits>\d+(?:[.,]\d+)?)\s*(?:crédits?|ECTS)\.?",
    re.IGNORECASE,
)


class ExtractedSubject(BaseModel):
    subject: Name
    hours: int | None = Field(default=None, ge=0, le=10000)
    grade_out_of_20: float | None = Field(default=None, ge=0, le=20)
    credits: float | None = Field(default=None, ge=0, allow_inf_nan=False)


class AttachmentCorrections(BaseModel):
    model_config = ConfigDict(extra="forbid")

    text: str | None = None
    subjects: list[ExtractedSubject] = Field(default_factory=list, max_length=1000)


class AttachmentExtraction(BaseModel):
    text: str
    subjects: list[ExtractedSubject]
    unrecognized_lines: list[str]
    corrections: AttachmentCorrections | None = None


def _extract_pdf(attachment: CandidateAttachment) -> AttachmentExtraction:
    try:
        with Path(attachment.storage_path).open("rb") as document:
            pdf = PdfReader(document)
            text = "\n".join(page.extract_text() for page in pdf.pages).strip()
    except FileNotFoundError as exc:
        raise AppError(ErrorCode.NOT_FOUND, message="Fichier introuvable.") from exc
    except PdfReadError as exc:
        raise AppError(ErrorCode.VALIDATION_ERROR, message="PDF illisible.") from exc

    if not text:
        raise AppError(
            ErrorCode.VALIDATION_ERROR,
            message="Le PDF ne contient pas de texte extractible.",
        )

    subjects = []
    unrecognized_lines = []
    if attachment.attachment_type == "grade_transcript":
        for line in filter(None, map(str.strip, text.splitlines())):
            match = _TRANSCRIPT_LINE.fullmatch(line)
            if match is None or (grade := float(match["grade"].replace(",", "."))) > 20:
                unrecognized_lines.append(line)
                continue
            subjects.append(
                ExtractedSubject(
                    subject=match["subject"].strip(),
                    grade_out_of_20=grade,
                    credits=float(match["credits"].replace(",", ".")),
                )
            )
    return AttachmentExtraction(
        text=text,
        subjects=subjects,
        unrecognized_lines=unrecognized_lines,
        corrections=attachment.equivalence_corrections,
    )


async def _owned_attachment(
    session: AsyncSession,
    request_id: UUID,
    attachment_id: UUID,
    user_id: UUID,
    *,
    lock: bool = False,
) -> tuple[CandidateAttachment, str]:
    statement = (
        select(CandidateAttachment, EquivalenceRequest.status)
        .join(
            EquivalenceRequest, CandidateAttachment.equivalence_request_id == EquivalenceRequest.id
        )
        .join(CandidateProfile, EquivalenceRequest.candidate_profile_id == CandidateProfile.id)
        .where(
            EquivalenceRequest.id == request_id,
            CandidateProfile.user_id == user_id,
            CandidateAttachment.id == attachment_id,
            CandidateAttachment.candidate_profile_id == CandidateProfile.id,
            CandidateAttachment.deleted_at.is_(None),
        )
    )
    if lock:
        statement = statement.with_for_update(of=EquivalenceRequest)
    row = (await session.execute(statement)).one_or_none()
    if row is None:
        raise AppError(ErrorCode.NOT_FOUND, message="Pièce jointe introuvable.")
    return row[0], row[1]


@router.get(
    "/{request_id}/attachments/{attachment_id}/extraction",
    summary="Prévisualiser les données extraites d'un PDF du dossier",
)
async def extract_equivalence_attachment(
    request_id: UUID, attachment_id: UUID, candidate: CandidateDep, session: SessionDep
) -> AttachmentExtraction:
    attachment, _ = await _owned_attachment(session, request_id, attachment_id, candidate.id)
    return await run_in_threadpool(_extract_pdf, attachment)


@router.put(
    "/{request_id}/attachments/{attachment_id}/corrections",
    summary="Enregistrer les corrections du candidat sur une pièce du dossier",
)
async def save_equivalence_corrections(
    request_id: UUID,
    attachment_id: UUID,
    payload: AttachmentCorrections,
    candidate: CandidateDep,
    session: SessionDep,
) -> AttachmentCorrections:
    attachment, draft_status = await _owned_attachment(
        session, request_id, attachment_id, candidate.id, lock=True
    )
    if draft_status != "draft":
        raise AppError(ErrorCode.CONFLICT, message="Le dossier doit être au statut brouillon.")
    attachment.equivalence_corrections = payload.model_dump(mode="json")
    await session.commit()
    return payload
