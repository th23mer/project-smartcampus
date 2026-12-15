"""API de gestion des documents officiels (SA-41, story SA-40 ; contrat SA-5 §5.11).

Routes staff sous `/staff/documents` (préfixe staff du projet, comme `/staff/catalogue` et
`/staff/sync-jobs`) :

| Méthode | Chemin | Action | Rôles (SA-5 §4, décisions 3 et 5) |
|---|---|---|---|
| GET | `` | lister | IIT (S), ISB (S), Dir., Adm. |
| POST | `` | ajouter un document (fichier + informations) | IIT (S), ISB (S), Adm. |
| GET | `/{id}` | consulter ses informations (+ ETag) | IIT (S), ISB (S), Dir., Adm. |
| PATCH | `/{id}` | modifier titre, catégorie, formations (If-Match) | IIT (S), ISB (S), Adm. |
| GET | `/{id}/versions` | historique des versions | IIT (S), ISB (S), Dir., Adm. |
| POST | `/{id}/versions` | ajouter une nouvelle version | IIT (S), ISB (S), Adm. |
| POST | `/{id}/versions/{vid}/publish` | publier une version | IIT (S), ISB (S), Dir. |
| DELETE | `/{id}/versions/{vid}` | « supprimer » un brouillon (archivé) | IIT (S), ISB (S), Adm. |
| POST | `/{id}/archive` | retirer le document | IIT (S), ISB (S), Dir. |
| GET | `/{id}/versions/{vid}/content` | télécharger le fichier | IIT (S), ISB (S), Dir., Adm. |

S = son institution et les documents communs ; hors périmètre → 404. Le responsable
entretiens n'a pas accès à ces routes (écart avec SA-5 « Entr. (L) », voir le livrable).

Envoi des fichiers : `multipart/form-data` avec la partie `file` (PDF ou DOCX) et la partie
`metadata` (JSON). **La taille est contrôlée avant toute lecture en mémoire** : en-tête
`Content-Length` refusé au-delà de la limite (413), puis lecture du flux par morceaux
interrompue dès que la limite est dépassée. Le reste (type sur le contenu, empreinte,
doublon, stockage) est fait par `services/documents/core.py`.
"""

from __future__ import annotations

import email.policy
import json
import uuid
from dataclasses import dataclass
from email.message import Message
from email.parser import BytesHeaderParser
from typing import Annotated, Any, Literal
from urllib.parse import quote

from fastapi import APIRouter, Body, Depends, Header, Query, Request, Response, status
from pydantic import BaseModel, ValidationError
from sqlalchemy.ext.asyncio import AsyncSession

from app.core.db import get_session
from app.core.errors import AppError, ErrorCode
from app.core.pagination import Page, PageParamsDep
from app.core.security import CurrentUser, Role, require_roles
from app.core.storage import FileStorage, get_storage
from app.models.documents import MAX_FILE_BYTES
from app.schemas.common import ErrorResponse
from app.schemas.documents import (
    DocType,
    DocumentCreate,
    DocumentOut,
    DocumentVersionOut,
    UploadResult,
    VersionCreate,
)
from app.services.documents import core
from app.services.documents import workflow as wf

SessionDep = Annotated[AsyncSession, Depends(get_session)]
StorageDep = Annotated[FileStorage, Depends(get_storage)]

#: Lecture (SA-5 §4 sans « Entr. (L) » : voir la docstring).
READERS = (Role.IIT_ACADEMIC_LEAD, Role.ISB_ACADEMIC_LEAD, Role.DIRECTION, Role.PLATFORM_ADMIN)
#: Dépôt, modification, suppression d'un brouillon (la direction ne dépose pas).
AUTHORS = (Role.IIT_ACADEMIC_LEAD, Role.ISB_ACADEMIC_LEAD, Role.PLATFORM_ADMIN)
#: Publication et retrait (D-H : jamais l'admin).
PUBLISHERS = (Role.IIT_ACADEMIC_LEAD, Role.ISB_ACADEMIC_LEAD, Role.DIRECTION)

