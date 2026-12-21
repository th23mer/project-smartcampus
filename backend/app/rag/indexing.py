"""Alimentation de la base vectorielle et recherche de vérification (SA-46, story SA-43).

Répartition des données (décision du 2026-11-29) :

- **PostgreSQL** `document_chunk` : texte du passage, positions, page, section, métadonnées,
  plein texte (`tsv`) ; c'est la vue `v_searchable_chunk` qui dit ce qui est **citable** :
  version `published`, valide aujourd'hui, `index_status = 'indexed'`, document non archivé,
  passage calculé avec le modèle d'embedding actif ;
- **Chroma** : un vecteur par passage, identifiant = `document_chunk.id`, avec des métadonnées
  de filtrage (document, version, formations, langue, page, section).

Écriture (appelée par le worker `vector_sync`, SA-49, SA-14 §5.3) :

1. `prepare_chunks` (hors transaction, synchrone) : extraction → découpage → embeddings,
   avec vérification des contrats de `app/rag/pipeline.py` ;
2. `write_version_index` (dans la transaction de l'appelant, **sans commit**) : supprime puis
   réinsère les passages (version, modèle), écrit les vecteurs dans Chroma, passe la version à
   `indexed`. Les identifiants de passages sont **déterministes** (uuid5 de version, modèle,
   rang) : rejouer le job réécrit les mêmes vecteurs, et un vecteur écrit avant un rollback
   PostgreSQL n'est jamais citable (il n'existe pas dans la vue) puis est écrasé au rejeu.

Retrait : `remove_version_index` (version archivée, remplacée ou supprimée).

Recherche de vérification : `search_citable_passages` ne retourne **que** des passages de la
vue `v_searchable_chunk` : pré-filtre Chroma par les versions citables, puis relecture des
identifiants dans la vue (un vecteur périmé ne passe jamais).
"""

from __future__ import annotations

import asyncio
import uuid
from collections.abc import Mapping, Sequence
from dataclasses import dataclass, field
from datetime import date
from typing import Any

import sqlalchemy as sa
from sqlalchemy import Uuid, delete, func, select, update
from sqlalchemy.ext.asyncio import AsyncSession

from app.models import (
    Document,
    DocumentChunk,
    DocumentProgramme,
    DocumentVersion,
    EmbeddingModel,
    SyncJob,
)
from app.rag.pipeline import (
    ChunkDraft,
    Chunker,
    Embedder,
    ExtractedDocument,
    PipelineContractError,
    TextExtractor,
    check_chunks,
    check_embeddings,
)
from app.rag.vector_store import (
    EmbeddingModelRef,
    MetadataValue,
    VectorHit,
    VectorKind,
    VectorStore,
)

#: Espace de noms des identifiants de passages (uuid5) : ne jamais le changer.
CHUNK_ID_NAMESPACE = uuid.UUID("6f1f3c3e-3b55-5b8e-9a51-5a1d0c0e4a46")

#: Distances pour lesquelles les vecteurs doivent être normalisés (norme L2 = 1).
_NORMALIZED_DISTANCES = frozenset({"cosine", "inner_product"})

#: Vue RAG (migration 0003) : seule source de ce qui est citable.
v_searchable_chunk = sa.table(
    "v_searchable_chunk",
    sa.column("chunk_id", Uuid),
    sa.column("content", sa.Text),
    sa.column("page_start", sa.Integer),
    sa.column("page_end", sa.Integer),
    sa.column("section_path", sa.Text),
    sa.column("document_version_id", Uuid),
    sa.column("version_number", sa.Integer),
    sa.column("valid_to", sa.Date),
    sa.column("language", sa.Text),
    sa.column("document_id", Uuid),
    sa.column("code", sa.Text),
    sa.column("title_fr", sa.Text),
    sa.column("document_type", sa.Text),
    sa.column("institution_id", Uuid),
)


class IndexingError(ValueError):
    """Indexation refusée (état de la version, modèle, cohérence des entrées) : échec définitif."""


# --- Résultats ----------------------------------------------------------------------------------


