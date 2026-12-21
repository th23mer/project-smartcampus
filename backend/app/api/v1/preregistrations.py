"""Routes des pré-inscriptions (SA-74 ; contrat SA-5 §5.6, machine à états SA-3 P3).

Accès (SA-5 §4) : candidat sur **ses** dossiers (P) ; responsables IIT/ISB sur leur
institution (S, hors brouillons) ; responsable entretiens à partir de `interview_stage` (S) ;
direction : liste seulement (L). `Idempotency-Key` obligatoire sur la création et les
transitions (middleware commun).
"""

from __future__ import annotations

import uuid
from typing import Annotated
from urllib.parse import quote

from fastapi import (
    APIRouter,
    Depends,
    File,
    Form,
    Header,
    Query,
    Request,
    Response,
    UploadFile,
    status,
)
from sqlalchemy.ext.asyncio import AsyncSession

from app.api.v1.documents import (
    MULTIPART_OVERHEAD,
    BoundedUploadRoute,
    parse_metadata,
    read_upload,
)
from app.core.config import Settings, get_settings
from app.core.db import get_session
from app.core.pagination import Page, PageParamsDep
from app.core.security import CurrentUserDep
from app.core.storage import FileStorage, get_storage
from app.schemas.admission import EligibilityResult
from app.schemas.catalogue_common import AcademicYear
from app.schemas.common import ErrorResponse
from app.schemas.preregistrations import (
    PreregistrationCreate,
    PreregistrationDocumentMetadata,
    PreregistrationDocumentOut,
    PreregistrationDocumentsOut,
    PreregistrationOut,
    PreregistrationPatch,
    PreregistrationStatus,
    TransitionIn,
    TransitionOut,
)
from app.services import preregistration_documents as docs
from app.services import preregistrations as svc
from app.services.candidate_profile import ensure_candidate


class CandidateUploadRoute(BoundedUploadRoute):
    """Envoi borné à la taille des pièces candidats (10 Mo)."""

    @staticmethod
    def request_limit() -> int:
        return docs.MAX_DOCUMENT_BYTES + MULTIPART_OVERHEAD


router = APIRouter(
    prefix="/preregistrations", route_class=CandidateUploadRoute, tags=["Pré-inscriptions"]
)

SessionDep = Annotated[AsyncSession, Depends(get_session)]
SettingsDep = Annotated[Settings, Depends(get_settings)]
StorageDep = Annotated[FileStorage, Depends(get_storage)]
IdempotencyKey = Annotated[
    str | None,
    Header(
        alias="Idempotency-Key",
        description="UUID client, obligatoire (SA-5 §1.6) ; géré par le middleware commun.",
    ),
]


def _err(*codes: str) -> dict:
    return {"model": ErrorResponse, "description": "Codes : " + ", ".join(codes)}


COMMON = {401: _err("UNAUTHENTICATED"), 403: _err("FORBIDDEN")}
NOT_FOUND = {404: _err("NOT_FOUND")}


@router.post(
    "",
    status_code=status.HTTP_201_CREATED,
    response_model=PreregistrationOut,
    summary="Créer une pré-inscription (brouillon)",
    responses={
        **COMMON,
        **NOT_FOUND,
        409: _err("CAMPAIGN_CLOSED", "DUPLICATE_PREREGISTRATION", "CONFLICT (profil manquant)"),
        422: _err("CONSENT_REQUIRED", "ACADEMIC_YEAR_REQUIRED", "VALIDATION_ERROR"),
    },
)
async def create_preregistration(
    data: PreregistrationCreate,
    user: CurrentUserDep,
    session: SessionDep,
    settings: SettingsDep,
    _idem: IdempotencyKey = None,
) -> PreregistrationOut:
    """Pré-remplie depuis le profil. L'éligibilité est calculée par le code et jointe au
    dossier ; elle ne bloque jamais la création (un refus est toujours humain)."""
    return await svc.create(session, settings, user, data)


@router.get(
    "",
    response_model=Page[PreregistrationOut],
    summary="Lister les pré-inscriptions",
    responses=COMMON,
)
async def list_preregistrations(
    user: CurrentUserDep,
    session: SessionDep,
    params: PageParamsDep,
    status_: Annotated[PreregistrationStatus | None, Query(alias="status")] = None,
    programme_id: Annotated[uuid.UUID | None, Query()] = None,
    academic_year: Annotated[AcademicYear | None, Query()] = None,
) -> Page[PreregistrationOut]:
    return await svc.list_(session, user, params, status_, programme_id, academic_year)


@router.get(
    "/{preregistration_id}",
    response_model=PreregistrationOut,
    summary="Lire une pré-inscription",
    responses={**COMMON, **NOT_FOUND},
)
async def read_preregistration(
    preregistration_id: uuid.UUID, user: CurrentUserDep, session: SessionDep
) -> PreregistrationOut:
    return await svc.get(session, user, preregistration_id)


@router.patch(
    "/{preregistration_id}",
    response_model=PreregistrationOut,
    summary="Modifier un brouillon ou compléter un dossier incomplet",
    responses={
        **COMMON,
        **NOT_FOUND,
        409: _err("INVALID_STATUS_TRANSITION", "CAMPAIGN_CLOSED", "DUPLICATE_PREREGISTRATION"),
    },
)
async def update_preregistration(
    preregistration_id: uuid.UUID,
    data: PreregistrationPatch,
    user: CurrentUserDep,
    session: SessionDep,
    settings: SettingsDep,
    _idem: IdempotencyKey = None,
) -> PreregistrationOut:
    return await svc.update_draft(session, settings, user, preregistration_id, data)