ReaderDep = Annotated[CurrentUser, Depends(require_roles(*READERS))]
AuthorDep = Annotated[CurrentUser, Depends(require_roles(*AUTHORS))]
PublisherDep = Annotated[CurrentUser, Depends(require_roles(*PUBLISHERS))]

IdempotencyKey = Annotated[
    str | None,
    Header(
        alias="Idempotency-Key",
        description="UUID client (SA-5 §1.6) : même clé + même requête = réponse rejouée.",
    ),
]
IfMatch = Annotated[
    str | None,
    Header(alias="If-Match", description="ETag reçu à la lecture du document (SA-5 §1.6)."),
]

#: Marge pour les en-têtes multipart et la partie `metadata` au-delà du fichier lui-même.
MULTIPART_OVERHEAD = 64 * 1024
#: Taille maximale de la partie `metadata` (JSON).
MAX_METADATA_BYTES = 16 * 1024


def max_request_bytes() -> int:
    """Taille maximale d'une requête d'envoi (fichier de 50 Mo + marge multipart)."""
    return MAX_FILE_BYTES + MULTIPART_OVERHEAD


def _err(*codes: str) -> dict:
    return {"model": ErrorResponse, "description": " / ".join(codes)}


router = APIRouter(
    prefix="/staff/documents",
    tags=["Documents officiels : gestion (staff)"],
    responses={401: _err("UNAUTHENTICATED"), 403: _err("FORBIDDEN"), 404: _err("NOT_FOUND")},
)

UPLOAD_ERRORS: dict[int | str, dict] = {
    409: _err("CONFLICT (contenu identique déjà déposé)", "DOCUMENT_LOCKED"),
    413: _err("PAYLOAD_TOO_LARGE"),
    415: _err("UNSUPPORTED_MEDIA_TYPE"),
}


def _multipart_body(metadata_schema: str, required_metadata: bool) -> dict[str, Any]:
    """Documentation OpenAPI du corps multipart (lu à la main pour borner sa taille)."""
    required = ["file", "metadata"] if required_metadata else ["file"]
    return {
        "requestBody": {
            "required": True,
            "content": {
                "multipart/form-data": {
                    "schema": {
                        "type": "object",
                        "required": required,
                        "properties": {
                            "file": {
                                "type": "string",
                                "format": "binary",
                                "description": "Fichier PDF ou DOCX (50 Mo max).",
                            },
                            "metadata": {
                                "type": "string",
                                "description": f"JSON conforme au schéma `{metadata_schema}`.",
                            },
                        },
                    },
                    "encoding": {"metadata": {"contentType": "application/json"}},
                }
            },
        }
    }


# --- Lecture bornée du corps multipart ----------------------------------------------------------


def _too_large(limit: int, size: int | None = None) -> AppError:
    details: dict[str, Any] = {"max_bytes": limit}
    if size is not None:
        details["size_bytes"] = size
    return AppError(
        ErrorCode.PAYLOAD_TOO_LARGE,
        message="La requête dépasse la taille maximale autorisée (fichier de 50 Mo).",
        details=details,
    )


def _invalid_multipart(issue: str, field: str = "body") -> AppError:
    return AppError(
        ErrorCode.VALIDATION_ERROR,
        message="Envoi multipart invalide.",
        details=[{"field": field, "issue": issue, "location": "body"}],
    )


@dataclass(frozen=True)
class FormPart:
    """Une partie d'un envoi multipart : nom d'origine (fichier) et contenu brut."""

    filename: str | None
    data: bytes