@dataclass(frozen=True)
class PreparedChunks:
    """Sortie de la chaîne pour une version : passages et vecteurs, dans le même ordre."""

    extracted: ExtractedDocument
    chunks: list[ChunkDraft]
    embeddings: list[list[float]]
    chunker_version: str
    extractor_version: str


@dataclass(frozen=True)
class IndexResult:
    """Bilan de l'indexation d'une version."""

    document_version_id: uuid.UUID
    embedding_model_id: uuid.UUID
    chunk_ids: list[uuid.UUID]

    @property
    def chunks_written(self) -> int:
        return len(self.chunk_ids)


@dataclass(frozen=True)
class CitablePassage:
    """Passage citable renvoyé par la recherche (lu dans `v_searchable_chunk`)."""

    chunk_id: uuid.UUID
    content: str
    distance: float
    document_id: uuid.UUID
    document_code: str
    title_fr: str
    document_type: str
    document_version_id: uuid.UUID
    version_number: int
    language: str
    page_start: int | None
    page_end: int | None
    section_path: str | None
    institution_id: uuid.UUID | None
    vector_metadata: dict[str, Any] = field(default_factory=dict)
    #: Fin de validité de la version (exclue), None si ouverte.
    valid_to: date | None = None


# --- Modèle d'embedding -------------------------------------------------------------------------


def chunk_uuid(version_id: uuid.UUID, model_id: uuid.UUID, index: int) -> uuid.UUID:
    """Identifiant déterministe d'un passage (PostgreSQL et Chroma)."""
    return uuid.uuid5(CHUNK_ID_NAMESPACE, f"{version_id}:{model_id}:{index}")


def model_ref(model: EmbeddingModel) -> EmbeddingModelRef:
    """Référence Chroma (nom de collection, dimension, distance) d'une ligne `embedding_model`."""
    return EmbeddingModelRef(
        name=model.name,
        revision=model.revision,
        dimension=model.dimension,
        distance=model.distance,
    )


async def get_active_model(session: AsyncSession) -> EmbeddingModel:
    """Le modèle d'embedding actif (un seul, contrainte `uq_embedding_model_active`)."""
    model = await session.scalar(select(EmbeddingModel).where(EmbeddingModel.is_active))
    if model is None:
        raise IndexingError("Aucun modèle d'embedding actif (table embedding_model).")
    return model


def check_embedder(embedder: Embedder, model: EmbeddingModel) -> None:
    """L'embedder doit être exactement le modèle déclaré en base (nom, révision, dimension)."""
    if (embedder.model_name, embedder.model_revision, embedder.dimension) != (
        model.name,
        model.revision,
        model.dimension,
    ):
        raise IndexingError(
            f"Embedder {embedder.model_name}@{embedder.model_revision} (dimension "
            f"{embedder.dimension}) différent du modèle en base {model.name}@{model.revision} "
            f"(dimension {model.dimension})."
        )


# --- Écriture -----------------------------------------------------------------------------------


def prepare_chunks(
    data: bytes,
    mime_type: str,
    *,
    extractor: TextExtractor,
    chunker: Chunker,
    embedder: Embedder,
    distance: str = "cosine",
) -> PreparedChunks:
    """Extraction → découpage → embeddings, avec contrôle des contrats (synchrone, sans base).

    À appeler **hors transaction** (via `asyncio.to_thread` dans le worker) : c'est l'étape
    longue. Lève `PipelineContractError` si une étape ne respecte pas son contrat.
    """
    extracted = extractor.extract(data, mime_type)
    chunks = chunker.chunk(extracted)
    if not chunks:
        raise PipelineContractError("Aucun passage extrait : document vide ou illisible.")
    check_chunks(extracted, chunks)
    limit = embedder.max_input_tokens
    if limit is not None:
        too_long = [c.index for c in chunks if c.token_count > limit]
        if too_long:
            raise PipelineContractError(
                f"Passages {too_long} plus longs que la limite du modèle ({limit} jetons)."
            )
    texts = [c.content for c in chunks]
    embeddings = embedder.embed(texts)
    check_embeddings(
        texts,
        embeddings,
        dimension=embedder.dimension,
        normalized=distance in _NORMALIZED_DISTANCES,
    )
    return PreparedChunks(
        extracted=extracted,
        chunks=list(chunks),
        embeddings=[list(map(float, v)) for v in embeddings],
        chunker_version=chunker.chunker_version,
        extractor_version=extractor.extractor_version,
    )


