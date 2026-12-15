"""Stockage des fichiers importés (SA-42 ; ADR-05 `FileStorage` ; décision du 2026-12-15).

Les fichiers ne sont **jamais** stockés en base : PostgreSQL garde leurs informations (titre,
version, empreinte SHA-256, type, taille) et la **clé** de l'objet (`document_version.
storage_path`). Le contenu est confié à une implémentation de `FileStorage` :

- `MinioFileStorage` : stockage **par défaut** (MinIO, API S3, SDK `minio` figé). Le SDK est
  synchrone : chaque appel passe par `asyncio.to_thread` pour ne pas bloquer la boucle. Le
  bucket est créé au premier usage s'il n'existe pas ;
- `LocalFileStorage` : dossier local, pour les tests et en secours (`STORAGE_BACKEND=local`).

Clés : chemins relatifs construits par le code à partir d'identifiants (jamais à partir du nom
d'origine du fichier), ex. `documents/<document_id>/<version_id>.pdf`. `validate_key` refuse
tout le reste (`..`, chemin absolu, caractères hors `[A-Za-z0-9._-]`).

Les identifiants MinIO viennent uniquement de l'environnement ou de `.env`
(`MINIO_ROOT_USER`, `MINIO_ROOT_PASSWORD`), jamais du code.
"""

from __future__ import annotations

import asyncio
import io
import os
import re
import tempfile
from abc import ABC, abstractmethod
from functools import lru_cache
from pathlib import Path
from typing import TYPE_CHECKING

from app.core.config import BACKEND_DIR, Settings, get_settings

if TYPE_CHECKING:
    from minio import Minio

#: Segment de clé autorisé : lettres, chiffres, point, tiret, souligné (pas de `..`).
_SEGMENT = re.compile(r"^[A-Za-z0-9_-][A-Za-z0-9._-]{0,127}$")
#: Codes S3 qui signifient « objet absent ».
_MISSING_CODES = frozenset({"NoSuchKey", "NoSuchObject", "NoSuchBucket", "ResourceNotFound"})


class StorageError(Exception):
    """Erreur du stockage de fichiers (serveur injoignable, configuration absente…)."""


class StoredFileNotFoundError(StorageError):
    """Aucun fichier sous cette clé."""


def validate_key(key: str) -> str:
    """Vérifie qu'une clé est un chemin relatif sûr ; la renvoie inchangée."""
    parts = key.split("/")
    if not key or len(key) > 512 or any(not _SEGMENT.match(p) or p in {".", ".."} for p in parts):
        raise ValueError(f"Clé de stockage invalide : {key!r}")
    return key


class FileStorage(ABC):
    """Interface commune des stockages de fichiers (asynchrone)."""

    #: Nom court du stockage (`minio`, `local`), utile aux journaux et aux tests.
    backend: str = "abstract"

    @abstractmethod
    async def put(self, key: str, data: bytes, content_type: str) -> None:
        """Écrit (ou remplace) le fichier `key`."""

    @abstractmethod
    async def get(self, key: str) -> bytes:
        """Lit le fichier `key` ; `StoredFileNotFoundError` s'il n'existe pas."""

    @abstractmethod
    async def delete(self, key: str) -> None:
        """Supprime le fichier `key` (sans erreur s'il n'existe pas)."""

    @abstractmethod
    async def exists(self, key: str) -> bool:
        """Vrai si le fichier `key` existe."""


class LocalFileStorage(FileStorage):
    """Stockage dans un dossier local (tests, secours). Écriture atomique (fichier temporaire
    puis renommage) : un lecteur ne voit jamais un fichier à moitié écrit."""

    backend = "local"

    def __init__(self, root: Path | str) -> None:
        self.root = Path(root).resolve()

    def _path(self, key: str) -> Path:
        path = (self.root / validate_key(key)).resolve()
        if not path.is_relative_to(self.root):  # ceinture et bretelles après validate_key
            raise ValueError(f"Clé de stockage hors du dossier racine : {key!r}")
        return path

    def _put_sync(self, key: str, data: bytes) -> None:
        path = self._path(key)
        path.parent.mkdir(parents=True, exist_ok=True)
        fd, tmp = tempfile.mkstemp(dir=path.parent, prefix=".tmp-")
        try:
            with os.fdopen(fd, "wb") as fh:
                fh.write(data)
            os.replace(tmp, path)
        except BaseException:
            Path(tmp).unlink(missing_ok=True)
            raise

    async def put(self, key: str, data: bytes, content_type: str) -> None:
        await asyncio.to_thread(self._put_sync, key, data)

    def _get_sync(self, key: str) -> bytes:
        try:
            return self._path(key).read_bytes()
        except FileNotFoundError as exc:
            raise StoredFileNotFoundError(key) from exc

    async def get(self, key: str) -> bytes:
        return await asyncio.to_thread(self._get_sync, key)

    async def delete(self, key: str) -> None:
        await asyncio.to_thread(self._path(key).unlink, missing_ok=True)

    async def exists(self, key: str) -> bool:
        return await asyncio.to_thread(self._path(key).is_file)