def parse_multipart(body: bytes, content_type: str) -> dict[str, FormPart]:
    """Découpe un corps `multipart/form-data` (RFC 7578) **déjà borné en taille**.

    Bibliothèque standard seulement (aucune dépendance ajoutée) : découpage exact par la
    frontière, en-têtes de chaque partie lus par `email` (paramètres `name`, `filename`).
    Seules les parties `file` et `metadata` sont acceptées, chacune une fois.
    """
    header = Message()
    header["content-type"] = content_type
    boundary = header.get_param("boundary")
    if not isinstance(boundary, str) or not boundary:
        raise _invalid_multipart("boundary_missing")
    delimiter = b"\r\n--" + boundary.encode("latin-1")
    chunks = (b"\r\n" + body).split(delimiter)
    if len(chunks) < 2 or not chunks[-1].startswith(b"--"):
        raise _invalid_multipart("multipart_truncated")
    parts: dict[str, FormPart] = {}
    for chunk in chunks[1:-1]:
        head, sep, content = chunk.partition(b"\r\n\r\n")
        if not sep:
            raise _invalid_multipart("part_headers_missing")
        headers = BytesHeaderParser(policy=email.policy.HTTP).parsebytes(
            head.lstrip(b" \t").removeprefix(b"\r\n") + b"\r\n\r\n"
        )
        name = headers.get_param("name", header="content-disposition")
        if name not in ("file", "metadata"):
            raise _invalid_multipart("unknown_part", field=str(name))
        if name in parts:
            raise _invalid_multipart("duplicate_part", field=str(name))
        parts[str(name)] = FormPart(filename=headers.get_filename(), data=content)
    return parts


async def read_upload(request: Request) -> tuple[bytes, str | None, str | None]:
    """Lit `file` et `metadata` d'un envoi multipart **sans dépasser la limite en mémoire**.

    1. `Content-Length` annoncé au-delà de la limite → 413 sans rien lire ;
    2. lecture du flux par morceaux, interrompue (413) dès que la limite est dépassée
       (envoi « chunked » sans `Content-Length`) ;
    3. découpage du corps borné (`parse_multipart`).

    Renvoie (contenu du fichier, nom d'origine, texte JSON de `metadata` ou None).
    """
    limit = max_request_bytes()
    content_type = request.headers.get("content-type", "")
    if not content_type.startswith("multipart/form-data"):
        raise AppError(
            ErrorCode.UNSUPPORTED_MEDIA_TYPE,
            message="Envoyez le fichier en multipart/form-data (parties `file` et `metadata`).",
            details={"accepted": ["multipart/form-data"]},
        )
    declared = request.headers.get("content-length")
    if declared is not None and declared.isdigit() and int(declared) > limit:
        raise _too_large(limit, int(declared))

    body = bytearray()
    async for chunk in request.stream():
        body += chunk
        if len(body) > limit:
            raise _too_large(limit)
    parts = parse_multipart(bytes(body), content_type)
    del body

    file_part = parts.get("file")
    if file_part is None:
        raise AppError(
            ErrorCode.VALIDATION_ERROR,
            message="La partie `file` est obligatoire.",
            details=[{"field": "file", "issue": "missing", "location": "body"}],
        )
    meta_part = parts.get("metadata")
    metadata = None
    if meta_part is not None:
        if len(meta_part.data) > MAX_METADATA_BYTES:
            raise _too_large(MAX_METADATA_BYTES, len(meta_part.data))
        metadata = meta_part.data.decode("utf-8", errors="replace")
    return file_part.data, file_part.filename, metadata


def parse_metadata[M: BaseModel](raw: str | None, model: type[M], *, required: bool) -> M:
    """Valide la partie `metadata` (JSON) avec le schéma Pydantic ; 422 au format SA-5."""
    if raw is None or not raw.strip():
        if required:
            raise AppError(
                ErrorCode.VALIDATION_ERROR,
                message="La partie `metadata` (JSON) est obligatoire.",
                details=[{"field": "metadata", "issue": "missing", "location": "body"}],
            )
        raw = "{}"
    try:
        payload = json.loads(raw)
    except ValueError as exc:
        raise AppError(
            ErrorCode.VALIDATION_ERROR,
            message="La partie `metadata` n'est pas un JSON valide.",
            details=[{"field": "metadata", "issue": "json_invalid", "location": "body"}],
        ) from exc
    try:
        return model.model_validate(payload)
    except ValidationError as exc:
        raise AppError(
            ErrorCode.VALIDATION_ERROR,
            details=[
                {
                    "field": ".".join(["metadata", *(str(p) for p in e["loc"])]),
                    "issue": e["type"],
                    "location": "body",
                }
                for e in exc.errors()
            ],
        ) from exc


# --- Lister, consulter ---------------------------------------------------------------------------


