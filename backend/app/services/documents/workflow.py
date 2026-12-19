"""Cycle de vie des documents officiels (SA-41, story SA-40).

Ce module complète `core.py` (import d'un document, ajout d'une version) avec les opérations
du responsable : consulter et lister, **modifier** les informations, **publier** une version,
**retirer** un document, « supprimer » un brouillon. Aucune IA : règles déterministes.

Cycle d'une version (publication directe, décision du 2026-11-29) :

    (dépôt) → draft ──publier──▶ published ──(remplacée, retrait, échéance)──▶ archived
                 └──« supprimer »──────────────────────────────────────────▶ archived

Règles :

1. **Publier** (`publish_version`) : seule une version `draft` et déjà `indexed` (D-C) se
   publie ; le document ne doit pas être retiré. La version publiée précédente est archivée
   dans la même transaction et un changement `VERSION_ARCHIVED` (job `delete`) retire ses
   passages de l'index. Si la nouvelle version ne prend effet que plus tard (`valid_from`
   futur), l'ancienne reste publiée jusqu'à cette date (`valid_to` raccourci) : pas de trou
   dans l'information officielle ; la passe d'expiration (SA-50, `recovery.expire_versions`)
   l'archive à l'échéance et met en file le job `delete` (`trigger = expired`).
2. **Retirer** (`withdraw_document`) : `document.archived_at` posé, toutes les versions
   encore `draft` / `published` passent en `archived`, un job `delete` par version encore
   indexée (`record_document_withdrawal`). Le document ne reçoit plus rien ensuite.
3. **« Supprimer » un brouillon** (`discard_draft`) : jamais de suppression physique
   (décision 1 du brief B) ; la version est archivée et un job `delete` retire ses vecteurs.
   L'historique (`sync_job`, `status_history`) est conservé.
4. **Modifier** (`update_document`) : titre, titre arabe, description, catégorie, formations
   associées. `If-Match` obligatoire (ETag des informations, SA-5 §1.6). Le contenu d'une
   version est immuable : un nouveau fichier = une nouvelle version (`core.add_version`).

Droits (SA-5 §4, D-H, décisions 3 et 5 du brief B) :

| Opération | Qui |
|---|---|
| lire, lister | responsable IIT/ISB (son institution + documents communs), direction, admin |
| déposer, modifier, supprimer un brouillon | responsable (son institution + communs), admin |
| publier, retirer | responsable (son institution + communs), direction ; **jamais l'admin** |

Document hors périmètre → 404 (il n'existe pas pour l'appelant) ; rôle sans le droit → 403.
Chaque transition écrit `status_history` (`entity_type = document_version`, acteur staff,
`requires_human = true` pour la publication ; acteur `system` sans utilisateur pour
l'archivage à l'échéance).
"""

from __future__ import annotations

import hashlib
import json
import uuid
from datetime import date
from typing import Literal, Self

from pydantic import BaseModel, ConfigDict, Field, model_validator
from sqlalchemy import delete, exists, func, or_, select
from sqlalchemy.ext.asyncio import AsyncSession

from app.core.errors import AppError, ErrorCode
from app.core.security import CurrentUser, Role
from app.models import Document, DocumentProgramme, DocumentVersion, StatusHistory
from app.models.jobs import Job, SyncJob
from app.rag.components import indexing_wait_reason
from app.schemas.documents import DocType, DocumentOut, DocumentVersionOut
from app.services.catalogue.publication import LEAD_ROLES, lead_institution_ids, today_tunis
from app.services.catalogue.tx import flush_or_translate, staff_transaction
from app.services.documents.changes import (
    DocumentChange,
    record_change,
    record_document_withdrawal,
)
from app.services.documents.core import (
    GLOBAL_READER_ROLES,
    UPLOAD_ROLES,
    _can_read,
    _can_upload_to,
    _check_programmes,
    _load_document,
    document_out,
    version_out,
)

#: Rôles qui publient et retirent (D-H) : jamais l'admin.
PUBLISHER_ROLES: frozenset[Role] = LEAD_ROLES | {Role.DIRECTION}


# --- Schémas propres au cycle de vie ----------------------------------------------------------


class DocumentUpdate(BaseModel):
    """Modification des informations d'un document (au moins un champ)."""

    model_config = ConfigDict(extra="forbid", str_strip_whitespace=True)

    title: str | None = Field(default=None, min_length=3, max_length=300)
    title_ar: str | None = Field(default=None, max_length=300)
    description: str | None = Field(default=None, max_length=2000)
    doc_type: DocType | None = Field(default=None, description="Catégorie du document.")
    programme_ids: list[uuid.UUID] | None = Field(
        default=None, max_length=50, description="Formations associées (liste complète)."
    )

    @model_validator(mode="after")
    def _not_empty(self) -> Self:
        if not self.model_fields_set:
            raise ValueError("au moins un champ à modifier est attendu")
        for name in ("title", "doc_type", "programme_ids"):
            if name in self.model_fields_set and getattr(self, name) is None:
                raise ValueError(f"{name} ne peut pas être vidé")
        return self


