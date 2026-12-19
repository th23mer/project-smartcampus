"""Routes des équivalences (SA-70 à SA-72 ; contrat SA-5 §5.8, machine à états SA-3 P4).

Accès (SA-5 §4) : candidat sur **ses** demandes (P) ; responsables IIT/ISB sur leur institution
(S, jamais les brouillons) ; les autres rôles n'ont aucun accès. Les routes `/documents`,
`/subjects` et `/report` complètent le contrat pour SA-70 et SA-72.
"""

from __future__ import annotations

import uuid
from typing import Annotated
from urllib.parse import quote

from fastapi import APIRouter, Depends, File, Form, Header, Query, Request, Response, UploadFile
from fastapi import status as http
from sqlalchemy.ext.asyncio import AsyncSession

from app.api.v1.documents import (
    MULTIPART_OVERHEAD,
    BoundedUploadRoute,
    parse_metadata,
    read_upload,
)
from app.core.config import Settings, get_settings
from app.core.db import get_session
from app.core.errors import AppError, ErrorCode
from app.core.pagination import Page, PageParamsDep
from app.core.security import CurrentUserDep
from app.core.storage import FileStorage, get_storage
from app.schemas.common import ErrorResponse
from app.schemas.equivalences import (
    AnalysisAccepted,
    DocumentMetadata,
    EquivalenceCreate,
    EquivalenceDocumentOut,
    EquivalenceOut,
    EquivalencePatch,
    EquivalenceStatus,
    EquivalenceTransitionIn,
    LineDecisionIn,
    LineOut,
    ReportOut,
    SubjectsIn,
    SubjectsOut,
)
from app.services.equivalences import documents as docs
from app.services.equivalences import requests as svc
from app.services.equivalences.access import is_owner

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


CONFLICT = {409: _err("INVALID_STATUS_TRANSITION", "CONFLICT")}


class CandidateUploadRoute(BoundedUploadRoute):
    """Envoi borné à la taille des pièces candidats (10 Mo)."""

    @staticmethod
    def request_limit() -> int:
        return docs.MAX_DOCUMENT_BYTES + MULTIPART_OVERHEAD


router = APIRouter(
    prefix="/equivalence-requests",
    route_class=CandidateUploadRoute,
    tags=["Équivalences"],
    responses={401: _err("UNAUTHENTICATED"), 403: _err("FORBIDDEN"), 404: _err("NOT_FOUND")},
)


@router.post(
    "",
    status_code=http.HTTP_201_CREATED,
    response_model=EquivalenceOut,
    summary="Créer une demande d'équivalence (brouillon)",
    responses=CONFLICT,
)
async def create_request(
    data: EquivalenceCreate,
    user: CurrentUserDep,
    session: SessionDep,
    settings: SettingsDep,
    _idem: IdempotencyKey = None,
) -> EquivalenceOut:
    return await svc.create(session, settings, user, data)


@router.get("", response_model=Page[EquivalenceOut], summary="Lister les demandes d'équivalence")
async def list_requests(
    user: CurrentUserDep,
    session: SessionDep,
    settings: SettingsDep,
    params: PageParamsDep,
    status: Annotated[EquivalenceStatus | None, Query()] = None,
) -> Page[EquivalenceOut]:
    return await svc.list_(session, settings, user, params, status)


@router.get("/{request_id}", response_model=EquivalenceOut, summary="Lire une demande")
async def get_request(
    request_id: uuid.UUID, user: CurrentUserDep, session: SessionDep, settings: SettingsDep
) -> EquivalenceOut:
    """`analysis.state = waiting_for_model` : l'analyse attend un modèle (voir `reason`)."""
    return await svc.get(session, settings, user, request_id)


@router.patch(
    "/{request_id}",
    response_model=EquivalenceOut,
    summary="Modifier un brouillon ou compléter une demande",
    responses=CONFLICT,
)
async def update_request(
    request_id: uuid.UUID,
    data: EquivalencePatch,
    user: CurrentUserDep,
    session: SessionDep,
    settings: SettingsDep,
) -> EquivalenceOut:
    return await svc.update_draft(session, settings, user, request_id, data)


@router.post(
    "/{request_id}/transitions",
    response_model=EquivalenceOut,
    summary="Changer le statut d'une demande",
    responses=CONFLICT,
)
async def transition_request(
    request_id: uuid.UUID,
    data: EquivalenceTransitionIn,
    user: CurrentUserDep,
    session: SessionDep,
    settings: SettingsDep,
    _idem: IdempotencyKey = None,
) -> EquivalenceOut:
    """La décision finale est humaine et impossible tant qu'une ligne est `proposed`."""
    return await svc.transition(
        session, settings, user, request_id, data.target_status, data.reason
    )


@router.post(
    "/{request_id}/analysis",
    status_code=http.HTTP_202_ACCEPTED,
    response_model=AnalysisAccepted,
    summary="Relancer l'analyse automatique",
    responses=CONFLICT,
)
async def restart_analysis(
    request_id: uuid.UUID,
    user: CurrentUserDep,
    session: SessionDep,
    settings: SettingsDep,
    _idem: IdempotencyKey = None,
) -> AnalysisAccepted:
    """409 `CONFLICT` si aucun modèle n'est disponible : le dossier ne change pas d'état."""
    return await svc.restart_analysis(session, settings, user, request_id)


# --- Pièces --------------------------------------------------------------------------------------