@router.post(
    "/{preregistration_id}/transitions",
    response_model=PreregistrationOut,
    summary="Changer le statut (soumettre, retirer, demander un complément, rejeter)",
    responses={
        **COMMON,
        **NOT_FOUND,
        409: _err("INVALID_STATUS_TRANSITION", "CAMPAIGN_CLOSED"),
        422: _err("VALIDATION_ERROR (motif obligatoire)"),
    },
)
async def transition_preregistration(
    preregistration_id: uuid.UUID,
    data: TransitionIn,
    user: CurrentUserDep,
    session: SessionDep,
    settings: SettingsDep,
    _idem: IdempotencyKey = None,
) -> PreregistrationOut:
    """`submitted` (candidat) lance aussitôt le contrôle de complétude : le dossier passe en
    `under_review` ou en `incomplete` avec la liste des manques (`last_transition.metadata`).
    `incomplete` et `rejected` (responsable IIT/ISB) exigent un motif ; `rejected` est une
    décision humaine tracée."""
    return await svc.transition(
        session, settings, user, preregistration_id, data.target_status, data.reason
    )


@router.get(
    "/{preregistration_id}/history",
    response_model=Page[TransitionOut],
    summary="Journal des transitions",
    responses={**COMMON, **NOT_FOUND},
)
async def preregistration_history(
    preregistration_id: uuid.UUID,
    user: CurrentUserDep,
    session: SessionDep,
    params: PageParamsDep,
) -> Page[TransitionOut]:
    return await svc.history(session, user, preregistration_id, params)


@router.get(
    "/{preregistration_id}/eligibility",
    response_model=EligibilityResult,
    summary="Éligibilité calculée (code, sources officielles)",
    responses={**COMMON, **NOT_FOUND},
)
async def preregistration_eligibility(
    preregistration_id: uuid.UUID, user: CurrentUserDep, session: SessionDep
) -> EligibilityResult:
    return await svc.eligibility(session, user, preregistration_id)


# --- Pièces : relevés de notes et diplôme --------------------------------------------------------


@router.post(
    "/{preregistration_id}/documents",
    status_code=status.HTTP_201_CREATED,
    response_model=PreregistrationDocumentOut,
    summary="Déposer un relevé de notes ou un diplôme (PDF, 10 Mo max)",
    responses={
        **COMMON,
        **NOT_FOUND,
        409: _err("INVALID_STATUS_TRANSITION", "CONFLICT (fichier déjà déposé)"),
        413: _err("PAYLOAD_TOO_LARGE"),
        415: _err("UNSUPPORTED_MEDIA_TYPE"),
    },
)
async def add_document(
    request: Request,
    preregistration_id: uuid.UUID,
    file: Annotated[UploadFile, File(description="Fichier PDF.")],
    metadata: Annotated[
        str,
        Form(description='JSON : {"doc_type": "bac_transcript" | "diploma" | "grade_transcript"}.'),
    ],
    user: CurrentUserDep,
    session: SessionDep,
    storage: StorageDep,
    _idem: IdempotencyKey = None,
) -> PreregistrationDocumentOut:
    """Le contrôle de complétude exige ces pièces ; leur contenu est vérifié par le responsable."""
    ensure_candidate(user)
    data, filename, raw = await read_upload(request, file, metadata, docs.MAX_DOCUMENT_BYTES)
    meta = parse_metadata(raw, PreregistrationDocumentMetadata, required=True)
    return await docs.add_document(
        session, storage, user, preregistration_id, meta.doc_type, data, filename
    )


@router.get(
    "/{preregistration_id}/documents",
    response_model=PreregistrationDocumentsOut,
    summary="Lister les pièces exigées et déposées",
    responses={**COMMON, **NOT_FOUND},
)
async def list_documents(
    preregistration_id: uuid.UUID, user: CurrentUserDep, session: SessionDep
) -> PreregistrationDocumentsOut:
    return await docs.list_documents(session, user, preregistration_id)


@router.get(
    "/{preregistration_id}/documents/{document_id}/content",
    summary="Télécharger une pièce",
    response_class=Response,
    responses={**COMMON, **NOT_FOUND},
)
async def download_document(
    preregistration_id: uuid.UUID,
    document_id: uuid.UUID,
    user: CurrentUserDep,
    session: SessionDep,
    storage: StorageDep,
) -> Response:
    row, data = await docs.read_document(session, storage, user, preregistration_id, document_id)
    return Response(
        content=data,
        media_type=row.mime_type,
        headers={
            "Content-Disposition": f"attachment; filename*=UTF-8''{quote(row.original_filename)}",
            "X-Content-Type-Options": "nosniff",
            "Cache-Control": "private, no-store",
        },
    )


@router.delete(
    "/{preregistration_id}/documents/{document_id}",
    status_code=status.HTTP_204_NO_CONTENT,
    summary="Retirer une pièce pas encore envoyée",
    responses={**COMMON, **NOT_FOUND, 409: _err("DOCUMENT_LOCKED")},
)
async def delete_document(
    preregistration_id: uuid.UUID,
    document_id: uuid.UUID,
    user: CurrentUserDep,
    session: SessionDep,
    storage: StorageDep,
) -> None:
    await docs.delete_document(session, storage, user, preregistration_id, document_id)