class WithdrawRequest(BaseModel):
    """Retrait d'un document : motif facultatif, conservé dans l'historique des statuts."""

    model_config = ConfigDict(extra="forbid", str_strip_whitespace=True)

    reason: str | None = Field(default=None, max_length=1000)


class SyncJobRef(BaseModel):
    """Changement enregistré pour le worker (SA-48) : le suivre via `/staff/sync-jobs`."""

    id: uuid.UUID
    type: str
    operation: str
    document_version_id: uuid.UUID
    status: str


class VersionTransitionOut(BaseModel):
    """Version touchée par une publication (archivée, ou maintenue jusqu'à une date)."""

    id: uuid.UUID
    version: int
    publication_status: str
    valid_to: date | None


class PublishResult(BaseModel):
    """Résultat d'une publication (SA-5 : `version` + `previous_version`)."""

    version: DocumentVersionOut
    #: Version publiée précédente (la plus récente), archivée ou maintenue jusqu'au
    #: `valid_from` de la nouvelle.
    previous_version: VersionTransitionOut | None
    #: Toutes les versions publiées touchées par la publication.
    replaced_versions: list[VersionTransitionOut]
    #: Jobs `delete` des versions archivées (leurs passages quittent l'index).
    sync_jobs: list[SyncJobRef]


class WithdrawResult(BaseModel):
    """Résultat d'un retrait (SA-5 : `document` + `sync_job`)."""

    document: DocumentOut
    sync_jobs: list[SyncJobRef]


class DiscardResult(BaseModel):
    """Résultat de la « suppression » d'un brouillon (archivé, vecteurs retirés)."""

    version: DocumentVersionOut
    sync_job: SyncJobRef


DocumentStatusFilter = Literal["draft", "published", "archived"]


# --- Outils internes --------------------------------------------------------------------------


def _job_ref(job: Job, version_id: uuid.UUID) -> SyncJobRef:
    payload = job.payload or {}
    return SyncJobRef(
        id=job.id,
        type=job.job_type,
        operation=str(payload.get("operation", "")),
        document_version_id=version_id,
        status=job.status,
    )


def _transition(version: DocumentVersion) -> VersionTransitionOut:
    return VersionTransitionOut(
        id=version.id,
        version=version.version_number,
        publication_status=version.publication_status,
        valid_to=version.valid_to,
    )


def _history(
    version: DocumentVersion,
    from_status: str,
    to_status: str,
    user: CurrentUser,
    *,
    reason: str | None = None,
    requires_human: bool = False,
    metadata: dict | None = None,
) -> StatusHistory:
    return StatusHistory(
        entity_type="document_version",
        entity_id=version.id,
        from_status=from_status,
        to_status=to_status,
        actor_type="staff",
        actor_user_id=user.id,
        requires_human=requires_human,
        reason=reason,
        metadata_=metadata or {},
    )


async def _in_scope(session: AsyncSession, user: CurrentUser, document: Document) -> bool:
    """Responsable : son institution ou un document commun (décision 3)."""
    if not user.roles & LEAD_ROLES:
        return False
    return document.institution_id is None or document.institution_id in (
        await lead_institution_ids(session, user)
    )


async def _can_publish(session: AsyncSession, user: CurrentUser, document: Document) -> bool:
    """Publier / retirer : direction partout, responsable dans son périmètre, jamais l'admin."""
    if user.has_any_role(Role.DIRECTION):
        return True
    return await _in_scope(session, user, document)


async def _document_for(
    session: AsyncSession,
    user: CurrentUser,
    document_id: uuid.UUID,
    *,
    allowed_roles: frozenset[Role],
    for_update: bool = True,
) -> Document:
    """Document verrouillé, visible (sinon 404) et rôle autorisé (sinon 403)."""
    if not user.roles & allowed_roles:
        raise AppError(ErrorCode.FORBIDDEN)
    document = await _load_document(session, document_id, for_update=for_update)
    if document is None or not await _can_read(session, user, document):
        raise AppError(ErrorCode.NOT_FOUND)
    return document


def _ensure_active(document: Document) -> None:
    if document.archived_at is not None:
        raise AppError(
            ErrorCode.DOCUMENT_LOCKED,
            message="Document retiré : il ne peut plus être modifié.",
            details={"reason": "document_archived"},
        )


