"""Recherche dans les versions officielles via le rôle PostgreSQL de lecture RAG (SA-53).

- l'outil n'existe pour l'agent que si BGE-M3 et le lecteur RAG sont configurés
  (`is_configured`) : sinon il n'est ni proposé au LLM ni exécutable ;
- décision du 15/12 : les frais et montants passent **uniquement** par `get_fees`. Le code
  écarte donc tout passage qui énonce un montant (`states_amount`, règle déterministe) et le
  signale au modèle dans le résultat ; la consigne du prompt n'est qu'une seconde barrière.
"""

from __future__ import annotations

import asyncio
import logging
import re
import uuid
from functools import lru_cache
from pathlib import Path
from threading import Lock
from typing import TYPE_CHECKING, Literal

from pydantic import BaseModel, ConfigDict, Field
from sqlalchemy import func, select
from sqlalchemy.ext.asyncio import AsyncSession, create_async_engine
from sqlalchemy.pool import NullPool

from app.core.config import Settings
from app.core.errors import AppError, ErrorCode
from app.models import Institution
from app.rag.components import RagComponents, build_components
from app.rag.indexing import CitablePassage, check_embedder, get_active_model, search_text
from app.rag.reranking import rerank_passages
from app.rag.vector_store import VectorStore
from app.schemas.catalogue_common import SourceRef
from app.services.catalogue.publication import official_filter

if TYPE_CHECKING:
    from app.agents.tools_registry import CallerContext

logger = logging.getLogger(__name__)
_load_lock = Lock()

#: Passages demandés en plus à la recherche, pour compenser ceux écartés (montants).
_EXTRA_RESULTS = 5
_MAX_FETCH = 20

# --- Montants : écartés en code (décision du 15/12, frais via get_fees seulement) -------------

#: Monnaies (français, arabe, abréviations). Bornes : ni lettre avant, ni lettre après.
_CURRENCY = r"(?:dinars?|DT|TND|د\.?\s?ت|دينارا?|دنانير|euros?|EUR|€)"
#: \s couvre aussi les espaces insécables (motif Unicode).
_NUMBER = r"\d+(?:[\s.,']\d+)*"
_NO_LETTER_BEFORE = r"(?<![^\W\d_])"
_NO_LETTER_AFTER = r"(?![^\W\d_])"
_AMOUNT_RE = re.compile(
    rf"{_NUMBER}\s*{_CURRENCY}{_NO_LETTER_AFTER}"
    rf"|{_NO_LETTER_BEFORE}{_CURRENCY}\s*:?\s*\d",
    re.IGNORECASE,
)
#: Nombre d'au moins deux chiffres qui n'est pas une année (2026, 2026-2027).
_BARE_NUMBER = r"(?<!\d)(?!(?:19|20)\d{2}(?!\d))\d{2,}(?:[\s.,]\d{3})*(?!\d)"
#: Rubrique de frais (titre de section).
_FEE_HEADING_RE = re.compile(
    r"frais|tarif|scolarit[ée]|droits?\s+d['’]inscription|رسوم|معاليم", re.IGNORECASE
)
#: Mot de frais suivi d'un nombre dans la même phrase (« Frais d'inscription : 450 »).
_FEE_WORDS_THEN_NUMBER_RE = re.compile(
    rf"(?:frais|tarifs?|droits?\s+d['’]inscription|رسوم|معاليم)[^.\n]{{0,60}}?{_BARE_NUMBER}",
    re.IGNORECASE,
)
_BARE_NUMBER_RE = re.compile(_BARE_NUMBER)

#: Note ajoutée au résultat quand des passages ont été écartés.
FEES_NOTICE = (
    "{count} passage(s) mentionnant un montant ont été écartés : les frais et montants "
    "sont donnés uniquement par l'outil get_fees."
)


def states_amount(content: str, section_path: str | None = None) -> bool:
    """Vrai si le passage énonce un montant (monnaie, ou rubrique de frais chiffrée)."""
    section = section_path or ""
    if _AMOUNT_RE.search(content) or _AMOUNT_RE.search(section):
        return True
    if _FEE_WORDS_THEN_NUMBER_RE.search(content):
        return True
    return bool(_FEE_HEADING_RE.search(section) and _BARE_NUMBER_RE.search(content))


def is_configured(settings: Settings) -> bool:
    """BGE-M3 chargeable et lecteur RAG défini : sinon l'outil n'est pas offert à l'agent."""
    return bool(
        settings.rag_components == "bge-m3"
        and settings.bge_m3_onnx_dir
        and settings.rag_reader_database_url
    )


