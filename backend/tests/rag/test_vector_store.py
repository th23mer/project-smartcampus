"""Base vectorielle Chroma (`app/rag/vector_store.py`, décision du 2026-11-29).

Les tests marqués `chroma` utilisent le serveur jetable `chroma-test` (CHROMA_TEST_URL) ;
ils sont ignorés s'il ne répond pas. Vecteurs écrits dans le test, de petite dimension.
"""

from __future__ import annotations

import uuid

import pytest

from app.core.config import Settings
from app.rag.vector_store import EmbeddingModelRef, VectorKind, VectorStore, collection_name

MODELE = EmbeddingModelRef(name="BAAI/bge-m3", revision="r1", dimension=4)


def test_nom_de_collection_valide_pour_chroma() -> None:
    name = collection_name("smartcampus", VectorKind.CHUNK, MODELE)
    assert name == "smartcampus__chunks__BAAI-bge-m3__r1"
    other = collection_name("smartcampus", VectorKind.KNOWLEDGE_GAP, MODELE)
    assert other != name


@pytest.fixture
async def store():
    # Préfixe unique : chaque test a ses propres collections, supprimées à la fin.
    settings = Settings(chroma_collection_prefix=f"test{uuid.uuid4().hex[:8]}")
    try:
        vs = await VectorStore.connect(settings, test=True)
    except Exception as exc:
        pytest.skip(f"Chroma de test injoignable ({settings.chroma_test_url}) : {exc}")
    if not await vs.heartbeat():
        pytest.skip(f"Chroma de test injoignable ({settings.chroma_test_url})")
    yield vs
    for kind in VectorKind:
        await vs.drop_collection(kind, MODELE)


@pytest.mark.chroma
async def test_upsert_query_delete(store: VectorStore) -> None:
    ids = [str(uuid.uuid4()) for _ in range(3)]
    vectors = [[1, 0, 0, 0], [0, 1, 0, 0], [0.9, 0.1, 0, 0]]
    metas = [
        {"document_version_id": "v1"},
        {"document_version_id": "v1"},
        {"document_version_id": "v2"},
    ]
    await store.upsert(VectorKind.CHUNK, MODELE, ids, vectors, metas)

    hits = await store.query(VectorKind.CHUNK, MODELE, [1, 0, 0, 0], n_results=2)
    assert [h.id for h in hits] == [ids[0], ids[2]]
    assert hits[0].distance <= hits[1].distance

    # Idempotent : même id = remplacement.
    await store.upsert(VectorKind.CHUNK, MODELE, [ids[0]], [[0, 0, 1, 0]], [metas[0]])
    hits = await store.query(VectorKind.CHUNK, MODELE, [1, 0, 0, 0], n_results=1)
    assert hits[0].id == ids[2]

    # Suppression d'une version entière par filtre de métadonnées.
    await store.delete(VectorKind.CHUNK, MODELE, where={"document_version_id": "v1"})
    hits = await store.query(VectorKind.CHUNK, MODELE, [1, 0, 0, 0], n_results=5)
    assert [h.id for h in hits] == [ids[2]]


@pytest.mark.chroma
async def test_dimension_et_garde_fous(store: VectorStore) -> None:
    with pytest.raises(ValueError, match="dimension"):
        await store.upsert(VectorKind.CHUNK, MODELE, ["a"], [[1, 0]])
    with pytest.raises(ValueError, match="ids ou where"):
        await store.delete(VectorKind.CHUNK, MODELE)
    # Collections séparées par type : une question de lacune n'apparaît pas dans les passages.
    await store.upsert(VectorKind.KNOWLEDGE_GAP, MODELE, ["q1"], [[1, 0, 0, 0]])
    assert await store.query(VectorKind.CHUNK, MODELE, [1, 0, 0, 0]) == []
