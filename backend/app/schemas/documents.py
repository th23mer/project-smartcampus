"""Schémas des documents officiels (SA-42 ; contrat SA-5 §5.11, SA-14 §4.1 à §4.3).

Ce qu'on enregistre pour chaque fichier importé :

| Information demandée | Champ de l'API | Colonne PostgreSQL |
|---|---|---|
| titre | `title` (+ `title_ar`) | `document.title_fr` (+ `title_ar`) |
| catégorie | `doc_type` | `document.document_type` |
| formation associée | `programme_ids` | `document_programme` (lien N-N) |
| version | `version` | `document_version.version_number` |
| statut de publication | `publication_status` | `document_version.publication_status` |
| lien fichier ↔ informations | `storage_key`, `sha256` | `storage_path`, `content_sha256` |

Les valeurs de `doc_type` sont celles de la base (`enums.DOCUMENT_TYPE`) ; SA-5 donnait
l'exemple `guide`, la base dit `official_guide` (écart signalé, la base fait foi).
"""

from __future__ import annotations

import uuid
from datetime import date, datetime
from typing import Literal, Self

from pydantic import BaseModel, ConfigDict, Field, model_validator

from app.models import enums
from app.schemas.catalogue_common import PublicationStatus

#: Catégorie d'un document (`document.document_type`).
DocType = Literal["official_guide", "regulation", "brochure", "faq"]
#: Langue d'un document ou d'une version (SA-5 C2).
LangCode = Literal["fr", "aeb_arab", "aeb_latn", "ar", "en", "mixed", "unknown"]
#: État d'indexation d'une version (écrit uniquement par le worker, vague B).
IndexStatus = Literal["not_indexed", "indexing", "indexed", "failed", "removed"]

assert set(DocType.__args__) == set(enums.DOCUMENT_TYPE)  # type: ignore[attr-defined]
assert set(LangCode.__args__) == set(enums.LANG_CODE)  # type: ignore[attr-defined]
assert set(IndexStatus.__args__) == set(enums.INDEX_STATUS)  # type: ignore[attr-defined]


class _Validity(BaseModel):
    """Période de validité facultative d'une version `[valid_from, valid_to)` (valid_to exclu)."""

    valid_from: date | None = None
    valid_to: date | None = None
    change_note: str | None = Field(default=None, max_length=2000, description="Ce qui change.")

    @model_validator(mode="after")
    def _check_validity(self) -> Self:
        if self.valid_to and self.valid_from and self.valid_to <= self.valid_from:
            raise ValueError("valid_to doit être postérieure à valid_from")
        if self.valid_to and not self.valid_from:
            raise ValueError("valid_from est obligatoire quand valid_to est renseignée")
        return self


class DocumentCreate(_Validity):
    """Informations saisies à l'import d'un nouveau document (version 1 jointe)."""

    model_config = ConfigDict(extra="forbid", str_strip_whitespace=True)

    title: str = Field(min_length=3, max_length=300, description="Titre (français).")
    title_ar: str | None = Field(default=None, max_length=300)
    description: str | None = Field(default=None, max_length=2000)
    doc_type: DocType = Field(description="Catégorie du document.")
    institution_id: uuid.UUID | None = Field(
        default=None,
        description="Institution (IIT, ISB). Absente : celle du responsable ; commun = admin.",
    )
    programme_ids: list[uuid.UUID] = Field(
        default_factory=list, max_length=50, description="Formations associées."
    )
    language: LangCode = "fr"
    code: str | None = Field(
        default=None,
        pattern=r"^[A-Z0-9_-]{2,32}$",
        description="Clé métier (ex. GUIDE-LIC-INFO) ; générée si absente.",
    )


class VersionCreate(_Validity):
    """Informations d'une nouvelle version d'un document existant."""

    model_config = ConfigDict(extra="forbid", str_strip_whitespace=True)

    language: LangCode | None = Field(
        default=None, description="Langue de la version ; absente : celle du document."
    )


class VersionRef(BaseModel):
    """Version publiée courante (SA-5 `current_published_version`)."""

    id: uuid.UUID
    version: int
    valid_from: date | None
    valid_to: date | None


class DocumentVersionOut(BaseModel):
    """Une version : fichier stocké + informations (SA-5 §5.11)."""

    id: uuid.UUID
    document_id: uuid.UUID
    version: int
    file_name: str
    mime_type: str
    size_bytes: int
    sha256: str
    #: Clé de l'objet dans le stockage (MinIO) : le lien fichier ↔ informations.
    storage_key: str
    language: LangCode
    publication_status: PublicationStatus
    index_status: IndexStatus
    valid_from: date | None
    valid_to: date | None
    change_note: str | None
    uploaded_by: uuid.UUID
    published_by: uuid.UUID | None
    published_at: datetime | None
    created_at: datetime


class DocumentOut(BaseModel):
    """Un document et ses informations (SA-5 §5.11)."""

    id: uuid.UUID
    kind: Literal["official"] = "official"
    code: str
    title: str
    title_ar: str | None
    description: str | None
    doc_type: DocType
    institution_id: uuid.UUID | None
    programme_ids: list[uuid.UUID]
    language: LangCode
    #: Statut du document : `archived` s'il est retiré, `published` s'il a une version
    #: publiée, sinon `draft`.
    publication_status: PublicationStatus
    current_published_version: VersionRef | None
    latest_version: DocumentVersionOut | None
    created_at: datetime
    updated_at: datetime


class UploadResult(BaseModel):
    """Résultat d'un import : le document, la version créée et le job de synchronisation."""

    document: DocumentOut
    version: DocumentVersionOut
    #: Job `vector_sync` enregistré (SA-48) : indexation demandée dès le dépôt (D-C).
    sync_job_id: uuid.UUID


__all__ = [
    "DocType",
    "DocumentCreate",
    "DocumentOut",
    "DocumentVersionOut",
    "IndexStatus",
    "LangCode",
    "UploadResult",
    "VersionCreate",
    "VersionRef",
]
