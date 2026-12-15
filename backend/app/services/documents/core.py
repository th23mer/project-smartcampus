"""Enregistrer les fichiers importés et leurs informations (SA-42, story SA-40).

Le fichier va dans le stockage (`FileStorage`, MinIO par défaut) ; ses informations vont dans
PostgreSQL et restent liées au fichier :

    document ──1─n── document_version ──(storage_path)──▶ objet MinIO
       │                 version_number, publication_status, content_sha256, mime, taille
       └──n─n── document_programme ──▶ programme (formation associée)

Règles déterministes (aucune IA) :

1. **Contrôle du fichier avant tout** : non vide, au plus 50 Mo (`PAYLOAD_TOO_LARGE` 413),
   type reconnu **sur le contenu** et non sur l'extension : PDF (`%PDF-`) ou DOCX (archive
   ZIP contenant `word/document.xml`), sinon `UNSUPPORTED_MEDIA_TYPE` 415.
2. **Empreinte SHA-256** : un même contenu déjà déposé pour ce document est refusé
   (`CONFLICT` 409, `reason = duplicate_content`, avec la version existante).
3. **Clé de stockage par identifiants**, jamais par le nom d'origine :
   `documents/<document_id>/<version_id>.<pdf|docx>`. Le nom d'origine est seulement
   enregistré (`original_filename`) pour l'affichage.
4. **Numéro de version** attribué par le code (max + 1), le document étant verrouillé
   (`SELECT … FOR UPDATE`) : deux dépôts simultanés n'obtiennent pas le même numéro.
5. **Statut** : toute nouvelle version naît en `draft` ; la publication est une décision
   humaine (SA-41/SA-50, refusée tant que la version n'est pas indexée).
6. **Changement enregistré** (SA-48) dans la même transaction : `job` + `sync_job`
   (`upsert`, `version_created`) pour que le worker indexe la version dès le dépôt.
7. **Pas d'orphelin** : si l'écriture en base échoue après le dépôt du fichier, le fichier est
   supprimé du stockage.

Droits (SA-5 §5.11, SA-14 D-H) : déposer = responsable IIT/ISB dans son périmètre ou admin
plateforme ; lire = staff (responsable : son institution et les documents communs). Un
responsable peut aussi créer un document commun (`institution_id: null` explicite) et y
déposer des versions (décision 3 du 2026-12-15, SA-41).
"""

from __future__ import annotations

import hashlib
import io
import logging
import re
import uuid
import zipfile
from dataclasses import dataclass

from sqlalchemy import func, select
from sqlalchemy.ext.asyncio import AsyncSession

from app.core.errors import AppError, ErrorCode
from app.core.security import CurrentUser, Role
from app.core.storage import FileStorage
from app.models import Document, DocumentProgramme, DocumentVersion, Programme
from app.models.documents import MAX_FILE_BYTES
from app.schemas.documents import (
    DocumentCreate,
    DocumentOut,
    DocumentVersionOut,
    UploadResult,
    VersionCreate,
    VersionRef,
)
from app.services.catalogue.publication import (
    LEAD_ROLES,
    lead_institution_ids,
    official_filter,
    today_tunis,
)
from app.services.catalogue.tx import flush_or_translate, staff_transaction
from app.services.documents.changes import record_document_change

logger = logging.getLogger("app.documents")

PDF_MIME = "application/pdf"
DOCX_MIME = "application/vnd.openxmlformats-officedocument.wordprocessingml.document"
#: Types acceptés à l'import et extension de la clé de stockage.
ACCEPTED_MIME_TYPES: dict[str, str] = {PDF_MIME: "pdf", DOCX_MIME: "docx"}
#: Rôles autorisés à déposer (SA-5 §5.11 : IIT (S), ISB (S), Adm.).
UPLOAD_ROLES: frozenset[Role] = LEAD_ROLES | {Role.PLATFORM_ADMIN}
#: Rôles qui lisent tous les documents (SA-5 §5.11 : Entr. (L), Dir. (L), Adm.).
GLOBAL_READER_ROLES: frozenset[Role] = frozenset(
    {Role.DIRECTION, Role.PLATFORM_ADMIN, Role.INTERVIEW_LEAD}
)
#: Préfixe des clés des documents officiels (les pièces candidats ont leur propre préfixe).
STORAGE_PREFIX = "documents"