class MinioFileStorage(FileStorage):
    """Stockage MinIO (API S3), implémentation par défaut."""

    backend = "minio"

    def __init__(self, client: Minio, bucket: str) -> None:
        self.client = client
        self.bucket = bucket
        self._bucket_ready = False
        self._lock = asyncio.Lock()

    @classmethod
    def from_settings(cls, settings: Settings, *, test: bool = False) -> MinioFileStorage:
        """Client MinIO depuis les réglages (`test=True` : serveur jetable `minio-test`)."""
        import urllib3
        from minio import Minio

        if not settings.minio_root_user or settings.minio_root_password is None:
            raise StorageError(
                "Identifiants MinIO absents : définir MINIO_ROOT_USER et MINIO_ROOT_PASSWORD "
                "dans .env (ou STORAGE_BACKEND=local)."
            )
        client = Minio(
            settings.minio_test_endpoint if test else settings.minio_endpoint,
            access_key=settings.minio_root_user,
            secret_key=settings.minio_root_password.get_secret_value(),
            secure=settings.minio_secure,
            # Délais courts et peu de relances : un serveur absent se voit vite (sonde, tests).
            http_client=urllib3.PoolManager(
                timeout=urllib3.Timeout(connect=settings.minio_timeout_s, read=60.0),
                retries=urllib3.Retry(
                    total=2, backoff_factor=0.2, status_forcelist=(502, 503, 504)
                ),
            ),
        )
        return cls(client, settings.minio_bucket)

    async def ensure_bucket(self) -> None:
        """Crée le bucket au premier usage s'il n'existe pas (une seule fois par instance)."""
        if self._bucket_ready:
            return
        async with self._lock:
            if self._bucket_ready:
                return
            exists = await asyncio.to_thread(self.client.bucket_exists, self.bucket)
            if not exists:
                from minio.error import S3Error

                try:
                    await asyncio.to_thread(self.client.make_bucket, self.bucket)
                except S3Error as exc:  # créé entre-temps par un autre processus
                    if exc.code not in {"BucketAlreadyOwnedByYou", "BucketAlreadyExists"}:
                        raise
            self._bucket_ready = True

    async def ping(self) -> bool:
        """Vrai si le serveur répond (sonde des tests et de l'état des dépendances)."""
        try:
            await asyncio.to_thread(self.client.bucket_exists, self.bucket)
        except Exception:
            return False
        return True

    async def put(self, key: str, data: bytes, content_type: str) -> None:
        validate_key(key)
        await self.ensure_bucket()
        await asyncio.to_thread(
            self.client.put_object,
            self.bucket,
            key,
            io.BytesIO(data),
            len(data),
            content_type=content_type,
        )

    def _get_sync(self, key: str) -> bytes:
        from minio.error import S3Error

        try:
            response = self.client.get_object(self.bucket, key)
        except S3Error as exc:
            if exc.code in _MISSING_CODES:
                raise StoredFileNotFoundError(key) from exc
            raise
        try:
            return response.read()
        finally:
            response.close()
            response.release_conn()

    async def get(self, key: str) -> bytes:
        validate_key(key)
        await self.ensure_bucket()
        return await asyncio.to_thread(self._get_sync, key)

    async def delete(self, key: str) -> None:
        validate_key(key)
        await self.ensure_bucket()
        # S3 : supprimer un objet absent n'est pas une erreur.
        await asyncio.to_thread(self.client.remove_object, self.bucket, key)

    def _exists_sync(self, key: str) -> bool:
        from minio.error import S3Error

        try:
            self.client.stat_object(self.bucket, key)
        except S3Error as exc:
            if exc.code in _MISSING_CODES:
                return False
            raise
        return True

    async def exists(self, key: str) -> bool:
        validate_key(key)
        await self.ensure_bucket()
        return await asyncio.to_thread(self._exists_sync, key)


def build_storage(settings: Settings, *, test: bool = False) -> FileStorage:
    """Stockage choisi par `STORAGE_BACKEND` (`minio` par défaut, `local` en secours)."""
    if settings.storage_backend == "local":
        root = Path(settings.storage_local_dir)
        return LocalFileStorage(root if root.is_absolute() else BACKEND_DIR / root)
    return MinioFileStorage.from_settings(settings, test=test)


@lru_cache
def get_storage() -> FileStorage:
    """Stockage partagé de l'application (dépendance FastAPI ; surchargée dans les tests)."""
    return build_storage(get_settings())


__all__ = [
    "FileStorage",
    "LocalFileStorage",
    "MinioFileStorage",
    "StorageError",
    "StoredFileNotFoundError",
    "build_storage",
    "get_storage",
    "validate_key",
]