async def _version_of(
    session: AsyncSession, document: Document, version_id: uuid.UUID
) -> DocumentVersion:
    version = await session.scalar(
        select(DocumentVersion)
        .where(DocumentVersion.id == version_id, DocumentVersion.document_id == document.id)
        .with_for_update()
    )
    if version is None:
        raise AppError(ErrorCode.NOT_FOUND)
    return version


# --- ETag des informations (SA-5 §1.6) ----------------------------------------------------------


def document_etag(out: DocumentOut) -> str:
    """ETag faible calculé sur les informations modifiables et l'état du document.

    L'état d'indexation des versions n'y entre pas : le travail du worker ne périme pas
    l'ETag d'un responsable en train de modifier le titre.
    """
    state = {
        "title": out.title,
        "title_ar": out.title_ar,
        "description": out.description,
        "doc_type": out.doc_type,
        "institution_id": str(out.institution_id) if out.institution_id else None,
        "programme_ids": sorted(str(p) for p in out.programme_ids),
        "language": out.language,
        "publication_status": out.publication_status,
    }
    digest = hashlib.sha256(json.dumps(state, sort_keys=True).encode()).hexdigest()[:20]
    return f'W/"{digest}"'


def _check_if_match(out: DocumentOut, if_match: str | None) -> None:
    """428 si l'en-tête manque ; 412 s'il ne correspond plus aux informations actuelles."""
    if if_match is None or not if_match.strip():
        raise AppError(ErrorCode.PRECONDITION_REQUIRED)
    if if_match.strip() == "*":
        return
    current = document_etag(out)
    wanted = {part.strip().removeprefix("W/").strip('"') for part in if_match.split(",")}
    if current.removeprefix("W/").strip('"') not in wanted:
        raise AppError(ErrorCode.PRECONDITION_FAILED, details={"current_etag": current})


# --- Lecture ------------------------------------------------------------------------------------


async def get_document_with_etag(
    session: AsyncSession, user: CurrentUser, document_id: uuid.UUID
) -> tuple[DocumentOut, str]:
    """Un document, ses informations et son ETag (404 s'il est hors périmètre)."""
    document = await _load_document(session, document_id)
    if document is None or not await _can_read(session, user, document):
        raise AppError(ErrorCode.NOT_FOUND)
    out = await document_out(session, document)
    return out, document_etag(out)


async def list_documents(
    session: AsyncSession,
    user: CurrentUser,
    *,
    offset: int,
    limit: int,
    institution_id: uuid.UUID | None = None,
    common_only: bool = False,
    doc_type: str | None = None,
    programme_id: uuid.UUID | None = None,
    status: DocumentStatusFilter | None = None,
    q: str | None = None,
) -> tuple[list[DocumentOut], int]:
    """Documents visibles par l'appelant, du plus récemment modifié au plus ancien."""
    stmt = select(Document)
    if not user.roles & GLOBAL_READER_ROLES:
        if not user.roles & LEAD_ROLES:
            raise AppError(ErrorCode.FORBIDDEN)
        scope = await lead_institution_ids(session, user)
        stmt = stmt.where(
            or_(Document.institution_id.is_(None), Document.institution_id.in_(scope))
        )
    if common_only:
        stmt = stmt.where(Document.institution_id.is_(None))
    elif institution_id is not None:
        stmt = stmt.where(Document.institution_id == institution_id)
    if doc_type is not None:
        stmt = stmt.where(Document.document_type == doc_type)
    if programme_id is not None:
        stmt = stmt.where(
            exists().where(
                DocumentProgramme.document_id == Document.id,
                DocumentProgramme.programme_id == programme_id,
            )
        )
    if q:
        pattern = "%" + q.replace("\\", "\\\\").replace("%", r"\%").replace("_", r"\_") + "%"
        stmt = stmt.where(or_(Document.title_fr.ilike(pattern), Document.code.ilike(pattern)))
    if status is not None:
        has_published = exists().where(
            DocumentVersion.document_id == Document.id,
            DocumentVersion.publication_status == "published",
        )
        if status == "archived":
            stmt = stmt.where(Document.archived_at.is_not(None))
        elif status == "published":
            stmt = stmt.where(Document.archived_at.is_(None), has_published)
        else:
            stmt = stmt.where(Document.archived_at.is_(None), ~has_published)
    total = await session.scalar(select(func.count()).select_from(stmt.subquery())) or 0
    rows = await session.scalars(
        stmt.order_by(Document.updated_at.desc(), Document.id).offset(offset).limit(limit)
    )
    return [await document_out(session, d) for d in rows], total