_CONTROL_CHARS = re.compile(r"[\x00-\x1f\x7f]")


# --- 1. Contrôle du fichier ---------------------------------------------------------------------


@dataclass(frozen=True)
class CheckedFile:
    """Fichier contrôlé : contenu, type reconnu, empreinte et nom d'affichage."""

    data: bytes
    mime_type: str
    sha256: str
    size_bytes: int
    original_filename: str

    @property
    def extension(self) -> str:
        return ACCEPTED_MIME_TYPES[self.mime_type]


def detect_mime_type(data: bytes) -> str | None:
    """Type du fichier d'après son contenu (signature), ou `None` s'il n'est pas accepté."""
    if data[:5] == b"%PDF-":
        return PDF_MIME
    if data[:4] == b"PK\x03\x04":
        try:
            with zipfile.ZipFile(io.BytesIO(data)) as archive:
                names = set(archive.namelist())
        except zipfile.BadZipFile:
            return None
        if "word/document.xml" in names and "[Content_Types].xml" in names:
            return DOCX_MIME
    return None


def clean_filename(filename: str | None, extension: str) -> str:
    """Nom d'origine réduit à son dernier segment, sans caractère de contrôle (affichage
    seulement : il ne sert jamais à construire la clé de stockage)."""
    name = (filename or "").replace("\\", "/").rsplit("/", 1)[-1]
    name = _CONTROL_CHARS.sub("", name).strip()[:255]
    return name or f"document.{extension}"


def check_file(data: bytes, filename: str | None) -> CheckedFile:
    """Contrôles 1 et 2 : taille, type sur le contenu, empreinte SHA-256."""
    size = len(data)
    if size == 0:
        raise AppError(
            ErrorCode.VALIDATION_ERROR,
            message="Le fichier est vide.",
            details=[{"field": "file", "issue": "empty"}],
        )
    if size > MAX_FILE_BYTES:
        raise AppError(
            ErrorCode.PAYLOAD_TOO_LARGE,
            message="Le fichier dépasse la taille maximale (50 Mo).",
            details={"max_bytes": MAX_FILE_BYTES, "size_bytes": size},
        )
    mime = detect_mime_type(data)
    if mime is None:
        raise AppError(
            ErrorCode.UNSUPPORTED_MEDIA_TYPE,
            message="Seuls les fichiers PDF et DOCX sont acceptés.",
            details={"accepted": sorted(ACCEPTED_MIME_TYPES)},
        )
    return CheckedFile(
        data=data,
        mime_type=mime,
        sha256=hashlib.sha256(data).hexdigest(),
        size_bytes=size,
        original_filename=clean_filename(filename, ACCEPTED_MIME_TYPES[mime]),
    )


def storage_key_for(document_id: uuid.UUID, version_id: uuid.UUID, extension: str) -> str:
    """Contrôle 3 : clé construite uniquement à partir des identifiants."""
    return f"{STORAGE_PREFIX}/{document_id}/{version_id}.{extension}"


# --- Droits ------------------------------------------------------------------------------------


async def _upload_institution(
    session: AsyncSession,
    user: CurrentUser,
    requested: uuid.UUID | None,
    *,
    common: bool = False,
) -> uuid.UUID | None:
    """Institution d'un nouveau document selon le rôle (403 si hors périmètre).

    `common` : `institution_id` envoyé explicitement à `null` = document commun IIT/ISB.
    Un responsable peut créer un document commun (décision 3 du 2026-12-15, SA-41).
    """
    if not user.roles & UPLOAD_ROLES:
        raise AppError(ErrorCode.FORBIDDEN)
    if user.has_any_role(Role.PLATFORM_ADMIN):
        return requested  # None = document commun IIT/ISB
    if requested is None and common:
        return None  # document commun créé par un responsable (décision 3)
    scope = await lead_institution_ids(session, user)
    if requested is None and len(scope) == 1:
        return next(iter(scope))
    if requested is None or requested not in scope:
        raise AppError(
            ErrorCode.FORBIDDEN,
            message="Cette institution n'est pas dans votre périmètre.",
            details={"reason": "out_of_scope"},
        )
    return requested


