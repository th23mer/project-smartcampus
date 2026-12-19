"""Traitement des jobs `equivalence_analysis` par le worker (SA-70, SA-71).

Chaque tâche se fait en deux temps, comme l'indexation : `prepare_*` (lecture du fichier, LLM,
embeddings) **hors transaction**, puis une fonction d'écriture que le worker exécute dans une
transaction courte avec la fin du job. Sans LLM ou sans embedder, `ModelUnavailableError` remet
le job en file : aucun résultat de remplacement n'est écrit.
"""

from __future__ import annotations

import asyncio
import uuid
from collections.abc import Awaitable, Callable, Sequence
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
    ModelUnavailableError,
    missing_model,
)
from app.services.preregistrations import now_utc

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


def _skip(reason: str) -> Writer:
    async def write(_: AsyncSession) -> JobResult:
        return "skipped", {"reason": reason}

    return write


def _model_error(exc: AppError) -> Exception:
    """Serveur injoignable ou muet → attendre ; requête refusée ou réponse vide → erreur."""
    if exc.code == ErrorCode.LLM_TIMEOUT:
        return ModelUnavailableError(LLM_UNREACHABLE)
    cause = exc.__context__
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
    pages = await asyncio.to_thread(pdf_pages, data, ctx.settings.equivalence.pdf_max_pages)
    result = await extraction.extract_subjects(
        ctx.settings, ctx.http, pages, DOCUMENT_LABELS[document.attachment_type]
    )

    async def write(session: AsyncSession) -> JobResult:
        row = await session.get(CandidateAttachment, document_id, with_for_update=True)
        if row is None:
            return "skipped", {"reason": "document_deleted"}
        row.extraction = result.to_json()
        row.extraction_error = None
        row.extraction_model = result.model
        row.extraction_prompt_version = extraction.PROMPT_VERSION
        row.extracted_at = now_utc()
        return "succeeded", {
            "task": EXTRACTION,
            "subjects": len(result.subjects),
            "rejected": len(result.rejected),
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
        items = await session.scalars(
            select(EquivalenceItem)
            .where(EquivalenceItem.equivalence_request_id == request_id)
            .order_by(EquivalenceItem.position, EquivalenceItem.id)
        )
        origins = [_origin(item) for item in items]
        targets = await official_subjects(
            session, request.target_curriculum_id, request.target_level
        )
    embedder = ctx.embedder
    vectors = await _embed(embedder, texts_to_embed(origins, targets))
    result = compare(origins, targets, vectors, ctx.settings.equivalence)

    rationales: dict[uuid.UUID, str | None] = {}
    model = ctx.settings.llm_model
    for line in result.lines:
        if line.target is not None:
            text, answer = await rationale.write_rationale(ctx.settings, ctx.http, line)
            rationales[line.origin.id] = text
            model = answer.model or model
    assert model is not None  # LLM configuré, vérifié dans prepare()
    content = report_content(result, ctx.settings.equivalence)

    async def write(session: AsyncSession) -> JobResult:
        locked = await session.get(EquivalenceRequest, request_id, with_for_update=True)
        if locked is None or locked.status != "analysis_in_progress":
            return "skipped", {"reason": "request_not_waiting"}
        rows = {
            row.id: row
            for row in await session.scalars(
                select(EquivalenceItem).where(
                    EquivalenceItem.equivalence_request_id == request_id,
                    EquivalenceItem.decision == "proposed",
                )
            )
        }
        for line in result.lines:
            row = rows.get(line.origin.id)
            if row is None:  # déjà décidée par un responsable : on n'y touche pas
                continue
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


def report_content(result: ComparisonResult, config: EquivalenceSettings) -> dict[str, Any]:
    """Contenu figé du rapport : résultat, détail du calcul et réglages utilisés."""

    def official(subject: SubjectFacts) -> dict[str, Any]:
        return {
            "id": str(subject.id),
            "name": subject.name,
            "semester": subject.semester,
            "credits": None if subject.credits is None else str(subject.credits),
        }

    return {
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
