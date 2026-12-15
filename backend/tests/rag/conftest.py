"""Fixtures des tests RAG (SA-46) : base db-test (transaction annulée) + Chroma de test.

Les fixtures de base sont celles de `tests/api` (rôle applicatif, transaction externe annulée
à la fin du test, jeu de données `world`). Le serveur Chroma est `chroma-test` (CHROMA_TEST_URL) :
chaque test a son propre préfixe de collections, supprimées à la fin.
"""

from __future__ import annotations

import uuid
from collections.abc import AsyncIterator

import pytest

from app.core.config import Settings
from app.rag.vector_store import VectorStore
from tests.api.conftest import (  # noqa: F401  (fixtures réexportées pour pytest)
    World,
    api_migrated,
    db_conn,
    db_session,
    world,
)


@pytest.fixture
async def chroma_store() -> AsyncIterator[VectorStore]:
    """Client du Chroma de test, préfixe unique ; test sauté si le serveur ne répond pas."""
    settings = Settings(chroma_collection_prefix=f"sa46{uuid.uuid4().hex[:8]}")
    try:
        store = await VectorStore.connect(settings, test=True)
    except Exception as exc:
        pytest.skip(f"Chroma de test injoignable ({settings.chroma_test_url}) : {exc}")
    if not await store.heartbeat():
        pytest.skip(f"Chroma de test injoignable ({settings.chroma_test_url})")
    yield store
    # Nettoyage : toutes les collections de ce préfixe.
    collections = await store._client.list_collections()
    for c in collections:
        name = c.name if hasattr(c, "name") else c
        if name.startswith(settings.chroma_collection_prefix):
            await store._client.delete_collection(name)