def _vector_metadata(
    version: DocumentVersion,
    document: Document,
    programme_ids: Sequence[uuid.UUID],
    chunk: ChunkDraft,
) -> dict[str, MetadataValue]:
    """Métadonnées Chroma d'un passage (valeurs simples, jamais None)."""
    meta: dict[str, MetadataValue | None] = {
        "document_id": str(document.id),
        "document_code": document.code,
        "document_type": document.document_type,
        "document_version_id": str(version.id),
        "version_number": version.version_number,
        "institution_id": str(document.institution_id) if document.institution_id else None,
        # Chroma n'accepte pas de liste : formations jointes par des virgules (information,
        # pas un filtre qui fait foi : le lien document ↔ formation peut changer sans réindexer).
        "programme_ids": ",".join(sorted(str(p) for p in programme_ids)) or None,
        "language": version.language,
        "chunk_index": chunk.index,
        "page_start": chunk.page_start,
        "page_end": chunk.page_end,
        "section_path": chunk.section_path,
    }
    return {k: v for k, v in meta.items() if v is not None}


async def write_version_index(
    session: AsyncSession,
    store: VectorStore,
    *,
    version_id: uuid.UUID,
    sync_job_id: uuid.UUID,
    prepared: PreparedChunks,
    model: EmbeddingModel,
) -> IndexResult:
    """Enregistre les passages d'une version (PostgreSQL + Chroma), dans la transaction de
    l'appelant (pas de commit) ; la version passe à `index_status = 'indexed'`.

    Refusé (`IndexingError`) pour une version archivée, un document archivé, ou un `sync_job`
    qui ne correspond pas à (version, modèle). Les vecteurs sont écrits dans Chroma **avant**
    le commit de l'appelant : voir la docstring du module pour la reprise.
    """
    chunks, embeddings = prepared.chunks, prepared.embeddings
    if len(chunks) != len(embeddings):
        raise IndexingError("Autant de vecteurs que de passages attendus.")
    version = await session.get(DocumentVersion, version_id)
    if version is None:
        raise IndexingError(f"Version de document {version_id} introuvable.")
    document = await session.get(Document, version.document_id)
    assert document is not None  # clé étrangère
    if version.publication_status == "archived" or document.archived_at is not None:
        raise IndexingError("Version ou document archivé : rien à indexer.")
    sync = await session.get(SyncJob, sync_job_id)
    if sync is None or (sync.document_version_id, sync.embedding_model_id) != (
        version.id,
        model.id,
    ):
        raise IndexingError("sync_job absent ou ne correspondant pas à (version, modèle).")

    programme_ids = list(
        await session.scalars(
            select(DocumentProgramme.programme_id).where(
                DocumentProgramme.document_id == document.id
            )
        )
    )
    # Supprimer puis réinsérer (version, modèle) : rejouer le job donne le même état.
    await session.execute(
        delete(DocumentChunk).where(
            DocumentChunk.document_version_id == version.id,
            DocumentChunk.embedding_model_id == model.id,
        )
    )
    base_meta = {
        "extractor_version": prepared.extractor_version,
        "chunker_version": prepared.chunker_version,
        "extraction": prepared.extracted.metadata,
    }
    ids = [chunk_uuid(version.id, model.id, c.index) for c in chunks]
    session.add_all(
        DocumentChunk(
            id=chunk_id,
            document_version_id=version.id,
            embedding_model_id=model.id,
            sync_job_id=sync_job_id,
            chunk_index=c.index,
            content=c.content,
            token_count=c.token_count,
            char_start=c.char_start,
            char_end=c.char_end,
            page_start=c.page_start,
            page_end=c.page_end,
            section_path=c.section_path,
            metadata_={**base_meta, **c.metadata},
        )
        for chunk_id, c in zip(ids, chunks, strict=True)
    )
    await session.flush()

    ref = model_ref(model)
    # Vecteurs d'un éventuel passage précédent plus long (rang supérieur) : retirés d'abord.
    await store.delete(VectorKind.CHUNK, ref, where={"document_version_id": str(version.id)})
    await store.upsert(
        VectorKind.CHUNK,
        ref,
        [str(i) for i in ids],
        embeddings,
        [_vector_metadata(version, document, programme_ids, c) for c in chunks],
    )

    await session.execute(
        update(DocumentVersion)
        .where(DocumentVersion.id == version.id)
        .values(index_status="indexed", indexed_model_id=model.id, indexed_at=func.now())
    )
    await session.execute(
        # Un ancien job peut avoir été créé avant la configuration du modèle.
        update(SyncJob)
        .where(SyncJob.job_id == sync_job_id)
        .values(chunks_written=len(ids), chunker_version=prepared.chunker_version)
    )
    await session.flush()
    return IndexResult(document_version_id=version.id, embedding_model_id=model.id, chunk_ids=ids)