async def _can_read(session: AsyncSession, user: CurrentUser, document: Document) -> bool:
    if user.roles & GLOBAL_READER_ROLES:
        return True
    if not user.roles & LEAD_ROLES:
        return False
    return document.institution_id is None or document.institution_id in (
        await lead_institution_ids(session, user)
    )


async def _can_upload_to(session: AsyncSession, user: CurrentUser, document: Document) -> bool:
    if user.has_any_role(Role.PLATFORM_ADMIN):
        return True
    if not user.roles & LEAD_ROLES:
        return False
    # Document commun : dans le périmètre de chaque responsable IIT/ISB (décision 3).
    return document.institution_id is None or document.institution_id in (
        await lead_institution_ids(session, user)
    )


# --- Formations associées -----------------------------------------------------------------------


async def _check_programmes(
    session: AsyncSession, programme_ids: list[uuid.UUID], institution_id: uuid.UUID | None
) -> list[uuid.UUID]:
    """Formations existantes, sans doublon, et de la même institution que le document."""
    unique = list(dict.fromkeys(programme_ids))
    if not unique:
        return []
    rows = (
        await session.execute(
            select(Programme.id, Programme.institution_id).where(Programme.id.in_(unique))
        )
    ).all()
    found = {pid: inst for pid, inst in rows}
    errors = [
        {"field": "programme_ids", "issue": "not_found", "value": str(pid)}
        for pid in unique
        if pid not in found
    ]
    if institution_id is not None:
        errors += [
            {"field": "programme_ids", "issue": "other_institution", "value": str(pid)}
            for pid in unique
            if pid in found and found[pid] != institution_id
        ]
    if errors:
        raise AppError(
            ErrorCode.VALIDATION_ERROR,
            message="Formation associée inconnue ou d'une autre institution.",
            details=errors,
        )
    return unique


# --- Lecture (lien fichier ↔ informations) -------------------------------------------------------


def version_out(version: DocumentVersion) -> DocumentVersionOut:
    return DocumentVersionOut(
        id=version.id,
        document_id=version.document_id,
        version=version.version_number,
        file_name=version.original_filename,
        mime_type=version.mime_type,
        size_bytes=version.size_bytes,
        sha256=version.content_sha256,
        storage_key=version.storage_path,
        language=version.language,  # type: ignore[arg-type]
        publication_status=version.publication_status,  # type: ignore[arg-type]
        index_status=version.index_status,  # type: ignore[arg-type]
        valid_from=version.valid_from,
        valid_to=version.valid_to,
        change_note=version.change_note,
        uploaded_by=version.created_by,
        published_by=version.published_by,
        published_at=version.published_at,
        created_at=version.created_at,
    )


async def document_out(session: AsyncSession, document: Document) -> DocumentOut:
    """Document + formations + version publiée courante + dernière version."""
    programme_ids = list(
        await session.scalars(
            select(DocumentProgramme.programme_id)
            .where(DocumentProgramme.document_id == document.id)
            .order_by(DocumentProgramme.programme_id)
        )
    )
    current = await session.scalar(
        select(DocumentVersion)
        .where(
            DocumentVersion.document_id == document.id,
            official_filter(DocumentVersion, today_tunis()),
        )
        .limit(1)
    )
    latest = await session.scalar(
        select(DocumentVersion)
        .where(DocumentVersion.document_id == document.id)
        .order_by(DocumentVersion.version_number.desc())
        .limit(1)
    )
    any_published = await session.scalar(
        select(func.count())
        .select_from(DocumentVersion)
        .where(
            DocumentVersion.document_id == document.id,
            DocumentVersion.publication_status == "published",
        )
    )
    if document.archived_at is not None:
        status = "archived"
    elif any_published:
        status = "published"
    else:
        status = "draft"
    return DocumentOut(
        id=document.id,
        code=document.code,
        title=document.title_fr,
        title_ar=document.title_ar,
        description=document.description_fr,
        doc_type=document.document_type,  # type: ignore[arg-type]
        institution_id=document.institution_id,
        programme_ids=programme_ids,
        language=document.default_language,  # type: ignore[arg-type]
        publication_status=status,  # type: ignore[arg-type]
        current_published_version=VersionRef(
            id=current.id,
            version=current.version_number,
            valid_from=current.valid_from,
            valid_to=current.valid_to,
        )
        if current
        else None,
        latest_version=version_out(latest) if latest else None,
        created_at=document.created_at,
        updated_at=document.updated_at,
    )


