"""Traitement des jobs `equivalence_analysis` par le worker (SA-70, SA-71).

Chaque tâche se fait en deux temps, comme l'indexation : `prepare_*` (lecture du fichier, LLM,
embeddings) **hors transaction**, puis une fonction d'écriture que le worker exécute dans une
transaction courte avec la fin du job. Sans LLM configuré ou sans embedder,
`ModelUnavailableError` remet le job en file : aucun résultat de remplacement n'est écrit. Un LLM
qui échoue pendant une justification ne bloque pas la comparaison : le calcul est enregistré et la
justification reste vide.
"""

from __future__ import annotations

import asyncio
import logging
import uuid
from collections.abc import Awaitable, Callable, Mapping, Sequence
from dataclasses import dataclass
from decimal import Decimal
from typing import Any

import httpx
from sqlalchemy import select
from sqlalchemy.ext.asyncio import AsyncSession

from app.core.config import EquivalenceSettings, Settings
from app.core.errors import AppError, ErrorCode
from app.core.storage import FileStorage
from app.models import (
    CandidateAttachment,
    EquivalenceItem,
    EquivalenceReport,
    EquivalenceRequest,
    Job,
)
from app.rag.pipeline import Embedder, check_embeddings
from app.services.equivalences import extraction, rationale
from app.services.equivalences.access import REQUEST_ENTITY, record
from app.services.equivalences.catalogue import official_subjects
from app.services.equivalences.comparison import (
    ComparisonResult,
    SubjectFacts,
    compare,
    texts_to_embed,
)
from app.services.equivalences.pdf_text import pdf_pages
from app.services.equivalences.queue import (
    COMPARISON,
    EMBEDDER_MISSING,
    EXTRACTION,
    JOB_TYPE,
    LLM_UNREACHABLE,
    LlmOutputError,
    LlmTimeoutError,
    ModelUnavailableError,
    missing_model,
)
from app.services.preregistrations import now_utc

logger = logging.getLogger("app.jobs.equivalence")

#: (statut final du job, résultat enregistré sur le job).
JobResult = tuple[str, dict[str, Any]]
Writer = Callable[[AsyncSession], Awaitable[JobResult]]

#: Réponses HTTP qui signalent une requête refusée, pas un serveur absent.
REFUSED_STATUSES = frozenset({400, 413, 422})
DOCUMENT_LABELS = {"grade_transcript": "relevé de notes", "syllabus": "descriptif de cours"}


@dataclass(frozen=True)
class EquivalenceContext:
    session_factory: Callable[[], AsyncSession]
    storage: FileStorage
    settings: Settings
    http: httpx.AsyncClient
    embedder: Embedder | None


class StaleAnalysisError(Exception):
    """La demande a changé pendant le calcul : nouvel essai avec les lignes à jour."""


def _skip(reason: str) -> Writer:
    async def write(_: AsyncSession) -> JobResult:
        return "skipped", {"reason": reason}

    return write


def _model_error(exc: AppError) -> Exception:
    """Serveur injoignable → attendre ; délai dépassé, requête refusée ou réponse vide → erreur."""
    cause = exc.__context__
    if exc.code == ErrorCode.LLM_TIMEOUT and not isinstance(cause, httpx.ConnectTimeout):
        return LlmTimeoutError()
    if isinstance(cause, httpx.HTTPStatusError):
        refused = cause.response.status_code in REFUSED_STATUSES
        return exc if refused else ModelUnavailableError(LLM_UNREACHABLE)
    return ModelUnavailableError(LLM_UNREACHABLE) if isinstance(cause, httpx.HTTPError) else exc


async def prepare(ctx: EquivalenceContext, job_id: uuid.UUID) -> Writer:
    """Fait le travail long du job et renvoie l'écriture à exécuter."""
    async with ctx.session_factory() as session:
        payload = await session.scalar(select(Job.payload).where(Job.id == job_id))
    assert payload is not None
    task, target_id = payload["task"], uuid.UUID(payload["target_id"])
    missing = missing_model(ctx.settings, EXTRACTION)
    if missing is not None:
        raise ModelUnavailableError(missing)
    try:
        if task == EXTRACTION:
            return await _prepare_extraction(ctx, target_id)
        if task == COMPARISON:
            return await _prepare_comparison(ctx, target_id, job_id)
    except AppError as exc:
        if exc.code in (ErrorCode.LLM_UNAVAILABLE, ErrorCode.LLM_TIMEOUT):
            raise _model_error(exc) from exc
        raise
    raise ValueError(f"Tâche d'équivalence inconnue : {task!r}")


