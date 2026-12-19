"""Relevés et descriptifs d'une demande d'équivalence (SA-70).

Fichiers dans `app.core.storage` (MinIO par défaut), sous un préfixe privé jamais indexé. La
lecture automatique est un job ; son résultat est une proposition que le candidat confirme.
"""

from __future__ import annotations

import asyncio
import logging
import uuid

from sqlalchemy import select, update
from sqlalchemy.exc import IntegrityError
from sqlalchemy.ext.asyncio import AsyncSession

from app.core.config import Settings
from app.core.errors import AppError, ErrorCode
from app.core.security import CurrentUser
from app.core.storage import FileStorage
from app.models import CandidateAttachment, EquivalenceItem, EquivalenceRequest
from app.schemas.equivalences import DocType, EquivalenceDocumentOut, ExtractionOut
from app.services.documents.core import PDF_MIME, check_file
from app.services.equivalences import queue
from app.services.equivalences.access import ensure_editable, get_accessible
from app.services.equivalences.pdf_text import PDF_ERRORS, PdfTextError, pdf_pages

logger = logging.getLogger("app.equivalences")

#: Limite des pièces candidats (SA-5 §5.12).
MAX_DOCUMENT_BYTES = 10 * 1024 * 1024
STORAGE_PREFIX = "candidates"
ATTACHMENT_TYPES: dict[DocType, str] = {"transcript": "grade_transcript", "syllabus": "syllabus"}
#: Échec de lecture : code (`extraction_error`) → message montré au candidat.
READ_ERRORS: dict[str, str] = PDF_ERRORS | {
    queue.LLM_TIMEOUT: (
        "Le modèle a mis trop de temps à lire ce document. Saisissez vos matières à la main."
    ),
}
DOC_TYPES: dict[str, DocType] = {v: k for k, v in ATTACHMENT_TYPES.items()}


async def document_out(
    session: AsyncSession, settings: Settings, row: CandidateAttachment
) -> EquivalenceDocumentOut:
    extraction = row.extraction or {}
    error = None
    if row.extraction_error is not None:
        error = READ_ERRORS.get(
            row.extraction_error,
            "La lecture automatique a échoué. Saisissez vos matières à la main.",
        )
    return EquivalenceDocumentOut(
        id=row.id,
        equivalence_request_id=row.equivalence_request_id,
        doc_type=DOC_TYPES[row.attachment_type],
        file_name=row.original_filename,
        mime_type=row.mime_type,
        size_bytes=row.size_bytes,
        sha256=row.content_sha256,
        review_status=row.review_status,
        uploaded_at=row.created_at,
        extraction=ExtractionOut(
            job=await queue.state(session, settings, queue.EXTRACTION, row.id),
            error_code=row.extraction_error,
            error=error,
            model=row.extraction_model,
            prompt_version=row.extraction_prompt_version,
            extracted_at=row.extracted_at,
            subjects=extraction.get("subjects", []),
            rejected=extraction.get("rejected", []),
            unread_pages=extraction.get("unread_pages", []),
        ),
    )


async def _load(
    session: AsyncSession, request_id: uuid.UUID, document_id: uuid.UUID
) -> CandidateAttachment:
    row = await session.scalar(
        select(CandidateAttachment).where(
            CandidateAttachment.id == document_id,
            CandidateAttachment.equivalence_request_id == request_id,
        )
    )
    if row is None:
        raise AppError(ErrorCode.NOT_FOUND)
    return row


async def list_documents(
    session: AsyncSession, settings: Settings, user: CurrentUser, request_id: uuid.UUID
) -> list[EquivalenceDocumentOut]:
    request = await get_accessible(session, user, request_id)
    rows = await session.scalars(
        select(CandidateAttachment)
        .where(CandidateAttachment.equivalence_request_id == request.id)
        .order_by(CandidateAttachment.created_at, CandidateAttachment.id)
    )
    return [await document_out(session, settings, row) for row in rows]


async def get_document(
    session: AsyncSession,
    settings: Settings,
    user: CurrentUser,
    request_id: uuid.UUID,
    document_id: uuid.UUID,
) -> EquivalenceDocumentOut:
    await get_accessible(session, user, request_id)
    return await document_out(session, settings, await _load(session, request_id, document_id))


def _duplicate(existing: CandidateAttachment | None) -> AppError:
    return AppError(
        ErrorCode.CONFLICT,
        message="Vous avez déjà déposé ce fichier.",
        details={
            "reason": "duplicate_content",
            "existing_document_id": str(existing.id) if existing else None,
            "equivalence_request_id": str(existing.equivalence_request_id)
            if existing and existing.equivalence_request_id
            else None,
        },
    )


async def _remove_file(storage: FileStorage, key: str) -> None:
    try:
        await storage.delete(key)
    except Exception:  # fichier orphelin : journalisé, sans masquer l'erreur d'origine
        logger.exception("Suppression impossible du fichier orphelin %s", key)