async def index_document_version(
    session: AsyncSession,
    store: VectorStore,
    *,
    version_id: uuid.UUID,
    sync_job_id: uuid.UUID,
    data: bytes,
    extractor: TextExtractor,
    chunker: Chunker,
    embedder: Embedder,
) -> IndexResult:
    """Raccourci utilisé par les tests : modèle actif, chaîne complète puis écriture.

    Le worker de production enchaîne plutôt `prepare_chunks` hors transaction puis
    `write_version_index` dans une transaction courte (SA-14 §5.3).
    """
    model = await get_active_model(session)
    check_embedder(embedder, model)
    version = await session.get(DocumentVersion, version_id)
    if version is None:
        raise IndexingError(f"Version de document {version_id} introuvable.")
    prepared = prepare_chunks(
        data,
        version.mime_type,
        extractor=extractor,
        chunker=chunker,
        embedder=embedder,
        distance=model.distance,
    )
    return await write_version_index(
        session,
        store,
        version_id=version_id,
        sync_job_id=sync_job_id,
        prepared=prepared,
        model=model,
    )


async def remove_version_index(
    session: AsyncSession, store: VectorStore, *, version_id: uuid.UUID
) -> int:
    """Retire tous les passages d'une version (PostgreSQL + Chroma, tous modèles) et passe la
    version à `index_status = 'removed'`. Idempotent ; renvoie le nombre de passages retirés.

    Les vecteurs sont supprimés de Chroma avant le commit de l'appelant : en cas de rollback,
    les passages restent en base mais sans vecteur ; rejouer le job termine le retrait.
    """
    version = await session.get(DocumentVersion, version_id)
    if version is None:
        raise IndexingError(f"Version de document {version_id} introuvable.")
    model_ids = list(
        await session.scalars(
            select(DocumentChunk.embedding_model_id)
            .where(DocumentChunk.document_version_id == version_id)
            .distinct()
        )
    )
    if version.indexed_model_id and version.indexed_model_id not in model_ids:
        model_ids.append(version.indexed_model_id)
    for model_id in model_ids:
        model = await session.get(EmbeddingModel, model_id)
        if model is not None:
            await store.delete(
                VectorKind.CHUNK, model_ref(model), where={"document_version_id": str(version_id)}
            )
    result = await session.execute(
        delete(DocumentChunk).where(DocumentChunk.document_version_id == version_id)
    )
    await session.execute(
        update(DocumentVersion)
        .where(DocumentVersion.id == version_id)
        .values(index_status="removed")
    )
    await session.flush()
    return result.rowcount or 0


# --- Recherche de vérification ------------------------------------------------------------------


def _view_filters(
    institution_id: uuid.UUID | None,
    language: str | None,
    document_ids: Sequence[uuid.UUID] | None,
) -> list[sa.ColumnElement[bool]]:
    v = v_searchable_chunk.c
    filters: list[sa.ColumnElement[bool]] = []
    if institution_id is not None:
        filters.append(sa.or_(v.institution_id == institution_id, v.institution_id.is_(None)))
    if language is not None:
        filters.append(v.language == language)
    if document_ids is not None:
        filters.append(v.document_id.in_(list(document_ids)))
    return filters


