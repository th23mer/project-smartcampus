"""Choix des composants de la chaîne d'indexation utilisés par le worker (SA-49).

Le worker `vector_sync` (`app/jobs/worker.py`) ne connaît que les interfaces de
`app/rag/pipeline.py` (`TextExtractor`, `Chunker`, `Embedder`) ; ce module décide quelles
implémentations il reçoit, d'après le réglage `RAG_COMPONENTS` :

- `fake` (défaut, seul choix aujourd'hui) : faux déterministes de `app/rag/fakes.py`, sans
  aucun modèle ni dépendance ;
- les implémentations réelles (extraction SA-44, découpage + embeddings SA-45) s'ajouteront ici
  sous une nouvelle valeur (ex. `local`), **sans modifier le worker**.

L'embedder doit correspondre exactement au modèle d'embedding déclaré en base (nom, révision,
dimension) : sinon le worker laisse les jobs `upsert` en file (voir `worker.py`).
"""

from __future__ import annotations

from dataclasses import dataclass

from app.core.config import Settings, get_settings
from app.rag.fakes import FakeChunker, FakeEmbedder, FakeTextExtractor
from app.rag.pipeline import Chunker, Embedder, TextExtractor


@dataclass(frozen=True)
class RagComponents:
    """Les trois étapes de la chaîne d'indexation."""

    extractor: TextExtractor
    chunker: Chunker
    embedder: Embedder

    @property
    def label(self) -> str:
        """Description courte (journaux, compte rendu des jobs)."""
        return (
            f"{self.extractor.extractor_version} / {self.chunker.chunker_version} / "
            f"{self.embedder.model_name}@{self.embedder.model_revision} "
            f"({self.embedder.dimension} d)"
        )


def fake_components(dimension: int = 64) -> RagComponents:
    """Faux déterministes (tests, démonstration sans modèle)."""
    return RagComponents(
        extractor=FakeTextExtractor(),
        chunker=FakeChunker(),
        embedder=FakeEmbedder(dimension=dimension),
    )


def build_components(settings: Settings | None = None) -> RagComponents:
    """Composants choisis par `RAG_COMPONENTS` (`fake` par défaut)."""
    settings = settings or get_settings()
    if settings.rag_components == "fake":
        return fake_components()
    # Point d'extension SA-44 / SA-45 : ajouter la valeur au `Literal` de la configuration.
    raise ValueError(f"RAG_COMPONENTS inconnu : {settings.rag_components!r}.")


__all__ = ["RagComponents", "build_components", "fake_components"]