async def add_document(
    session: AsyncSession,
    storage: FileStorage,
    settings: Settings,
    user: CurrentUser,
    request_id: uuid.UUID,
    doc_type: DocType,
    data: bytes,
    filename: str | None,
) -> EquivalenceDocumentOut:
    """Dépose un PDF et met sa lecture en file (aucun job si le PDF n'a pas de texte)."""
    request = await get_accessible(session, user, request_id, lock=True, owner_only=True)
    ensure_editable(request)
    checked = check_file(data, filename)
    if checked.mime_type != PDF_MIME:
        raise AppError(
            ErrorCode.UNSUPPORTED_MEDIA_TYPE,
            message="Seuls les fichiers PDF sont acceptés.",
            details={"accepted": [PDF_MIME]},
        )
    existing = await session.scalar(
        select(CandidateAttachment).where(
            CandidateAttachment.candidate_profile_id == request.candidate_profile_id,
            CandidateAttachment.content_sha256 == checked.sha256,
        )
    )
    if existing is not None:
        raise _duplicate(existing)
    extraction_error = None
    try:
        await asyncio.to_thread(pdf_pages, data, settings.equivalence.pdf_max_pages)
    except PdfTextError as exc:  # pièce gardée pour le responsable ; saisie manuelle
        extraction_error = exc.code

    document_id = uuid.uuid4()
    key = f"{STORAGE_PREFIX}/{request.candidate_profile_id}/{document_id}.pdf"
    row = CandidateAttachment(
        id=document_id,
        candidate_profile_id=request.candidate_profile_id,
        attachment_type=ATTACHMENT_TYPES[doc_type],
        equivalence_request_id=request.id,
        preregistration_id=request.preregistration_id,
        content_sha256=checked.sha256,
        storage_path=key,
        original_filename=checked.original_filename,
        mime_type=checked.mime_type,
        size_bytes=checked.size_bytes,
        uploaded_by=user.id,
        extraction_error=extraction_error,
    )
    try:
        session.add(row)
        await session.flush()
        if extraction_error is None:
            await queue.enqueue(
                session,
                queue.EXTRACTION,
                document_id,
                request_id=request.id,
                requested_by=user.id,
            )
        await storage.put(key, data, checked.mime_type)
        await session.commit()
    except IntegrityError as exc:  # même fichier déposé au même moment dans une autre demande
        await session.rollback()
        await _remove_file(storage, key)
        raise _duplicate(None) from exc
    except BaseException:
        await session.rollback()
        await _remove_file(storage, key)
        raise
    await session.refresh(row)
    return await document_out(session, settings, row)


async def read_document(
    session: AsyncSession,
    storage: FileStorage,
    user: CurrentUser,
    request_id: uuid.UUID,
    document_id: uuid.UUID,
) -> tuple[CandidateAttachment, bytes]:
    await get_accessible(session, user, request_id)
    row = await _load(session, request_id, document_id)
    if user.is_staff:
        logger.info("Pièce %s téléchargée par le compte staff %s", row.id, user.id)
    return row, await storage.get(row.storage_path)


async def delete_document(
    session: AsyncSession,
    storage: FileStorage,
    user: CurrentUser,
    request_id: uuid.UUID,
    document_id: uuid.UUID,
) -> None:
    """Retire une pièce jamais envoyée ; une pièce déjà soumise reste au dossier."""
    request = await get_accessible(session, user, request_id, lock=True, owner_only=True)
    row = await _load(session, request_id, document_id)
    sent = request.submitted_at is not None and row.created_at <= request.submitted_at
    if request.status not in ("draft", "incomplete") or sent or row.review_status != "pending":
        raise AppError(ErrorCode.DOCUMENT_LOCKED)
    key = row.storage_path
    await queue.cancel_pending(session, queue.EXTRACTION, row.id)
    # Sans la pièce, plus rien ne prouve que ces lignes en viennent.
    await session.execute(
        update(EquivalenceItem)
        .where(
            EquivalenceItem.origin_attachment_id == row.id,
            EquivalenceItem.origin_source == "extracted_from_document",
        )
        .values(origin_source="declared")
    )
    await session.delete(row)
    await session.commit()
    await _remove_file(storage, key)


async def attach_existing(
    session: AsyncSession, request: EquivalenceRequest, document_ids: list[uuid.UUID]
) -> None:
    """Reprend des pièces du candidat restées dans une demande **retirée**."""
    for document_id in dict.fromkeys(document_ids):
        row = await session.scalar(
            select(CandidateAttachment)
            .where(
                CandidateAttachment.id == document_id,
                CandidateAttachment.candidate_profile_id == request.candidate_profile_id,
                CandidateAttachment.attachment_type.in_(DOC_TYPES),
            )
            .with_for_update()
        )
        if row is None:
            raise AppError(
                ErrorCode.VALIDATION_ERROR,
                details=[
                    {"field": "transcript_document_ids", "issue": "not_found", "location": "body"}
                ],
            )
        if row.equivalence_request_id in (None, request.id):
            row.equivalence_request_id = request.id
            continue
        previous = await session.scalar(
            select(EquivalenceRequest.status).where(
                EquivalenceRequest.id == row.equivalence_request_id
            )
        )
        if previous != "withdrawn":
            raise AppError(
                ErrorCode.CONFLICT,
                message="Cette pièce appartient à une autre demande en cours ou décidée.",
                details={"reason": "document_in_use", "document_id": str(row.id)},
            )
        row.equivalence_request_id = request.id