@router.get("", response_model=Page[DocumentOut], summary="Lister les documents officiels")
async def list_documents(
    session: SessionDep,
    user: ReaderDep,
    page: PageParamsDep,
    institution_id: Annotated[
        uuid.UUID | None, Query(description="Filtrer par institution.")
    ] = None,
    common: Annotated[bool, Query(description="Seulement les documents communs IIT/ISB.")] = False,
    doc_type: Annotated[DocType | None, Query(description="Catégorie.")] = None,
    programme_id: Annotated[uuid.UUID | None, Query(description="Formation associée.")] = None,
    status_: Annotated[
        Literal["draft", "published", "archived"] | None,
        Query(alias="status", description="Statut du document."),
    ] = None,
    q: Annotated[
        str | None, Query(max_length=100, description="Recherche dans le titre ou le code.")
    ] = None,
) -> Page[DocumentOut]:
    items, total = await wf.list_documents(
        session,
        user,
        offset=page.offset,
        limit=page.limit,
        institution_id=institution_id,
        common_only=common,
        doc_type=doc_type,
        programme_id=programme_id,
        status=status_,
        q=q,
    )
    return Page[DocumentOut].build(items, total, page)


@router.post(
    "",
    status_code=status.HTTP_201_CREATED,
    response_model=UploadResult,
    summary="Ajouter un document (fichier + informations, version 1 en brouillon)",
    responses=UPLOAD_ERRORS,
    openapi_extra=_multipart_body("DocumentCreate", required_metadata=True),
)
async def create_document(
    request: Request,
    session: SessionDep,
    storage: StorageDep,
    user: AuthorDep,
    response: Response,
    _key: IdempotencyKey = None,
) -> UploadResult:
    """La version 1 naît en `draft` et part tout de suite à l'indexation (D-C) ; elle n'est
    citée par l'agent qu'une fois publiée. `institution_id` absent : l'institution du
    responsable ; `institution_id: null` explicite : document commun IIT/ISB."""
    data, filename, raw = await read_upload(request)
    meta = parse_metadata(raw, DocumentCreate, required=True)
    result = await core.create_document(session, storage, user, meta, data, filename)
    response.headers["Location"] = f"{request.url.path}/{result.document.id}"
    response.headers["ETag"] = wf.document_etag(result.document)
    return result


@router.get(
    "/{document_id}",
    response_model=DocumentOut,
    summary="Consulter un document et ses informations",
)
async def get_document(
    document_id: uuid.UUID, session: SessionDep, user: ReaderDep, response: Response
) -> DocumentOut:
    out, etag = await wf.get_document_with_etag(session, user, document_id)
    response.headers["ETag"] = etag
    return out


@router.patch(
    "/{document_id}",
    response_model=DocumentOut,
    summary="Modifier les informations d'un document (titre, catégorie, formations)",
    responses={
        409: _err("DOCUMENT_LOCKED"),
        412: _err("PRECONDITION_FAILED"),
        428: _err("PRECONDITION_REQUIRED"),
    },
)
async def update_document(
    document_id: uuid.UUID,
    changes: Annotated[wf.DocumentUpdate, Body()],
    session: SessionDep,
    user: AuthorDep,
    response: Response,
    if_match: IfMatch = None,
) -> DocumentOut:
    """Le fichier d'une version ne change jamais : pour un nouveau contenu, ajouter une
    version. Les formations envoyées remplacent la liste actuelle."""
    out, etag = await wf.update_document(session, user, document_id, changes, if_match)
    response.headers["ETag"] = etag
    return out


@router.post(
    "/{document_id}/archive",
    status_code=status.HTTP_202_ACCEPTED,
    response_model=wf.WithdrawResult,
    summary="Retirer un document (plus jamais cité, passages supprimés de l'index)",
    responses={409: _err("INVALID_STATUS_TRANSITION")},
)
async def withdraw_document(
    document_id: uuid.UUID,
    session: SessionDep,
    user: PublisherDep,
    body: Annotated[wf.WithdrawRequest | None, Body()] = None,
    _key: IdempotencyKey = None,
) -> wf.WithdrawResult:
    """202 : le retrait est immédiat pour l'agent (la vue `v_searchable_chunk` exclut le
    document) ; la suppression des passages est faite ensuite par le worker."""
    reason = body.reason if body else None
    return await wf.withdraw_document(session, user, document_id, reason)


