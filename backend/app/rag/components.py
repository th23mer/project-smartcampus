"""Choix des composants de la chaîne d'indexation utilisés par le worker (SA-49).

Le worker `vector_sync` (`app/jobs/worker.py`) ne connaît que les interfaces de
`app/rag/pipeline.py` (`TextExtractor`, `Chunker`, `Embedder`) ; ce module décide quelles
implémentations il reçoit, d'après le réglage `RAG_COMPONENTS` :

- `none` (défaut) : aucun modèle chargé, `build_components`
  renvoie `None`. L'appelant **attend** : ses jobs restent en file, jamais de résultat de
  remplacement ;
- `bge-m3` : extraction PDF/DOCX et modèle ONNX local.

L'embedder doit correspondre exactement au modèle d'embedding déclaré en base (nom, révision,
dimension) : sinon le worker laisse les jobs `upsert` en file (voir `worker.py`).
"""

from __future__ import annotations

from dataclasses import dataclass

from sqlalchemy import select
from sqlalchemy.ext.asyncio import AsyncSession

from app.core.config import Settings, get_settings
from app.models import EmbeddingModel
from app.rag.bge_m3 import BgeM3Embedder
from app.rag.extraction import DocumentExtractor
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
    """Charge les composants locaux au démarrage du worker."""
    settings = settings or get_settings()
    if settings.rag_components == "none":
        return None
    if settings.rag_components == "bge-m3":
        if settings.bge_m3_onnx_dir is None:
            raise ValueError("BGE_M3_ONNX_DIR requis pour RAG_COMPONENTS=bge-m3.")
        embedder = BgeM3Embedder.from_local(settings.bge_m3_onnx_dir)
        return RagComponents(DocumentExtractor(), embedder.chunker(embedder.chunk_tokens), embedder)
    raise ValueError(f"RAG_COMPONENTS inconnu : {settings.rag_components!r}.")


#: Raisons d'attente affichées (worker, `/staff/sync-jobs`, refus de publication).
WAITING_FOR_COMPONENTS = "En attente du modèle : indexation désactivée (RAG_COMPONENTS=none)."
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
    model = await session.scalar(select(EmbeddingModel).where(EmbeddingModel.is_active))
    if model is None:
        return WAITING_FOR_ACTIVE_MODEL
    if settings.rag_components == "bge-m3" and (model.name, model.revision, model.dimension) != (
        BgeM3Embedder.model_name,
        BgeM3Embedder.model_revision,
        BgeM3Embedder.dimension,
    ):
        return "En attente du modèle : modèle actif incompatible avec BGE-M3."
    return None


__all__ = [
    "WAITING_FOR_ACTIVE_MODEL",
    "WAITING_FOR_COMPONENTS",
    "RagComponents",
    "build_components",
    "indexing_wait_reason",
]
