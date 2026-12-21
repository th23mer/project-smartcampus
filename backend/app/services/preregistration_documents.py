"""Pièces d'une pré-inscription : relevés de notes et diplôme (SA-74, table de SA-14).

Le code contrôle le fichier (PDF, 10 Mo) et sa présence ; aucun modèle ne le lit et le
responsable vérifie son contenu. Les pièces appartiennent au candidat : un relevé déposé pour une
formation, ou pour une équivalence, sert aussi à ses autres pré-inscriptions.
"""

from __future__ import annotations

import logging
import uuid

from sqlalchemy import select
from sqlalchemy.exc import IntegrityError
from sqlalchemy.ext.asyncio import AsyncSession

from app.core.errors import AppError, ErrorCode
from app.core.security import CurrentUser
from app.core.storage import FileStorage
from app.models import CandidateAttachment, Preregistration
from app.schemas.preregistrations import (
    PreregistrationDocType,
    PreregistrationDocumentOut,
    PreregistrationDocumentsOut,
    RequiredDocument,
)
from app.services import candidate_profile as profiles
from app.services import preregistrations as prereg_svc
from app.services.documents.core import PDF_MIME, check_file

logger = logging.getLogger("app.preregistrations")

#: Limite des pièces candidats (SA-5 §5.12).
MAX_DOCUMENT_BYTES = 10 * 1024 * 1024
STORAGE_PREFIX = "candidates"


def _out(row: CandidateAttachment, removable: bool) -> PreregistrationDocumentOut:
    return PreregistrationDocumentOut(
        id=row.id,
        doc_type=row.attachment_type,  # type: ignore[arg-type]
        file_name=row.original_filename,
        size_bytes=row.size_bytes,
        review_status=row.review_status,  # type: ignore[arg-type]
        rejection_reason=row.rejection_reason,
        uploaded_at=row.created_at,
        removable=removable,
    )


async def _was_sent(session: AsyncSession, row: CandidateAttachment) -> bool:
    """La pièce faisait partie d'un dossier déjà soumis : elle y reste."""
    return (
        await session.scalar(
            select(Preregistration.id)
            .where(
                Preregistration.candidate_profile_id == row.candidate_profile_id,
                Preregistration.submitted_at >= row.created_at,
            )
            .limit(1)
        )
        is not None
    )


async def _removable(
    session: AsyncSession, prereg: Preregistration, row: CandidateAttachment
) -> bool:
    return (
        prereg.status in prereg_svc.EDITABLE_STATUSES
        and row.equivalence_request_id is None
        and row.review_status == "pending"
        and not await _was_sent(session, row)
    )


async def _load(
    session: AsyncSession, prereg: Preregistration, document_id: uuid.UUID
) -> CandidateAttachment:
    row = await session.scalar(
        select(CandidateAttachment).where(
            CandidateAttachment.id == document_id,
            CandidateAttachment.candidate_profile_id == prereg.candidate_profile_id,
            CandidateAttachment.attachment_type.in_(prereg_svc.DOCUMENT_LABELS),
            CandidateAttachment.deleted_at.is_(None),
        )
    )
    if row is None:
        raise AppError(ErrorCode.NOT_FOUND)
    return row


async def list_documents(
    session: AsyncSession, user: CurrentUser, preregistration_id: uuid.UUID
) -> PreregistrationDocumentsOut:
    prereg = await prereg_svc.get_accessible(session, user, preregistration_id)
    owner = await prereg_svc.owner_user_id(session, prereg)
    deposited = await prereg_svc.deposited_documents(session, prereg.candidate_profile_id)
    rows = await session.scalars(
        select(CandidateAttachment)
        .where(
            CandidateAttachment.candidate_profile_id == prereg.candidate_profile_id,
            CandidateAttachment.attachment_type.in_(prereg_svc.DOCUMENT_LABELS),
            CandidateAttachment.deleted_at.is_(None),
        )
        .order_by(CandidateAttachment.created_at, CandidateAttachment.id)
    )
    return PreregistrationDocumentsOut(
        required=[
            RequiredDocument(
                doc_type=kind,  # type: ignore[arg-type]
                label=prereg_svc.DOCUMENT_LABELS[kind],
                deposited=kind in deposited,
            )
            for kind in prereg_svc.required_documents(await profiles.load(session, owner))
        ],
        items=[_out(row, await _removable(session, prereg, row)) for row in rows],
    )


