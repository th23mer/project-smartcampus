"""Enregistrer les fichiers importés et leurs informations (SA-42, `services/documents/core.py`).

Base réelle db-test (transaction annulée à la fin de chaque test, fixtures de `tests/api`).
Stockage : `LocalFileStorage` dans un dossier temporaire ; un test de bout en bout utilise
MinIO (`minio-test`, marqueur `minio`, ignoré s'il ne répond pas). Fichiers fabriqués par le test.
"""

from __future__ import annotations

import io
import uuid
import zipfile
from collections.abc import AsyncIterator

import pytest
from sqlalchemy import func, select, update
from sqlalchemy.ext.asyncio import AsyncSession

from app.core.config import Settings
from app.core.errors import AppError, ErrorCode
from app.core.security import CurrentUser, Role
from app.core.storage import LocalFileStorage, MinioFileStorage, StorageError
from app.models import Document, DocumentProgramme, DocumentVersion
from app.models.documents import EmbeddingModel
from app.models.jobs import Job, SyncJob
from app.schemas.documents import DocumentCreate, VersionCreate
from app.services.documents import core
from app.services.documents.core import (
    DOCX_MIME,
    PDF_MIME,
    add_version,
    check_file,
    create_document,
    get_document,
    list_versions,
    read_version_file,
)
from tests.api.conftest import World

pytestmark = pytest.mark.db


def pdf(text: str = "guide") -> bytes:
    """PDF de test minimal (seule la signature compte pour le contrôle de type)."""
    return f"%PDF-1.7\n% document de test : {text}\n%%EOF\n".encode()


def docx(text: str = "reglement") -> bytes:
    buf = io.BytesIO()
    with zipfile.ZipFile(buf, "w") as z:
        z.writestr("[Content_Types].xml", "<Types/>")
        z.writestr("word/document.xml", f"<w:document>{text}</w:document>")
    return buf.getvalue()


def lead_iit(w: World) -> CurrentUser:
    return CurrentUser(id=w.lead_a, roles=frozenset({Role.IIT_ACADEMIC_LEAD}), institution_id=w.iit)


def lead_isb(w: World) -> CurrentUser:
    return CurrentUser(
        id=w.isb_lead, roles=frozenset({Role.ISB_ACADEMIC_LEAD}), institution_id=w.isb
    )


def admin(w: World) -> CurrentUser:
    return CurrentUser(id=w.admin, roles=frozenset({Role.PLATFORM_ADMIN}))


def direction(w: World) -> CurrentUser:
    return CurrentUser(id=w.direction, roles=frozenset({Role.DIRECTION}))


def meta(w: World, **kw) -> DocumentCreate:
    base = {
        "title": "Guide des admissions (test)",
        "doc_type": "official_guide",
        "programme_ids": [w.programme],
    }
    return DocumentCreate(**(base | kw))


@pytest.fixture
async def ready(world: World, db_session: AsyncSession) -> World:
    """Modèle d'embedding actif (requis par SA-48 pour enregistrer le changement)."""
    active = await db_session.scalar(select(EmbeddingModel.id).where(EmbeddingModel.is_active))
    if active is None:
        db_session.add(
            EmbeddingModel(
                name=f"modele-test-{uuid.uuid4().hex[:6]}",
                revision="test",
                dimension=8,
                is_active=True,
            )
        )
    await db_session.commit()
    return world


@pytest.fixture
def storage(tmp_path) -> LocalFileStorage:
    return LocalFileStorage(tmp_path / "stockage")


def stored_files(storage: LocalFileStorage) -> list[str]:
    return sorted(str(p.relative_to(storage.root)) for p in storage.root.rglob("*") if p.is_file())


# --- Enregistrement : fichier + informations + lien ----------------------------------------------