# --- Versions ------------------------------------------------------------------------------------


@router.get(
    "/{document_id}/versions",
    response_model=Page[DocumentVersionOut],
    summary="Historique des versions et état d'indexation",
)
async def list_versions(
    document_id: uuid.UUID, session: SessionDep, user: ReaderDep, page: PageParamsDep
) -> Page[DocumentVersionOut]:
    """De la plus récente à la plus ancienne (enveloppe paginée SA-5 §1.5)."""
    versions = await core.list_versions(session, user, document_id)
    return Page[DocumentVersionOut].build(
        versions[page.offset : page.offset + page.limit], len(versions), page
    )


@router.post(
    "/{document_id}/versions",
    status_code=status.HTTP_201_CREATED,
    response_model=UploadResult,
    summary="Ajouter une nouvelle version (brouillon) avec son fichier",
    responses=UPLOAD_ERRORS,
    openapi_extra=_multipart_body("VersionCreate", required_metadata=False),
)
async def add_version(
    document_id: uuid.UUID,
    request: Request,
    session: SessionDep,
    storage: StorageDep,
    user: AuthorDep,
    response: Response,
    _key: IdempotencyKey = None,
) -> UploadResult:
    data, filename, raw = await read_upload(request)
    meta = parse_metadata(raw, VersionCreate, required=False)
    result = await core.add_version(session, storage, user, document_id, meta, data, filename)
    response.headers["Location"] = f"{request.url.path}/{result.version.id}"
    return result


@router.post(
    "/{document_id}/versions/{version_id}/publish",
    response_model=wf.PublishResult,
    summary="Publier une version (la version publiée précédente est archivée)",
    responses={
        409: _err(
            "INVALID_STATUS_TRANSITION", "NOT_INDEXED_YET", "VALIDITY_OVERLAP", "DOCUMENT_LOCKED"
        )
    },
)
async def publish_version(
    document_id: uuid.UUID,
    version_id: uuid.UUID,
    session: SessionDep,
    user: PublisherDep,
    _key: IdempotencyKey = None,
) -> wf.PublishResult:
    """Décision humaine (HITL) : l'auteur, un responsable du périmètre ou la direction ;
    jamais l'admin. Refusée tant que la version n'est pas indexée (D-C)."""
    return await wf.publish_version(session, user, document_id, version_id)


@router.delete(
    "/{document_id}/versions/{version_id}",
    response_model=wf.DiscardResult,
    summary="« Supprimer » un brouillon (archivé, jamais effacé ; vecteurs retirés)",
    responses={409: _err("INVALID_STATUS_TRANSITION")},
)
async def discard_draft(
    document_id: uuid.UUID,
    version_id: uuid.UUID,
    session: SessionDep,
    user: AuthorDep,
) -> wf.DiscardResult:
    return await wf.discard_draft(session, user, document_id, version_id)


@router.get(
    "/{document_id}/versions/{version_id}/content",
    summary="Télécharger le fichier d'une version",
    response_class=Response,
    responses={
        200: {
            "description": "Fichier (Content-Disposition: attachment).",
            "content": {mime: {} for mime in core.ACCEPTED_MIME_TYPES},
        }
    },
)
async def download_version(
    document_id: uuid.UUID,
    version_id: uuid.UUID,
    session: SessionDep,
    storage: StorageDep,
    user: ReaderDep,
) -> Response:
    stored = await core.read_version_file(session, storage, user, version_id)
    if stored.version.document_id != document_id:
        raise AppError(ErrorCode.NOT_FOUND)
    name = stored.version.file_name
    ascii_name = name.encode("ascii", "ignore").decode().replace('"', "") or "document"
    return Response(
        content=stored.data,
        media_type=stored.version.mime_type,
        headers={
            "Content-Disposition": (
                f"attachment; filename=\"{ascii_name}\"; filename*=UTF-8''{quote(name)}"
            ),
            "X-Content-Type-Options": "nosniff",
            "Cache-Control": "private, no-store",
        },
    )