async def _load_document(
    session: AsyncSession, document_id: uuid.UUID, *, for_update: bool = False
) -> Document | None:
    stmt = select(Document).where(Document.id == document_id)
    if for_update:
        stmt = stmt.with_for_update()
    return await session.scalar(stmt)


async def get_document(
    session: AsyncSession, user: CurrentUser, document_id: uuid.UUID
) -> DocumentOut:
    """Un document et ses informations (404 s'il n'existe pas ou est hors périmètre)."""
    document = await _load_document(session, document_id)
    if document is None or not await _can_read(session, user, document):
        raise AppError(ErrorCode.NOT_FOUND)
    return await document_out(session, document)


async def list_versions(
    session: AsyncSession, user: CurrentUser, document_id: uuid.UUID
) -> list[DocumentVersionOut]:
    """Historique des versions d'un document, de la plus récente à la plus ancienne."""
    document = await _load_document(session, document_id)
    if document is None or not await _can_read(session, user, document):
        raise AppError(ErrorCode.NOT_FOUND)
    versions = await session.scalars(
        select(DocumentVersion)
        .where(DocumentVersion.document_id == document_id)
        .order_by(DocumentVersion.version_number.desc())
    )
    return [version_out(v) for v in versions]


@dataclass(frozen=True)
class StoredFile:
    """Fichier relu depuis le stockage avec ses informations."""

    data: bytes
    version: DocumentVersionOut


async def read_version_file(
    session: AsyncSession, storage: FileStorage, user: CurrentUser, version_id: uuid.UUID
) -> StoredFile:
    """Relit le fichier d'une version grâce à sa clé de stockage (lien fichier ↔ informations)."""
    version = await session.get(DocumentVersion, version_id)
    document = await _load_document(session, version.document_id) if version else None
    if version is None or document is None or not await _can_read(session, user, document):
        raise AppError(ErrorCode.NOT_FOUND)
    return StoredFile(data=await storage.get(version.storage_path), version=version_out(version))


# --- Écriture -----------------------------------------------------------------------------------


async def _insert_version(
    session: AsyncSession,
    storage: FileStorage,
    user: CurrentUser,
    document: Document,
    checked: CheckedFile,
    meta: VersionCreate | DocumentCreate,
    language: str,
    stored_keys: list[str],
) -> tuple[DocumentVersion, uuid.UUID]:
    """Dans la transaction courante (document verrouillé) : contrôle de doublon, dépôt du
    fichier, ligne `document_version` (draft) et changement SA-48. Renvoie (version, job)."""
    duplicate = await session.scalar(
        select(DocumentVersion).where(
            DocumentVersion.document_id == document.id,
            DocumentVersion.content_sha256 == checked.sha256,
        )
    )
    if duplicate is not None:
        raise AppError(
            ErrorCode.CONFLICT,
            message="Ce fichier est identique à une version déjà déposée.",
            details={
                "reason": "duplicate_content",
                "existing_version_id": str(duplicate.id),
                "existing_version": duplicate.version_number,
            },
        )
    number = (
        await session.scalar(
            select(func.coalesce(func.max(DocumentVersion.version_number), 0)).where(
                DocumentVersion.document_id == document.id
            )
        )
        or 0
    ) + 1
    version_id = uuid.uuid4()
    key = storage_key_for(document.id, version_id, checked.extension)

    # Le fichier est déposé en dernier, juste avant l'écriture de ses informations.
    await storage.put(key, checked.data, checked.mime_type)
    stored_keys.append(key)

    version = DocumentVersion(
        id=version_id,
        document_id=document.id,
        version_number=number,
        content_sha256=checked.sha256,
        storage_path=key,
        original_filename=checked.original_filename,
        mime_type=checked.mime_type,
        size_bytes=checked.size_bytes,
        language=language,
        change_note=meta.change_note,
        valid_from=meta.valid_from,
        valid_to=meta.valid_to,
        publication_status="draft",
        created_by=user.id,
    )
    session.add(version)
    await flush_or_translate(session)
    job = await record_document_change(
        session,
        document_version=version,
        operation="upsert",
        trigger="version_created",
        requested_by=user.id,
    )
    return version, job.id