class SearchDocumentsInput(BaseModel):
    model_config = ConfigDict(extra="forbid", str_strip_whitespace=True)

    question: str = Field(min_length=1, max_length=1000)
    institution: Literal["IIT", "ISB"] | None = None
    n_results: int = Field(default=5, ge=1, le=10, strict=True)


@lru_cache(maxsize=1)
def _components(directory: Path) -> RagComponents:
    components = build_components(
        Settings(rag_components="bge-m3", bge_m3_onnx_dir=directory, _env_file=None)
    )
    if components is None:
        raise AppError(ErrorCode.SERVICE_UNAVAILABLE)
    return components


def _load(directory: Path) -> RagComponents:
    # Sérialiser le premier chargement même si deux conversations démarrent ensemble.
    with _load_lock:
        return _components(directory)


def _score(passage: CitablePassage) -> float:
    # Chroma : distance = 1 - similarité pour cosine et ip sur vecteurs normalisés.
    return max(0.0, min(1.0, 1.0 - passage.distance))


def _result(passage: CitablePassage, institution: str | None) -> dict:
    source = SourceRef(
        entity_type="document_version",
        entity_id=passage.document_version_id,
        version=passage.version_number,
        # La vue citable n'expose ni la date de publication ni le début de validité.
        published_at=None,
        valid_from=None,
        valid_to=passage.valid_to,
    )
    return {
        "score": _score(passage),
        "chunk_id": str(passage.chunk_id),
        "document_version_id": str(passage.document_version_id),
        "title": passage.title_fr,
        "content": passage.content,
        "institution": institution,
        "page_start": passage.page_start,
        "page_end": passage.page_end,
        "section_path": passage.section_path,
        "source": source.model_dump(mode="json"),
    }


async def run(ctx: CallerContext, params: SearchDocumentsInput) -> dict:
    settings = ctx.settings
    url = settings.rag_reader_database_url
    directory = settings.bge_m3_onnx_dir
    if not is_configured(settings) or url is None or directory is None:
        raise AppError(
            ErrorCode.SERVICE_UNAVAILABLE, message="Recherche documentaire indisponible."
        )

    rows = await ctx.session.execute(
        select(Institution.id, Institution.code).where(official_filter(Institution, ctx.today))
    )
    codes = {row.id: row.code for row in rows}
    institution_id = None
    if params.institution is not None:
        by_code = {code: key for key, code in codes.items()}
        if params.institution not in by_code:
            raise AppError(
                ErrorCode.NOT_FOUND,
                message="Établissement non publié.",
                details={"institution": params.institution},
            )
        institution_id = by_code[params.institution]

    try:
        model = await get_active_model(ctx.session)
        if model.distance not in {"cosine", "inner_product"}:
            raise ValueError("Distance incompatible avec le score de similarité")
        components = await asyncio.to_thread(_load, directory)
        check_embedder(components.embedder, model)
        store = await VectorStore.connect(settings)
        engine = create_async_engine(url, poolclass=NullPool)
        try:
            async with AsyncSession(engine) as reader:
                if await reader.scalar(select(func.current_user())) != "smartcampus_rag_reader":
                    raise AppError(ErrorCode.SERVICE_UNAVAILABLE)
                passages = await search_text(
                    reader,
                    store,
                    components.embedder,
                    params.question,
                    distance=model.distance,
                    institution_id=institution_id,
                    n_results=min(params.n_results + _EXTRA_RESULTS, _MAX_FETCH),
                )
        finally:
            await engine.dispose()
    except AppError:
        raise
    except Exception as exc:
        logger.warning("Recherche documentaire indisponible (%s)", type(exc).__name__)
        raise AppError(
            ErrorCode.SERVICE_UNAVAILABLE, message="Recherche documentaire indisponible."
        ) from exc

    data = build_results(
        passages,
        codes,
        params.n_results,
        rerank_question=params.question if settings.rag_bm25_enabled else None,
    )
    return {"ok": True, "data": data}


def build_results(
    passages: list[CitablePassage],
    codes: dict[uuid.UUID, str],
    n_results: int,
    *,
    rerank_question: str | None = None,
) -> dict:
    """Résultat rendu au modèle : passages sans montant, au plus `n_results`, et une note
    si des passages ont été écartés (frais : get_fees seulement)."""
    eligible = []
    withheld_scores = []
    for passage in passages:
        if states_amount(passage.content, passage.section_path):
            withheld_scores.append(_score(passage))
        else:
            eligible.append(passage)
    if rerank_question is not None:
        eligible = rerank_passages(rerank_question, eligible)
    results = [_result(p, codes.get(p.institution_id)) for p in eligible[:n_results]]
    data: dict = {"results": results, "total": len(results)}
    if withheld_scores:
        data["notice"] = FEES_NOTICE.format(count=len(withheld_scores))
        data["withheld_score"] = max(withheld_scores)
    return data