async def test_import_enregistre_fichier_et_informations(
    ready: World, db_session: AsyncSession, storage: LocalFileStorage
) -> None:
    w = ready
    data = pdf()
    result = await create_document(
        db_session, storage, lead_iit(w), meta(w), data, "Guide admissions 2027.pdf"
    )
    doc, ver = result.document, result.version

    # Informations demandées par le backlog.
    assert doc.title == "Guide des admissions (test)"
    assert doc.doc_type == "official_guide"  # catégorie
    assert doc.programme_ids == [w.programme]  # formation associée
    assert doc.institution_id == w.iit  # déduite du périmètre du responsable
    assert ver.version == 1
    assert ver.publication_status == "draft" and doc.publication_status == "draft"
    assert doc.current_published_version is None
    assert ver.index_status == "not_indexed"

    # Fichier : type reconnu, empreinte, clé par identifiants (jamais le nom d'origine).
    assert ver.mime_type == PDF_MIME and ver.size_bytes == len(data)
    assert ver.storage_key == f"documents/{doc.id}/{ver.id}.pdf"
    assert ver.file_name == "Guide admissions 2027.pdf"
    assert stored_files(storage) == [ver.storage_key]
    assert await storage.get(ver.storage_key) == data

    # En base : lignes liées.
    row = await db_session.get(DocumentVersion, ver.id)
    assert row is not None and row.storage_path == ver.storage_key
    assert row.content_sha256 == check_file(data, None).sha256
    link = await db_session.scalar(
        select(func.count()).where(DocumentProgramme.document_id == doc.id)
    )
    assert link == 1

    # Changement enregistré (SA-48) : job + historique pour l'indexation dès le dépôt.
    job = await db_session.get(Job, result.sync_job_id)
    sync = await db_session.get(SyncJob, result.sync_job_id)
    assert job is not None and job.job_type == "vector_sync" and job.status == "queued"
    assert sync is not None and sync.document_version_id == ver.id
    assert (sync.operation, sync.trigger) == ("upsert", "version_created")


async def test_relecture_du_fichier_par_ses_informations(
    ready: World, db_session: AsyncSession, storage: LocalFileStorage
) -> None:
    w = ready
    result = await create_document(db_session, storage, lead_iit(w), meta(w), pdf(), "g.pdf")
    stored = await read_version_file(db_session, storage, direction(w), result.version.id)
    assert stored.data == pdf()
    assert stored.version == result.version
    detail = await get_document(db_session, admin(w), result.document.id)
    assert detail.latest_version == result.version


async def test_nouvelle_version_numerotee_et_docx(
    ready: World, db_session: AsyncSession, storage: LocalFileStorage
) -> None:
    w = ready
    first = await create_document(db_session, storage, lead_iit(w), meta(w), pdf(), "v1.pdf")
    second = await add_version(
        db_session,
        storage,
        lead_iit(w),
        first.document.id,
        VersionCreate(change_note="Frais 2027 mis à jour", language="ar"),
        docx(),
        "reglement.docx",
    )
    assert second.version.version == 2
    assert second.version.mime_type == DOCX_MIME
    assert second.version.storage_key.endswith(f"/{second.version.id}.docx")
    assert second.version.language == "ar"
    assert second.version.publication_status == "draft"
    assert second.sync_job_id != first.sync_job_id
    versions = await list_versions(db_session, lead_iit(w), first.document.id)
    assert [v.version for v in versions] == [2, 1]
    assert len(stored_files(storage)) == 2


async def test_admin_document_commun(
    ready: World, db_session: AsyncSession, storage: LocalFileStorage
) -> None:
    w = ready
    result = await create_document(
        db_session, storage, admin(w), meta(w, programme_ids=[], code="FAQ-COMMUNE"), pdf(), "f.pdf"
    )
    assert result.document.institution_id is None
    assert result.document.code == "FAQ-COMMUNE"
    # Un responsable lit les documents communs.
    assert (await get_document(db_session, lead_isb(w), result.document.id)).id == (
        result.document.id
    )


# --- Contrôles du fichier ------------------------------------------------------------------------