async def _cleanup(storage: FileStorage, keys: list[str]) -> None:
    """Contrôle 7 : supprime les fichiers déposés par une transaction annulée."""
    for key in keys:
        try:
            await storage.delete(key)
        except Exception:  # le fichier restera orphelin : on le journalise sans masquer l'erreur
            logger.exception("Suppression impossible du fichier orphelin %s", key)


async def create_document(
    session: AsyncSession,
    storage: FileStorage,
    user: CurrentUser,
    meta: DocumentCreate,
    data: bytes,
    filename: str | None,
) -> UploadResult:
    """Importe un nouveau document : informations + version 1 (draft) + fichier stocké."""
    checked = check_file(data, filename)
    stored_keys: list[str] = []
    try:
        async with staff_transaction(session, user):
            institution_id = await _upload_institution(
                session,
                user,
                meta.institution_id,
                common="institution_id" in meta.model_fields_set and meta.institution_id is None,
            )
            programme_ids = await _check_programmes(session, meta.programme_ids, institution_id)
            document = Document(
                id=uuid.uuid4(),
                code=meta.code or f"DOC-{uuid.uuid4().hex[:12].upper()}",
                document_type=meta.doc_type,
                title_fr=meta.title,
                title_ar=meta.title_ar,
                description_fr=meta.description,
                institution_id=institution_id,
                owner_user_id=user.id,
                default_language=meta.language,
                created_by=user.id,
            )
            session.add(document)
            await flush_or_translate(session)
            session.add_all(
                DocumentProgramme(document_id=document.id, programme_id=pid)
                for pid in programme_ids
            )
            await flush_or_translate(session)
            version, job_id = await _insert_version(
                session, storage, user, document, checked, meta, meta.language, stored_keys
            )
            # Valeurs posées par la base (dates, index_status) relues avant la réponse.
            await session.refresh(document)
            await session.refresh(version)
            result = UploadResult(
                document=await document_out(session, document),
                version=version_out(version),
                sync_job_id=job_id,
            )
    except BaseException:
        await _cleanup(storage, stored_keys)
        raise
    return result


async def add_version(
    session: AsyncSession,
    storage: FileStorage,
    user: CurrentUser,
    document_id: uuid.UUID,
    meta: VersionCreate,
    data: bytes,
    filename: str | None,
) -> UploadResult:
    """Ajoute une nouvelle version (draft) à un document existant, avec son fichier."""
    checked = check_file(data, filename)
    if not user.roles & UPLOAD_ROLES:
        raise AppError(ErrorCode.FORBIDDEN)
    stored_keys: list[str] = []
    try:
        async with staff_transaction(session, user):
            # Verrou du document : sérialise les dépôts concurrents (numéro de version).
            document = await _load_document(session, document_id, for_update=True)
            if document is None or not await _can_read(session, user, document):
                raise AppError(ErrorCode.NOT_FOUND)
            if not await _can_upload_to(session, user, document):
                raise AppError(ErrorCode.FORBIDDEN, details={"reason": "out_of_scope"})
            if document.archived_at is not None:
                raise AppError(
                    ErrorCode.DOCUMENT_LOCKED,
                    message="Document retiré : il ne reçoit plus de nouvelle version.",
                    details={"reason": "document_archived"},
                )
            version, job_id = await _insert_version(
                session,
                storage,
                user,
                document,
                checked,
                meta,
                meta.language or document.default_language,
                stored_keys,
            )
            # Valeurs posées par la base (dates, index_status) relues avant la réponse.
            await session.refresh(document)
            await session.refresh(version)
            result = UploadResult(
                document=await document_out(session, document),
                version=version_out(version),
                sync_job_id=job_id,
            )
    except BaseException:
        await _cleanup(storage, stored_keys)
        raise
    return result


__all__ = [
    "ACCEPTED_MIME_TYPES",
    "DOCX_MIME",
    "PDF_MIME",
    "UPLOAD_ROLES",
    "CheckedFile",
    "StoredFile",
    "add_version",
    "check_file",
    "clean_filename",
    "create_document",
    "detect_mime_type",
    "document_out",
    "get_document",
    "list_versions",
    "read_version_file",
    "storage_key_for",
    "version_out",
]
