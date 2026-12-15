"""Stockage des fichiers (`app/core/storage.py`, SA-42).

Les mêmes scénarios tournent sur les deux implémentations :
- `LocalFileStorage` : toujours (dossier temporaire de pytest) ;
- `MinioFileStorage` : marqueur `minio`, serveur jetable `minio-test` (MINIO_TEST_ENDPOINT),
  test ignoré s'il ne répond pas ; un bucket neuf par test, vidé et supprimé à la fin.
"""

from __future__ import annotations

import uuid
from collections.abc import AsyncIterator

import pytest

from app.core.config import Settings
from app.core.storage import (
    FileStorage,
    LocalFileStorage,
    MinioFileStorage,
    StorageError,
    StoredFileNotFoundError,
    build_storage,
    validate_key,
)

PDF = b"%PDF-1.7\n% fichier synthetique de test\n%%EOF\n"


@pytest.fixture
def local_storage(tmp_path) -> LocalFileStorage:
    return LocalFileStorage(tmp_path / "stockage")


@pytest.fixture
async def minio_storage() -> AsyncIterator[MinioFileStorage]:
    settings = Settings(minio_bucket=f"test-{uuid.uuid4().hex[:12]}")
    try:
        storage = MinioFileStorage.from_settings(settings, test=True)
    except StorageError as exc:
        pytest.skip(f"MinIO de test non configuré : {exc}")
    if not await storage.ping():
        pytest.skip(f"MinIO de test injoignable ({settings.minio_test_endpoint})")
    yield storage
    client = storage.client
    if client.bucket_exists(storage.bucket):
        for obj in client.list_objects(storage.bucket, recursive=True):
            client.remove_object(storage.bucket, obj.object_name)
        client.remove_bucket(storage.bucket)


async def _scenario(storage: FileStorage) -> None:
    key = f"documents/{uuid.uuid4()}/{uuid.uuid4()}.pdf"
    assert not await storage.exists(key)
    await storage.put(key, PDF, "application/pdf")
    assert await storage.exists(key)
    assert await storage.get(key) == PDF
    # Remplacement sous la même clé.
    await storage.put(key, PDF + b"v2", "application/pdf")
    assert await storage.get(key) == PDF + b"v2"
    await storage.delete(key)
    assert not await storage.exists(key)
    with pytest.raises(StoredFileNotFoundError):
        await storage.get(key)
    # Supprimer un fichier absent n'est pas une erreur.
    await storage.delete(key)


async def test_local_put_get_delete(local_storage: LocalFileStorage) -> None:
    await _scenario(local_storage)


async def test_local_aucun_fichier_temporaire_ne_reste(local_storage: LocalFileStorage) -> None:
    await local_storage.put("documents/a/b.pdf", PDF, "application/pdf")
    files = [p.name for p in local_storage.root.rglob("*") if p.is_file()]
    assert files == ["b.pdf"]


@pytest.mark.minio
async def test_minio_put_get_delete(minio_storage: MinioFileStorage) -> None:
    await _scenario(minio_storage)


@pytest.mark.minio
async def test_minio_cree_le_bucket_et_garde_le_type(minio_storage: MinioFileStorage) -> None:
    assert not minio_storage.client.bucket_exists(minio_storage.bucket)
    await minio_storage.put("documents/x/y.pdf", PDF, "application/pdf")
    assert minio_storage.client.bucket_exists(minio_storage.bucket)
    stat = minio_storage.client.stat_object(minio_storage.bucket, "documents/x/y.pdf")
    assert stat.content_type == "application/pdf"
    assert stat.size == len(PDF)


@pytest.mark.parametrize(
    "key",
    [
        "",
        "/abs/x.pdf",
        "../x.pdf",
        "documents/../../etc/passwd",
        "a//b",
        "a/./b",
        "nom avec espace",
    ],
)
def test_cle_refusee(key: str) -> None:
    with pytest.raises(ValueError, match="Clé de stockage invalide"):
        validate_key(key)


async def test_local_refuse_une_cle_dangereuse(local_storage: LocalFileStorage) -> None:
    with pytest.raises(ValueError):
        await local_storage.put("../evasion.pdf", PDF, "application/pdf")


def test_choix_du_stockage_par_configuration(tmp_path) -> None:
    local = build_storage(Settings(storage_backend="local", storage_local_dir=str(tmp_path)))
    assert isinstance(local, LocalFileStorage)
    assert local.root == tmp_path.resolve()
    minio = build_storage(
        Settings(storage_backend="minio", minio_root_user="u", minio_root_password="p" * 8)
    )
    assert isinstance(minio, MinioFileStorage)
    # Défaut : MinIO (décision du 2026-12-15).
    assert Settings.model_fields["storage_backend"].default == "minio"


def test_minio_sans_identifiants_refuse() -> None:
    settings = Settings(_env_file=None, minio_root_user=None, minio_root_password=None)  # type: ignore[call-arg]
    with pytest.raises(StorageError, match="Identifiants MinIO absents"):
        MinioFileStorage.from_settings(settings)