@router.post(
    "/{request_id}/documents",
    status_code=http.HTTP_201_CREATED,
    response_model=EquivalenceDocumentOut,
    summary="Déposer un relevé ou un descriptif (PDF, 10 Mo max)",
    responses={
        **CONFLICT,
        413: _err("PAYLOAD_TOO_LARGE"),
        415: _err("UNSUPPORTED_MEDIA_TYPE"),
    },
)
async def add_document(
    request: Request,
    request_id: uuid.UUID,
    file: Annotated[UploadFile, File(description="Fichier PDF.")],
    metadata: Annotated[str, Form(description='JSON : {"doc_type": "transcript" | "syllabus"}.')],
    user: CurrentUserDep,
    session: SessionDep,
    settings: SettingsDep,
    storage: StorageDep,
    _idem: IdempotencyKey = None,
) -> EquivalenceDocumentOut:
    """La lecture automatique part en file ; son résultat est une proposition à confirmer."""
    if not is_owner(user):
        raise AppError(ErrorCode.FORBIDDEN)
    data, filename, raw = await read_upload(request, file, metadata, docs.MAX_DOCUMENT_BYTES)
    meta = parse_metadata(raw, DocumentMetadata, required=True)
    return await docs.add_document(
        session, storage, settings, user, request_id, meta.doc_type, data, filename
    )


@router.get(
    "/{request_id}/documents",
    response_model=list[EquivalenceDocumentOut],
    summary="Lister les pièces d'une demande",
)
async def list_documents(
    request_id: uuid.UUID, user: CurrentUserDep, session: SessionDep, settings: SettingsDep
) -> list[EquivalenceDocumentOut]:
    return await docs.list_documents(session, settings, user, request_id)


@router.get(
    "/{request_id}/documents/{document_id}",
    response_model=EquivalenceDocumentOut,
    summary="Lire une pièce et les matières proposées par la lecture automatique",
)
async def get_document(
    request_id: uuid.UUID,
    document_id: uuid.UUID,
    user: CurrentUserDep,
    session: SessionDep,
    settings: SettingsDep,
) -> EquivalenceDocumentOut:
    return await docs.get_document(session, settings, user, request_id, document_id)


@router.get(
    "/{request_id}/documents/{document_id}/content",
    summary="Télécharger une pièce",
    response_class=Response,
)
async def download_document(
    request_id: uuid.UUID,
    document_id: uuid.UUID,
    user: CurrentUserDep,
    session: SessionDep,
    storage: StorageDep,
) -> Response:
    row, data = await docs.read_document(session, storage, user, request_id, document_id)
    name = quote(row.original_filename)
    return Response(
        content=data,
        media_type=row.mime_type,
        headers={
            "Content-Disposition": f"attachment; filename*=UTF-8''{name}",
            "X-Content-Type-Options": "nosniff",
            "Cache-Control": "private, no-store",
        },
    )


@router.delete(
    "/{request_id}/documents/{document_id}",
    status_code=http.HTTP_204_NO_CONTENT,
    summary="Retirer une pièce pas encore envoyée",
    responses={409: _err("DOCUMENT_LOCKED")},
)
async def delete_document(
    request_id: uuid.UUID,
    document_id: uuid.UUID,
    user: CurrentUserDep,
    session: SessionDep,
    storage: StorageDep,
) -> None:
    await docs.delete_document(session, storage, user, request_id, document_id)


# --- Matières, lignes et rapport -----------------------------------------------------------------


@router.get(
    "/{request_id}/subjects", response_model=SubjectsOut, summary="Lire les matières du candidat"
)
async def get_subjects(
    request_id: uuid.UUID, user: CurrentUserDep, session: SessionDep
) -> SubjectsOut:
    return await svc.get_subjects(session, user, request_id)


@router.put(
    "/{request_id}/subjects",
    response_model=SubjectsOut,
    summary="Enregistrer les matières relues et confirmées par le candidat",
    responses=CONFLICT,
)
async def put_subjects(
    request_id: uuid.UUID, data: SubjectsIn, user: CurrentUserDep, session: SessionDep
) -> SubjectsOut:
    """Saisie manuelle ou lignes lues dans une pièce : `confirmed: true` est obligatoire."""
    return await svc.put_subjects(session, user, request_id, data)


@router.get(
    "/{request_id}/lines", response_model=Page[LineOut], summary="Lignes matière par matière"
)
async def list_lines(
    request_id: uuid.UUID, user: CurrentUserDep, session: SessionDep, params: PageParamsDep
) -> Page[LineOut]:
    """Le candidat n'y a accès qu'après la décision (SA-5 D24)."""
    return await svc.lines(session, user, request_id, params)


@router.patch(
    "/{request_id}/lines/{line_id}",
    response_model=LineOut,
    summary="Décider une ligne (responsable)",
    responses=CONFLICT,
)
async def decide_line(
    request_id: uuid.UUID,
    line_id: uuid.UUID,
    data: LineDecisionIn,
    user: CurrentUserDep,
    session: SessionDep,
) -> LineOut:
    return await svc.decide_line(session, user, request_id, line_id, data)


@router.get(
    "/{request_id}/report",
    response_model=ReportOut,
    summary="Rapport enregistré : taux indicatif et matières manquantes",
)
async def get_report(request_id: uuid.UUID, user: CurrentUserDep, session: SessionDep) -> ReportOut:
    return await svc.report(session, user, request_id)