async def citable_version_ids(
    session: AsyncSession,
    *,
    institution_id: uuid.UUID | None = None,
    language: str | None = None,
    document_ids: Sequence[uuid.UUID] | None = None,
) -> list[uuid.UUID]:
    """Versions qui ont au moins un passage citable (lu dans `v_searchable_chunk`)."""
    v = v_searchable_chunk.c
    rows = await session.scalars(
        select(v.document_version_id)
        .where(*_view_filters(institution_id, language, document_ids))
        .distinct()
    )
    return list(rows)


async def search_citable_passages(
    session: AsyncSession,
    store: VectorStore,
    *,
    query_embedding: Sequence[float],
    model: EmbeddingModelRef,
    n_results: int = 5,
    institution_id: uuid.UUID | None = None,
    language: str | None = None,
    document_ids: Sequence[uuid.UUID] | None = None,
) -> list[CitablePassage]:
    """Les passages **publiés et autorisés** les plus proches de `query_embedding`.

    1. versions citables lues dans `v_searchable_chunk` (avec les filtres facultatifs) ;
    2. recherche Chroma restreinte à ces versions (`document_version_id $in`) ;
    3. relecture des identifiants dans la vue : seul ce qui y figure est rendu, dans l'ordre
       de distance. Un vecteur périmé (version archivée, remplacée, passage supprimé, ancien
       modèle) ne passe jamais l'étape 3.

    Fonctionne avec la session du rôle `smartcampus_rag_reader`, qui ne lit que cette vue.
    """
    if n_results <= 0:
        return []
    versions = await citable_version_ids(
        session, institution_id=institution_id, language=language, document_ids=document_ids
    )
    if not versions:
        return []
    where: Mapping[str, Any] = (
        {"document_version_id": str(versions[0])}
        if len(versions) == 1
        else {"document_version_id": {"$in": [str(v) for v in versions]}}
    )
    hits = await store.query(
        VectorKind.CHUNK, model, query_embedding, n_results=n_results, where=where
    )
    if not hits:
        return []
    parsed: list[tuple[uuid.UUID, VectorHit]] = []
    for hit in hits:
        try:
            parsed.append((uuid.UUID(hit.id), hit))
        except ValueError:  # identifiant étranger à PostgreSQL : ignoré
            continue
    hit_ids = [chunk_id for chunk_id, _ in parsed]
    v = v_searchable_chunk.c
    rows = (
        await session.execute(
            select(v_searchable_chunk).where(
                v.chunk_id.in_(hit_ids), *_view_filters(institution_id, language, document_ids)
            )
        )
    ).mappings()
    by_id = {row["chunk_id"]: row for row in rows}
    passages: list[CitablePassage] = []
    for chunk_id, hit in parsed:
        # Seule la première occurrence conserve le passage et sa distance.
        row = by_id.pop(chunk_id, None)
        if row is None:
            continue
        passages.append(
            CitablePassage(
                chunk_id=row["chunk_id"],
                content=row["content"],
                distance=hit.distance,
                document_id=row["document_id"],
                document_code=row["code"],
                title_fr=row["title_fr"],
                document_type=row["document_type"],
                document_version_id=row["document_version_id"],
                version_number=row["version_number"],
                language=row["language"],
                page_start=row["page_start"],
                page_end=row["page_end"],
                section_path=row["section_path"],
                institution_id=row["institution_id"],
                vector_metadata=hit.metadata,
                valid_to=row["valid_to"],
            )
        )
    return passages


async def search_text(
    session: AsyncSession,
    store: VectorStore,
    embedder: Embedder,
    question: str,
    *,
    distance: str = "cosine",
    **filters: Any,
) -> list[CitablePassage]:
    """Variante de `search_citable_passages` qui vectorise la question avec `embedder`."""
    [vector] = await asyncio.to_thread(embedder.embed, [question], is_query=True)
    ref = EmbeddingModelRef(
        name=embedder.model_name,
        revision=embedder.model_revision,
        dimension=embedder.dimension,
        distance=distance,
    )
    return await search_citable_passages(
        session, store, query_embedding=vector, model=ref, **filters
    )
