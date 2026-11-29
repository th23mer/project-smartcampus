"""Accès à la base vectorielle Chroma (décision du 2026-11-29 : Chroma remplace pgvector).

Répartition des données :

- **PostgreSQL** garde le texte des passages (`document_chunk`), leurs métadonnées, le plein
  texte (`tsv`) et la vue `v_searchable_chunk`, seule source de ce qui est **citable**
  (version publiée, valide aujourd'hui, indexée, document non archivé) ;
- **Chroma** ne garde que les vecteurs, avec pour identifiant l'`id` PostgreSQL de la ligne
  (`document_chunk.id`, `knowledge_gap_question.id`).

Une recherche vectorielle renvoie donc des identifiants candidats ; l'outil RAG (E4) les relit
ensuite dans `v_searchable_chunk`. Un vecteur périmé dans Chroma (version archivée, synchro en
retard) ne peut ainsi jamais être cité.

Une collection par type de vecteur et par modèle d'embedding : changer de modèle = nouvelle
collection + réindexation (job `vector_sync`), sans migration PostgreSQL.

Ce module ne calcule aucun embedding : les vecteurs sont fournis par l'appelant (E4).
"""

from __future__ import annotations

import re
from collections.abc import Mapping, Sequence
from dataclasses import dataclass
from enum import StrEnum
from typing import Any
from urllib.parse import urlparse

import chromadb
from chromadb.api import AsyncClientAPI
from chromadb.api.models.AsyncCollection import AsyncCollection

from app.core.config import Settings, get_settings

#: Valeurs de métadonnées acceptées par Chroma (pas de dict ni de None imbriqués).
MetadataValue = str | int | float | bool


class VectorKind(StrEnum):
    """Types de vecteurs stockés (un préfixe de collection chacun)."""

    #: Passages des documents officiels (`document_chunk`).
    CHUNK = "chunks"
    #: Questions sans réponse officielle (`knowledge_gap_question`), pour le regroupement F8.
    KNOWLEDGE_GAP = "gaps"


@dataclass(frozen=True)
class EmbeddingModelRef:
    """Modèle d'embedding (ligne `embedding_model`) : nom, révision, dimension, distance."""

    name: str
    revision: str
    dimension: int
    distance: str = "cosine"


@dataclass(frozen=True)
class VectorHit:
    """Résultat d'une recherche : identifiant PostgreSQL et distance (plus petite = plus proche)."""

    id: str
    distance: float
    metadata: dict[str, Any]


#: Distance `embedding_model.distance` → espace HNSW de Chroma.
_SPACES = {"cosine": "cosine", "l2": "l2", "inner_product": "ip"}


def collection_name(prefix: str, kind: VectorKind, model: EmbeddingModelRef) -> str:
    """Nom de collection Chroma : `<préfixe>__<type>__<modèle>__<révision>`.

    Chroma accepte 3 à 512 caractères `[a-zA-Z0-9._-]`, commençant et finissant par un caractère
    alphanumérique : les autres caractères (ex. `/` de `BAAI/bge-m3`) deviennent `-`.
    """
    raw = f"{prefix}__{kind.value}__{model.name}__{model.revision}"
    name = re.sub(r"[^a-zA-Z0-9._-]", "-", raw).strip("-._")
    return name[:512]