async def test_meme_contenu_refuse(
    ready: World, db_session: AsyncSession, storage: LocalFileStorage
) -> None:
    w = ready
    first = await create_document(db_session, storage, lead_iit(w), meta(w), pdf(), "a.pdf")
    with pytest.raises(AppError) as err:
        await add_version(
            db_session, storage, lead_iit(w), first.document.id, VersionCreate(), pdf(), "b.pdf"
        )
    assert err.value.code == ErrorCode.CONFLICT
    assert err.value.details["reason"] == "duplicate_content"
    assert err.value.details["existing_version"] == 1
    assert stored_files(storage) == [first.version.storage_key]


@pytest.mark.parametrize(
    ("data", "code"),
    [
        (b"", ErrorCode.VALIDATION_ERROR),
        (b"\x89PNG\r\n\x1a\n image deguisee en pdf", ErrorCode.UNSUPPORTED_MEDIA_TYPE),
        (b"Bonjour, simple texte", ErrorCode.UNSUPPORTED_MEDIA_TYPE),
        (b"PK\x03\x04 archive cassee", ErrorCode.UNSUPPORTED_MEDIA_TYPE),
    ],
)
async def test_fichier_refuse_avant_tout_depot(
    ready: World, db_session: AsyncSession, storage: LocalFileStorage, data: bytes, code: ErrorCode
) -> None:
    w = ready
    with pytest.raises(AppError) as err:
        await create_document(
            db_session, storage, lead_iit(w), meta(w), data, "contenu-invalide.pdf"
        )
    assert err.value.code == code
    assert stored_files(storage) == []


def test_zip_sans_word_refuse() -> None:
    buf = io.BytesIO()
    with zipfile.ZipFile(buf, "w") as z:
        z.writestr("autre.txt", "x")
    with pytest.raises(AppError) as err:
        check_file(buf.getvalue(), "x.docx")
    assert err.value.code == ErrorCode.UNSUPPORTED_MEDIA_TYPE


def test_taille_maximale(monkeypatch: pytest.MonkeyPatch) -> None:
    monkeypatch.setattr(core, "MAX_FILE_BYTES", 32)
    with pytest.raises(AppError) as err:
        check_file(pdf("x" * 64), "gros.pdf")
    assert err.value.code == ErrorCode.PAYLOAD_TOO_LARGE
    assert err.value.http_status == 413


def test_nom_d_origine_nettoye() -> None:
    checked = check_file(pdf(), "../../etc/\x00passwd.pdf")
    assert checked.original_filename == "passwd.pdf"
    assert check_file(pdf(), None).original_filename == "document.pdf"


# --- Pas d'orphelin ------------------------------------------------------------------------------


async def test_echec_en_base_apres_depot_supprime_le_fichier(
    ready: World, db_session: AsyncSession, storage: LocalFileStorage
) -> None:
    w = ready
    # PostgreSQL refuse le caractère NUL : l'insertion de la version, après le dépôt, échoue.
    with pytest.raises(AppError) as err:
        await create_document(
            db_session, storage, lead_iit(w), meta(w, change_note="a\x00b"), pdf(), "g.pdf"
        )
    assert err.value.code == ErrorCode.VALIDATION_ERROR
    assert stored_files(storage) == []
    assert (
        await db_session.scalar(
            select(func.count()).select_from(Document).where(Document.created_by == w.lead_a)
        )
        == 0
    )


async def test_depot_sans_modele_actif_attend_en_file(
    ready: World, db_session: AsyncSession, storage: LocalFileStorage
) -> None:
    """Aucun modèle réel : le document est déposé et son indexation attend, sans cible."""
    await db_session.execute(update(EmbeddingModel).values(is_active=False))
    await db_session.commit()
    result = await create_document(
        db_session, storage, lead_iit(ready), meta(ready), pdf(), "g.pdf"
    )
    assert result.version.index_status == "not_indexed"
    job = await db_session.get(Job, result.sync_job_id)
    sync = await db_session.get(SyncJob, result.sync_job_id)
    assert (job.status, job.attempts, sync.embedding_model_id) == ("queued", 0, None)


# --- Droits et formations ----------------------------------------------------------------------


