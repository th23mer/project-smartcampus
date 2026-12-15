"""Modèle d'embedding actif (SA-14 : un seul actif, dimension = EMBEDDING_DIM = 1024).

NOM PROVISOIRE : le choix du modèle d'embedding revient à E4 (Waddah, Ossema). `BAAI/bge-m3`
(multilingue, 1024 dimensions, licence MIT) n'est qu'un candidat plausible pour que le schéma RAG
soit utilisable en dev ; la révision `provisoire-sa18` le signale. Modèle pré-entraîné
« sur étagère » : à justifier dans le journal des décisions s'il est retenu.

Modèle actif en dev (décision du 2026-12-15) : tant que `RAG_COMPONENTS=fake`, le worker
n'indexe qu'avec le faux embedder de `app/rag/fakes.py` ; le seed active donc
`FAKE_EMBEDDING_MODEL` (mêmes nom, révision et dimension que `FakeEmbedder`) et enregistre
`BAAI/bge-m3` **inactif**. Base déjà semée : `scripts/activate_fake_embedder.py`.
"""

from __future__ import annotations

from app.rag.fakes import FakeEmbedder

EMBEDDING_MODEL: dict = {
    "name": "BAAI/bge-m3",
    "revision": "provisoire-sa18",
    "dimension": 1024,
    "distance": "cosine",
    "max_input_tokens": 8192,
    "is_active": True,
}

_FAKE = FakeEmbedder()

#: Faux embedder déterministe (hachage), actif en dev tant que `RAG_COMPONENTS=fake`.
FAKE_EMBEDDING_MODEL: dict = {
    "name": _FAKE.model_name,
    "revision": _FAKE.model_revision,
    "dimension": _FAKE.dimension,
    "distance": "cosine",
    "max_input_tokens": None,
    "is_active": True,
}


def active_model_name(rag_components: str) -> tuple[str, str]:
    """(nom, révision) du modèle à rendre actif selon `RAG_COMPONENTS`."""
    if rag_components == "fake":
        return FAKE_EMBEDDING_MODEL["name"], FAKE_EMBEDDING_MODEL["revision"]
    return EMBEDDING_MODEL["name"], EMBEDDING_MODEL["revision"]