class VectorStore:
    """Écriture et recherche de vecteurs dans Chroma, pour un préfixe de collections donné."""

    def __init__(self, client: AsyncClientAPI, *, prefix: str) -> None:
        self._client = client
        self._prefix = prefix

    @classmethod
    async def connect(cls, settings: Settings | None = None, *, test: bool = False) -> VectorStore:
        """Client HTTP async vers le serveur Chroma des réglages (`chroma_test_url` si `test`)."""
        settings = settings or get_settings()
        url = urlparse(settings.chroma_test_url if test else settings.chroma_url)
        client = await chromadb.AsyncHttpClient(
            host=url.hostname or "localhost",
            port=url.port or (443 if url.scheme == "https" else 8000),
            ssl=url.scheme == "https",
            settings=chromadb.Settings(
                anonymized_telemetry=False,
                chroma_server_http_timeout=settings.chroma_timeout_s,
            ),
        )
        return cls(client, prefix=settings.chroma_collection_prefix)

    async def heartbeat(self) -> bool:
        """Vrai si le serveur Chroma répond."""
        try:
            await self._client.heartbeat()
        except Exception:  # toute erreur réseau = indisponible
            return False
        return True

    async def _collection(self, kind: VectorKind, model: EmbeddingModelRef) -> AsyncCollection:
        if model.distance not in _SPACES:
            raise ValueError(f"Distance inconnue : {model.distance}")
        return await self._client.get_or_create_collection(
            name=collection_name(self._prefix, kind, model),
            configuration={"hnsw": {"space": _SPACES[model.distance]}},
            metadata={"dimension": model.dimension, "model": model.name},
            # Aucun calcul d'embedding côté Chroma : les vecteurs viennent de l'appelant.
            embedding_function=None,
        )

    def _check_dimension(
        self, model: EmbeddingModelRef, vectors: Sequence[Sequence[float]]
    ) -> None:
        for vector in vectors:
            if len(vector) != model.dimension:
                raise ValueError(
                    f"Vecteur de dimension {len(vector)} : {model.dimension} attendue "
                    f"({model.name})."
                )

    async def upsert(
        self,
        kind: VectorKind,
        model: EmbeddingModelRef,
        ids: Sequence[str],
        embeddings: Sequence[Sequence[float]],
        metadatas: Sequence[Mapping[str, MetadataValue]] | None = None,
    ) -> None:
        """Ajoute ou remplace des vecteurs (idempotent : même id = remplacement)."""
        if len(ids) != len(embeddings) or (metadatas is not None and len(metadatas) != len(ids)):
            raise ValueError("ids, embeddings et metadatas doivent avoir la même longueur.")
        if not ids:
            return
        self._check_dimension(model, embeddings)
        collection = await self._collection(kind, model)
        await collection.upsert(
            ids=list(ids),
            embeddings=[list(v) for v in embeddings],
            metadatas=[dict(m) for m in metadatas] if metadatas is not None else None,
        )

    async def query(
        self,
        kind: VectorKind,
        model: EmbeddingModelRef,
        embedding: Sequence[float],
        *,
        n_results: int = 10,
        where: Mapping[str, Any] | None = None,
    ) -> list[VectorHit]:
        """Les `n_results` vecteurs les plus proches (filtre `where` sur les métadonnées)."""
        self._check_dimension(model, [embedding])
        collection = await self._collection(kind, model)
        result = await collection.query(
            query_embeddings=[list(embedding)],
            n_results=n_results,
            where=dict(where) if where else None,
            include=["distances", "metadatas"],
        )
        ids = result["ids"][0]
        distances = (result.get("distances") or [[]])[0]
        metadatas = (result.get("metadatas") or [[]])[0]
        return [
            VectorHit(id=i, distance=float(d), metadata=dict(m or {}))
            for i, d, m in zip(ids, distances, metadatas, strict=True)
        ]

    async def delete(
        self,
        kind: VectorKind,
        model: EmbeddingModelRef,
        *,
        ids: Sequence[str] | None = None,
        where: Mapping[str, Any] | None = None,
    ) -> None:
        """Supprime des vecteurs par identifiants ou par filtre (ex. une version de document)."""
        if not ids and not where:
            raise ValueError("Préciser ids ou where : pas de suppression de toute la collection.")
        collection = await self._collection(kind, model)
        await collection.delete(
            ids=list(ids) if ids else None, where=dict(where) if where else None
        )

    async def drop_collection(self, kind: VectorKind, model: EmbeddingModelRef) -> None:
        """Supprime la collection d'un modèle (après bascule vers un nouveau modèle, ou tests)."""
        name = collection_name(self._prefix, kind, model)
        collections = await self._client.list_collections()
        existing = {c.name if hasattr(c, "name") else c for c in collections}
        if name in existing:
            await self._client.delete_collection(name)