# --- Lecture d'une pièce -------------------------------------------------------------------------


async def _prepare_extraction(ctx: EquivalenceContext, document_id: uuid.UUID) -> Writer:
    async with ctx.session_factory() as session:
        document = await session.get(CandidateAttachment, document_id)
    if document is None:
        return _skip("document_deleted")
    data = await ctx.storage.get(document.storage_path)
    pages, unread = await asyncio.to_thread(pdf_pages, data, ctx.settings.equivalence.pdf_max_pages)
    result = await extraction.extract_subjects(
        ctx.settings,
        ctx.http,
        pages,
        DOCUMENT_LABELS[document.attachment_type],
        spans_pages=document.attachment_type == "syllabus",
    )

    async def write(session: AsyncSession) -> JobResult:
        row = await session.get(CandidateAttachment, document_id, with_for_update=True)
        if row is None:
            return "skipped", {"reason": "document_deleted"}
        row.extraction = {**result.to_json(), "unread_pages": unread}
        row.extraction_error = None
        row.extraction_model = result.model
        row.extraction_prompt_version = extraction.PROMPT_VERSION
        row.extracted_at = now_utc()
        return "succeeded", {
            "task": EXTRACTION,
            "subjects": len(result.subjects),
            "rejected": len(result.rejected),
            "unread_pages": len(unread),
        }

    return write


# --- Comparaison au programme officiel -----------------------------------------------------------


def _origin(item: EquivalenceItem) -> SubjectFacts:
    return SubjectFacts(
        id=item.id,
        name=item.origin_subject_label,
        content=item.origin_content,
        competencies=item.origin_competencies,
        credits=item.origin_credits,
        hours=None if item.origin_hours is None else Decimal(item.origin_hours),
        grade=item.origin_grade,
    )


async def _items(session: AsyncSession, request_id: uuid.UUID) -> list[EquivalenceItem]:
    return list(
        await session.scalars(
            select(EquivalenceItem)
            .where(EquivalenceItem.equivalence_request_id == request_id)
            .order_by(EquivalenceItem.position, EquivalenceItem.id)
        )
    )


def _state(items: Sequence[EquivalenceItem]) -> set[tuple[Any, ...]]:
    """Lignes et décisions prises en compte par le calcul."""
    return {(i.id, i.decision, i.final_target_subject_id, i.final_credits) for i in items}


async def _rationales(
    ctx: EquivalenceContext, result: ComparisonResult
) -> dict[uuid.UUID, str | None]:
    """Justifications par ligne ; un échec du LLM laisse la ligne sans texte."""
    texts: dict[uuid.UUID, str | None] = {}
    for line in result.lines:
        if line.target is None:
            continue
        try:
            texts[line.origin.id] = await rationale.write_rationale(ctx.settings, ctx.http, line)
        except LlmOutputError as exc:
            logger.warning("Justification écartée : %s", exc)
        except AppError as exc:
            if exc.code not in (ErrorCode.LLM_UNAVAILABLE, ErrorCode.LLM_TIMEOUT):
                raise
            error = _model_error(exc)
            logger.warning("Justification impossible : %s", error)
            if isinstance(error, ModelUnavailableError | LlmTimeoutError):
                break  # serveur absent ou trop lent : inutile d'insister pour chaque ligne
    return texts


async def _embed(embedder: Embedder, texts: Sequence[str]) -> dict[str, list[float]]:
    vectors = await asyncio.to_thread(embedder.embed, texts)
    check_embeddings(texts, vectors, dimension=embedder.dimension, normalized=False)
    return dict(zip(texts, vectors, strict=True))