@pytest.mark.parametrize("who", ["direction", "candidate"])
async def test_roles_sans_depot(
    ready: World, db_session: AsyncSession, storage: LocalFileStorage, who: str
) -> None:
    w = ready
    user = (
        direction(w)
        if who == "direction"
        else CurrentUser(id=w.candidate, roles=frozenset({Role.CANDIDATE}))
    )
    with pytest.raises(AppError) as err:
        await create_document(db_session, storage, user, meta(w), pdf(), "g.pdf")
    assert err.value.code == ErrorCode.FORBIDDEN
    assert stored_files(storage) == []


async def test_hors_perimetre(
    ready: World, db_session: AsyncSession, storage: LocalFileStorage
) -> None:
    w = ready
    with pytest.raises(AppError) as err:
        await create_document(
            db_session, storage, lead_isb(w), meta(w, institution_id=w.iit), pdf(), "g.pdf"
        )
    assert err.value.code == ErrorCode.FORBIDDEN
    doc = await create_document(db_session, storage, lead_iit(w), meta(w), pdf(), "g.pdf")
    # Document d'une autre institution : invisible (404) pour la lecture et le dépôt.
    for call in (
        get_document(db_session, lead_isb(w), doc.document.id),
        add_version(
            db_session, storage, lead_isb(w), doc.document.id, VersionCreate(), pdf("b"), "b.pdf"
        ),
    ):
        with pytest.raises(AppError) as err:
            await call
        assert err.value.code == ErrorCode.NOT_FOUND


async def test_formation_d_une_autre_institution_refusee(
    ready: World, db_session: AsyncSession, storage: LocalFileStorage
) -> None:
    w = ready
    for programme in (w.isb_programme, uuid.uuid4()):
        with pytest.raises(AppError) as err:
            await create_document(
                db_session, storage, lead_iit(w), meta(w, programme_ids=[programme]), pdf(), "g"
            )
        assert err.value.code == ErrorCode.VALIDATION_ERROR
    assert stored_files(storage) == []


async def test_document_retire_verrouille(
    ready: World, db_session: AsyncSession, storage: LocalFileStorage
) -> None:
    w = ready
    doc = await create_document(db_session, storage, lead_iit(w), meta(w), pdf(), "g.pdf")
    await db_session.execute(
        update(Document).where(Document.id == doc.document.id).values(archived_at=func.now())
    )
    await db_session.commit()
    with pytest.raises(AppError) as err:
        await add_version(
            db_session, storage, lead_iit(w), doc.document.id, VersionCreate(), pdf("b"), "b.pdf"
        )
    assert err.value.code == ErrorCode.DOCUMENT_LOCKED
    assert stored_files(storage) == [doc.version.storage_key]


def test_periode_de_validite_controlee() -> None:
    with pytest.raises(ValueError, match="postérieure"):
        VersionCreate(valid_from="2027-09-01", valid_to="2027-01-01")


# --- Bout en bout avec MinIO -------------------------------------------------------------------


@pytest.fixture
async def minio_storage() -> AsyncIterator[MinioFileStorage]:
    settings = Settings(minio_bucket=f"test-{uuid.uuid4().hex[:12]}")
    try:
        minio = MinioFileStorage.from_settings(settings, test=True)
    except StorageError as exc:
        pytest.skip(f"MinIO de test non configuré : {exc}")
    if not await minio.ping():
        pytest.skip(f"MinIO de test injoignable ({settings.minio_test_endpoint})")
    yield minio
    client = minio.client
    if client.bucket_exists(minio.bucket):
        for obj in client.list_objects(minio.bucket, recursive=True):
            client.remove_object(minio.bucket, obj.object_name)
        client.remove_bucket(minio.bucket)


@pytest.mark.minio
async def test_import_dans_minio(
    ready: World, db_session: AsyncSession, minio_storage: MinioFileStorage
) -> None:
    w = ready
    result = await create_document(db_session, minio_storage, lead_iit(w), meta(w), pdf(), "g.pdf")
    key = result.version.storage_key
    assert await minio_storage.exists(key)
    stat = minio_storage.client.stat_object(minio_storage.bucket, key)
    assert stat.content_type == PDF_MIME
    stored = await read_version_file(db_session, minio_storage, lead_iit(w), result.version.id)
    assert stored.data == pdf()