# --- Modifier les informations -------------------------------------------------------------------


async def update_document(
    session: AsyncSession,
    user: CurrentUser,
    document_id: uuid.UUID,
    changes: DocumentUpdate,
    if_match: str | None,
) -> tuple[DocumentOut, str]:
    """Modifie titre, description, catégorie ou formations ; renvoie le document et son ETag."""
    async with staff_transaction(session, user):
        document = await _document_for(session, user, document_id, allowed_roles=UPLOAD_ROLES)
        if not await _can_upload_to(session, user, document):
            raise AppError(ErrorCode.FORBIDDEN, details={"reason": "out_of_scope"})
        _ensure_active(document)
        _check_if_match(await document_out(session, document), if_match)

        fields = changes.model_fields_set
        if "title" in fields:
            document.title_fr = changes.title  # type: ignore[assignment]
        if "title_ar" in fields:
            document.title_ar = changes.title_ar
        if "description" in fields:
            document.description_fr = changes.description
        if "doc_type" in fields:
            document.document_type = changes.doc_type  # type: ignore[assignment]
        if "programme_ids" in fields:
            ids = await _check_programmes(
                session, changes.programme_ids or [], document.institution_id
            )
            await session.execute(
                delete(DocumentProgramme).where(DocumentProgramme.document_id == document.id)
            )
            session.add_all(
                DocumentProgramme(document_id=document.id, programme_id=pid) for pid in ids
            )
        # La ligne `document` est toujours réécrite : `updated_at` suit aussi un changement
        # des seules formations.
        document.updated_at = func.now()  # type: ignore[assignment]
        await flush_or_translate(session)
        await session.refresh(document)
        out = await document_out(session, document)
    return out, document_etag(out)


# --- Publier une version -------------------------------------------------------------------------


async def publish_version(
    session: AsyncSession,
    user: CurrentUser,
    document_id: uuid.UUID,
    version_id: uuid.UUID,
) -> PublishResult:
    """Publie une version indexée ; la version publiée précédente est archivée (règle 1)."""
    async with staff_transaction(session, user):
        document = await _document_for(session, user, document_id, allowed_roles=PUBLISHER_ROLES)
        if not await _can_publish(session, user, document):
            raise AppError(ErrorCode.FORBIDDEN, details={"reason": "out_of_scope"})
        _ensure_active(document)
        version = await _version_of(session, document, version_id)
        if version.publication_status != "draft":
            raise AppError(
                ErrorCode.INVALID_STATUS_TRANSITION,
                details={
                    "current_status": version.publication_status,
                    "target_status": "published",
                    "allowed": [],
                },
            )
        if version.index_status != "indexed":
            wait_reason = await indexing_wait_reason(session)
            raise AppError(
                ErrorCode.NOT_INDEXED_YET,
                message=f"Publication impossible. {wait_reason}" if wait_reason else None,
                details={"index_status": version.index_status, "waiting_reason": wait_reason},
            )
        today = today_tunis()
        start = version.valid_from or today
        if version.valid_to is not None and version.valid_to <= max(start, today):
            raise AppError(
                ErrorCode.INVALID_STATUS_TRANSITION,
                message="La période de validité de cette version est déjà terminée.",
                details={"reason": "validity_ended", "valid_to": version.valid_to.isoformat()},
            )

        previous = (
            await session.scalars(
                select(DocumentVersion)
                .where(
                    DocumentVersion.document_id == document.id,
                    DocumentVersion.publication_status == "published",
                    DocumentVersion.id != version.id,
                )
                .order_by(DocumentVersion.version_number.desc())
                .with_for_update()
            )
        ).all()
        replaced: list[VersionTransitionOut] = []
        jobs: list[SyncJobRef] = []
        for old in previous:
            keeps_until_start = (
                start > today and old.valid_from is not None and old.valid_from < start
            )
            if keeps_until_start:
                # Remplacement planifié : l'ancienne reste officielle jusqu'à `start`.
                if old.valid_to is None or old.valid_to > start:
                    old.valid_to = start
                    session.add(
                        _history(
                            old,
                            "published",
                            "published",
                            user,
                            reason="Remplacement planifié par une version plus récente.",
                            metadata={"replaced_by": str(version.id), "valid_to": str(start)},
                        )
                    )
            else:
                old.publication_status = "archived"
                session.add(
                    _history(
                        old,
                        "published",
                        "archived",
                        user,
                        reason="Remplacée par une version publiée plus récente.",
                        metadata={"replaced_by": str(version.id)},
                    )
                )
                await flush_or_translate(session)
                job = await record_change(
                    session,
                    document_version=old,
                    change=DocumentChange.VERSION_ARCHIVED,
                    requested_by=user.id,
                )
                jobs.append(_job_ref(job, old.id))
            replaced.append(_transition(old))
        # Les anciennes versions sont écrites avant la nouvelle : l'exclusion « une seule
        # version publiée valide à une date » est vérifiée à chaque instruction.
        await flush_or_translate(session)

        version.publication_status = "published"
        version.valid_from = start
        version.published_by = user.id
        version.published_at = func.now()  # type: ignore[assignment]
        session.add(
            _history(
                version,
                "draft",
                "published",
                user,
                requires_human=True,
                metadata={"document_id": str(document.id)},
            )
        )
        document.updated_at = func.now()  # type: ignore[assignment]
        await flush_or_translate(session)
        await session.refresh(version)
        result = PublishResult(
            version=version_out(version),
            previous_version=replaced[0] if replaced else None,
            replaced_versions=replaced,
            sync_jobs=jobs,
        )
    return result