async def _prepare_comparison(
    ctx: EquivalenceContext, request_id: uuid.UUID, job_id: uuid.UUID
) -> Writer:
    async with ctx.session_factory() as session:
        request = await session.get(EquivalenceRequest, request_id)
        if request is None or request.status != "analysis_in_progress":
            return _skip("request_not_waiting")
        if ctx.embedder is None:
            raise ModelUnavailableError(EMBEDDER_MISSING)
        items = await _items(session, request_id)
        # Lignes déjà décidées : une ligne refusée sort du calcul, une ligne accordée y est fixée.
        origins = [_origin(item) for item in items if item.decision == "proposed"]
        granted = {
            item.final_target_subject_id: item.final_credits or Decimal(0)
            for item in items
            if item.final_target_subject_id is not None
        }
        state = _state(items)
        targets = await official_subjects(
            session, request.target_curriculum_id, request.target_level
        )
    embedder = ctx.embedder
    vectors = await _embed(embedder, texts_to_embed(origins, targets))
    result = compare(origins, targets, vectors, ctx.settings.equivalence, granted)
    rationales = await _rationales(ctx, result)
    model = ctx.settings.llm_model
    assert model is not None  # LLM configuré, vérifié dans prepare()
    content = report_content(result, ctx.settings.equivalence, rationales)

    async def write(session: AsyncSession) -> JobResult:
        locked = await session.get(EquivalenceRequest, request_id, with_for_update=True)
        if locked is None or locked.status != "analysis_in_progress":
            return "skipped", {"reason": "request_not_waiting"}
        current = await _items(session, request_id)
        if _state(current) != state:
            raise StaleAnalysisError("Lignes modifiées pendant l'analyse : calcul à refaire.")
        rows = {row.id: row for row in current}
        for line in result.lines:
            row = rows[line.origin.id]
            row.ai_target_subject_id = line.target.id if line.target else None
            row.ai_verdict = line.verdict
            row.ai_confidence = line.score
            row.ai_criteria = line.criteria_json()
            row.ai_rationale = rationales.get(line.origin.id)
        session.add(
            EquivalenceReport(
                equivalence_request_id=request_id,
                job_id=job_id,
                indicative_rate=result.rate,
                content=content,
                llm_model=model,
                prompt_version=rationale.PROMPT_VERSION,
                embedding_model=f"{embedder.model_name}@{embedder.model_revision}",
                created_at=now_utc(),
            )
        )
        locked.ai_model = model
        locked.ai_prompt_version = rationale.PROMPT_VERSION
        locked.ai_analysed_at = now_utc()
        locked.status = "analysis_ready"
        record(
            session,
            REQUEST_ENTITY,
            request_id,
            "analysis_in_progress",
            "analysis_ready",
            "ai_agent",
            None,
            metadata={"job_id": str(job_id)},
        )
        return "succeeded", {
            "task": COMPARISON,
            "lines": len(result.lines),
            "indicative_rate": None if result.rate is None else str(result.rate),
        }

    return write


def report_content(
    result: ComparisonResult,
    config: EquivalenceSettings,
    rationales: Mapping[uuid.UUID, str | None],
) -> dict[str, Any]:
    """Contenu figé du rapport : résultat, justifications, détail du calcul et réglages utilisés."""

    def official(subject: SubjectFacts) -> dict[str, Any]:
        return {
            "id": str(subject.id),
            "name": subject.name,
            "semester": subject.semester,
            "credits": None if subject.credits is None else str(subject.credits),
        }

    return {
        "rate_reason": result.rate_reason,
        "total_credits": str(result.total_credits),
        "covered_credits": str(result.covered_credits),
        "missing_subjects": [official(s) for s in result.missing_subjects],
        "unassessed_subjects": [official(s) for s in result.unassessed_subjects],
        "lines": [
            {
                "item_id": str(line.origin.id),
                "origin_name": line.origin.name,
                "target": official(line.target) if line.target else None,
                "score": line.score,
                "verdict": line.verdict,
                "rationale": rationales.get(line.origin.id),
                **line.criteria_json(),
            }
            for line in result.lines
        ],
        "settings": config.model_dump(),
    }


# --- Échec définitif -----------------------------------------------------------------------------


async def mark_failed(session: AsyncSession, job_ids: Sequence[uuid.UUID]) -> None:
    """Pièce : lecture en erreur. Demande : revue entièrement manuelle (SA-3 P4 n° 7)."""
    jobs = await session.execute(
        select(Job.id, Job.payload, Job.last_error_code).where(
            Job.id.in_(list(job_ids)), Job.job_type == JOB_TYPE
        )
    )
    for job_id, payload, code in jobs.all():
        target_id = uuid.UUID(payload["target_id"])
        if payload["task"] == EXTRACTION:
            document = await session.get(CandidateAttachment, target_id, with_for_update=True)
            if document is not None:
                document.extraction_error = code
            continue
        request = await session.get(EquivalenceRequest, target_id, with_for_update=True)
        if request is None or request.status != "analysis_in_progress":
            continue
        request.status = "under_review"
        record(
            session,
            REQUEST_ENTITY,
            request.id,
            "analysis_in_progress",
            "under_review",
            "system",
            None,
            reason="Analyse automatique impossible : examen manuel.",
            metadata={"job_id": str(job_id), "error_code": code},
        )


__all__ = ["EquivalenceContext", "Writer", "mark_failed", "prepare", "report_content"]