async def _remove_file(storage: FileStorage, key: str) -> None:
    try:
        await storage.delete(key)
    except Exception:  # fichier orphelin : journalisé, sans masquer l'erreur d'origine
        logger.exception("Suppression impossible du fichier orphelin %s", key)


def _duplicate() -> AppError:
    return AppError(
        ErrorCode.CONFLICT,
        message="Vous avez déjà déposé ce fichier.",
        details={"reason": "duplicate_content"},
    )


async def add_document(
    session: AsyncSession,
    storage: FileStorage,
    user: CurrentUser,
    preregistration_id: uuid.UUID,
    doc_type: PreregistrationDocType,
    data: bytes,
    filename: str | None,
) -> PreregistrationDocumentOut:
    """Dépose un PDF dans un brouillon ou un dossier à compléter."""
    profiles.ensure_candidate(user)
    prereg = await prereg_svc.get_accessible(session, user, preregistration_id, lock=True)
    if prereg.status not in prereg_svc.EDITABLE_STATUSES:
        raise AppError(
            ErrorCode.INVALID_STATUS_TRANSITION,
            message="Ce dossier ne peut plus être modifié.",
            details={
                "current_status": prereg.status,
                "editable_in": sorted(prereg_svc.EDITABLE_STATUSES),
            },
        )
    checked = check_file(data, filename)
    if checked.mime_type != PDF_MIME:
        raise AppError(
            ErrorCode.UNSUPPORTED_MEDIA_TYPE,
            message="Seuls les fichiers PDF sont acceptés.",
            details={"accepted": [PDF_MIME]},
        )
    document_id = uuid.uuid4()
    key = f"{STORAGE_PREFIX}/{prereg.candidate_profile_id}/{document_id}.pdf"
    row = CandidateAttachment(
        id=document_id,
        candidate_profile_id=prereg.candidate_profile_id,
        attachment_type=doc_type,
        preregistration_id=prereg.id,
        content_sha256=checked.sha256,
        storage_path=key,
        original_filename=checked.original_filename,
        mime_type=checked.mime_type,
        size_bytes=checked.size_bytes,
        uploaded_by=user.id,
    )
    session.add(row)
    try:
        await session.flush()
    except IntegrityError as exc:  # unicité (candidat, empreinte du fichier)
        await session.rollback()
        raise _duplicate() from exc
    try:
        await storage.put(key, data, checked.mime_type)
        await session.commit()
    except BaseException:
        await session.rollback()
        await _remove_file(storage, key)
        raise
    await session.refresh(row)
    return _out(row, removable=True)


async def read_document(
    session: AsyncSession,
    storage: FileStorage,
    user: CurrentUser,
    preregistration_id: uuid.UUID,
    document_id: uuid.UUID,
) -> tuple[CandidateAttachment, bytes]:
    prereg = await prereg_svc.get_accessible(session, user, preregistration_id)
    row = await _load(session, prereg, document_id)
    if user.is_staff:
        logger.info("Pièce %s téléchargée par le compte staff %s", row.id, user.id)
    return row, await storage.get(row.storage_path)


async def delete_document(
    session: AsyncSession,
    storage: FileStorage,
    user: CurrentUser,
    preregistration_id: uuid.UUID,
    document_id: uuid.UUID,
) -> None:
    """Retire une pièce jamais envoyée ; une pièce déjà soumise reste au dossier."""
    profiles.ensure_candidate(user)
    prereg = await prereg_svc.get_accessible(session, user, preregistration_id, lock=True)
    row = await _load(session, prereg, document_id)
    if not await _removable(session, prereg, row):
        raise AppError(ErrorCode.DOCUMENT_LOCKED)
    key = row.storage_path
    await session.delete(row)
    await session.commit()
    await _remove_file(storage, key)