# --- Retirer un document -------------------------------------------------------------------------


async def withdraw_document(
    session: AsyncSession,
    user: CurrentUser,
    document_id: uuid.UUID,
    reason: str | None = None,
) -> WithdrawResult:
    """Retire un document : plus aucune version citable, passages supprimés (règle 2)."""
    async with staff_transaction(session, user):
        document = await _document_for(session, user, document_id, allowed_roles=PUBLISHER_ROLES)
        if not await _can_publish(session, user, document):
            raise AppError(ErrorCode.FORBIDDEN, details={"reason": "out_of_scope"})
        if document.archived_at is not None:
            raise AppError(
                ErrorCode.INVALID_STATUS_TRANSITION,
                message="Ce document est déjà retiré.",
                details={"current_status": "archived", "target_status": "archived"},
            )
        versions = (
            await session.scalars(
                select(DocumentVersion)
                .where(
                    DocumentVersion.document_id == document.id,
                    DocumentVersion.publication_status.in_(("draft", "published")),
                )
                .with_for_update()
            )
        ).all()
        for v in versions:
            session.add(_history(v, v.publication_status, "archived", user, reason=reason))
            v.publication_status = "archived"
        document.archived_at = func.now()  # type: ignore[assignment]
        await flush_or_translate(session)
        jobs = await record_document_withdrawal(
            session, document_id=document.id, requested_by=user.id
        )
        refs = []
        for job in jobs:
            sync = await session.get(SyncJob, job.id)
            assert sync is not None  # garanti par record_document_change (job + sync_job)
            refs.append(_job_ref(job, sync.document_version_id))
        await session.refresh(document)
        result = WithdrawResult(document=await document_out(session, document), sync_jobs=refs)
    return result


# --- « Supprimer » un brouillon ------------------------------------------------------------------


async def discard_draft(
    session: AsyncSession,
    user: CurrentUser,
    document_id: uuid.UUID,
    version_id: uuid.UUID,
) -> DiscardResult:
    """Archive un brouillon (jamais de suppression physique) et retire ses vecteurs (règle 3)."""
    async with staff_transaction(session, user):
        document = await _document_for(session, user, document_id, allowed_roles=UPLOAD_ROLES)
        if not await _can_upload_to(session, user, document):
            raise AppError(ErrorCode.FORBIDDEN, details={"reason": "out_of_scope"})
        version = await _version_of(session, document, version_id)
        if version.publication_status != "draft":
            raise AppError(
                ErrorCode.INVALID_STATUS_TRANSITION,
                message="Seul un brouillon peut être supprimé ; retirez le document sinon.",
                details={
                    "current_status": version.publication_status,
                    "target_status": "archived",
                    "reason": "only_draft_discardable",
                },
            )
        version.publication_status = "archived"
        session.add(_history(version, "draft", "archived", user, reason="Brouillon supprimé."))
        await flush_or_translate(session)
        job = await record_change(
            session,
            document_version=version,
            change=DocumentChange.VERSION_ARCHIVED,
            requested_by=user.id,
        )
        await session.refresh(version)
        result = DiscardResult(version=version_out(version), sync_job=_job_ref(job, version.id))
    return result


__all__ = [
    "PUBLISHER_ROLES",
    "DiscardResult",
    "DocumentStatusFilter",
    "DocumentUpdate",
    "PublishResult",
    "SyncJobRef",
    "VersionTransitionOut",
    "WithdrawRequest",
    "WithdrawResult",
    "discard_draft",
    "document_etag",
    "get_document_with_etag",
    "list_documents",
    "publish_version",
    "update_document",
    "withdraw_document",
]
