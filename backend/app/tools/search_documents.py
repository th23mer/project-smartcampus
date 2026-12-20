"""Recherche dans les versions officielles via le rôle PostgreSQL de lecture RAG."""

from __future__ import annotations

import asyncio
import logging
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
from app.rag.vector_store import VectorStore
from app.schemas.catalogue_common import SourceRef
from app.services.catalogue.publication import official_filter

if TYPE_CHECKING:
    from app.agents.tools_registry import CallerContext

logger = logging.getLogger(__name__)
_load_lock = Lock()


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


def _result(passage: CitablePassage, institution: str | None) -> dict:
    source = SourceRef(
        entity_type="document_version",
        entity_id=passage.document_version_id,
        version=passage.version_number,
        published_at=None,
        valid_from=None,
        valid_to=None,
    )
    return {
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
    if not url or settings.rag_components != "bge-m3" or not directory:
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
            raise AppError(ErrorCode.SERVICE_UNAVAILABLE, message="Établissement non disponible.")
        institution_id = by_code[params.institution]

    try:
        model = await get_active_model(ctx.session)
        components = await asyncio.to_thread(_load, directory)
        check_embedder(components.embedder, model)
        store = await VectorStore.connect(settings)
        engine = create_async_engine(url, poolclass=NullPool)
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
                n_results=params.n_results,
            )
    except AppError:
        raise
    except Exception as exc:
        logger.warning("Recherche documentaire indisponible (%s)", type(exc).__name__)
        raise AppError(
            ErrorCode.SERVICE_UNAVAILABLE, message="Recherche documentaire indisponible."
        ) from exc

    results = [_result(p, codes.get(p.institution_id)) for p in passages]
    return {"ok": True, "data": {"results": results, "total": len(results)}}
