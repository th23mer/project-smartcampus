"""Choix des composants de la chaîne d'indexation utilisés par le worker (SA-49).

Le worker `vector_sync` (`app/jobs/worker.py`) ne connaît que les interfaces de
`app/rag/pipeline.py` (`TextExtractor`, `Chunker`, `Embedder`) ; ce module décide quelles
implémentations il reçoit, d'après le réglage `RAG_COMPONENTS` :

- `none` (défaut, seule valeur aujourd'hui) : aucun modèle n'est livré, `build_components`
  renvoie `None`. L'appelant **attend** : ses jobs restent en file, jamais de résultat de
  remplacement ;
- les implémentations réelles (extraction SA-44, découpage + embeddings SA-45) s'ajouteront ici
  sous une nouvelle valeur (ex. `local`), **sans modifier le worker**.

L'embedder doit correspondre exactement au modèle d'embedding déclaré en base (nom, révision,
dimension) : sinon le worker laisse les jobs `upsert` en file (voir `worker.py`).
"""

from __future__ import annotations

from dataclasses import dataclass

from sqlalchemy import exists, select
from sqlalchemy.ext.asyncio import AsyncSession

from app.core.config import Settings, get_settings
from app.models import EmbeddingModel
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


def build_components(settings: Settings | None = None) -> RagComponents | None:
    """Composants choisis par `RAG_COMPONENTS` ; `None` tant qu'aucun modèle réel n'est livré."""
    settings = settings or get_settings()
    if settings.rag_components == "none":
        return None
    # Point d'extension SA-44 / SA-45 : ajouter la valeur au `Literal` de la configuration.
    raise ValueError(f"RAG_COMPONENTS inconnu : {settings.rag_components!r}.")


#: Raisons d'attente affichées (worker, `/staff/sync-jobs`, refus de publication).
WAITING_FOR_COMPONENTS = "En attente du modèle : l'extraction et les embeddings ne sont pas livrés."
WAITING_FOR_ACTIVE_MODEL = "En attente du modèle : aucun modèle d'embedding actif."


async def indexing_wait_reason(
    session: AsyncSession, settings: Settings | None = None
) -> str | None:
    """Pourquoi l'indexation attend ; `None` si un modèle est configuré et actif.

    Ne charge aucun modèle : utilisable par l'API.
    """
    settings = settings or get_settings()
    if settings.rag_components == "none":
        return WAITING_FOR_COMPONENTS
    if not await session.scalar(select(exists().where(EmbeddingModel.is_active))):
        return WAITING_FOR_ACTIVE_MODEL
    return None


__all__ = [
    "WAITING_FOR_ACTIVE_MODEL",
    "WAITING_FOR_COMPONENTS",
    "RagComponents",
    "build_components",
    "indexing_wait_reason",
]
