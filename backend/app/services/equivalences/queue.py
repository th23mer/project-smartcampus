"""Jobs `equivalence_analysis` : mise en file et état visible (SA-70, SA-71).

Deux tâches (`payload.task`) : `extraction` (lire une pièce) et `comparison` (comparer une
demande au programme officiel). Si un modèle manque, ou si le LLM est injoignable pendant une
lecture, le job **attend en file** sans consommer d'essai, et l'API montre l'attente avec sa raison.
"""

from __future__ import annotations

import uuid

from sqlalchemy import func, select, update
from sqlalchemy.dialects.postgresql import insert
from sqlalchemy.ext.asyncio import AsyncSession

from app.agents.llm import chat_completion_target
from app.core.config import Settings
from app.models import Job
from app.schemas.equivalences import AnalysisState

JOB_TYPE = "equivalence_analysis"
EXTRACTION = "extraction"
COMPARISON = "comparison"
PENDING = ("queued", "retry_wait")
ACTIVE = (*PENDING, "running")

LLM_NOT_CONFIGURED = "llm_not_configured"
LLM_UNREACHABLE = "llm_unreachable"
EMBEDDER_MISSING = "embedder_missing"
LLM_TIMEOUT = "llm_timeout"
#: Raisons d'attente : code (`job.last_error_code`) → message affiché.
WAITING_REASONS: dict[str, str] = {
    LLM_NOT_CONFIGURED: "En attente du modèle : aucun LLM n'est configuré.",
    LLM_UNREACHABLE: "En attente du modèle : le LLM ne répond pas.",
    EMBEDDER_MISSING: "En attente du modèle : le modèle d'embeddings n'est pas encore livré.",
}

#: Causes d'échec connues (`job.last_error_code`) → message affiché.
FAILURE_REASONS: dict[str, str] = {
    LLM_TIMEOUT: "Le modèle a mis trop de temps à répondre.",
}


class ModelUnavailableError(Exception):
    """Un modèle manque ou ne répond pas : remettre le job en file, sans consommer d'essai."""

    def __init__(self, code: str) -> None:
        super().__init__(WAITING_REASONS[code])
        self.code = code


class LlmOutputError(Exception):
    """Le LLM a répondu hors du format demandé (nouvel essai, puis échec)."""


class LlmTimeoutError(Exception):
    """Le LLM a dépassé le délai : l'essai est consommé (nouvel essai, puis échec)."""

    code = LLM_TIMEOUT

    def __init__(self) -> None:
        super().__init__(FAILURE_REASONS[LLM_TIMEOUT])


def llm_settings(settings: Settings) -> Settings:
    """Réglages du LLM avec le délai du worker au lieu de celui du chat."""
    return settings.model_copy(update={"llm_timeout_s": settings.equivalence.llm_timeout_s})


def dedup_key(task: str, target_id: uuid.UUID) -> str:
    return f"equivalence_{task}:{target_id}"


async def enqueue(
    session: AsyncSession,
    task: str,
    target_id: uuid.UUID,
    *,
    request_id: uuid.UUID,
    requested_by: uuid.UUID | None,
) -> uuid.UUID:
    """Ajoute le job dans la transaction de l'appelant ; un job identique actif est réutilisé."""
    key = dedup_key(task, target_id)
    job_id = await session.scalar(
        insert(Job)
        .values(
            job_type=JOB_TYPE,
            dedup_key=key,
            concurrency_key=f"equivalence:{request_id}",
            payload={"task": task, "target_id": str(target_id)},
            requested_by=requested_by,
        )
        .on_conflict_do_nothing()
        .returning(Job.id)
    )
    if job_id is None:
        job_id = await session.scalar(
            select(Job.id).where(Job.dedup_key == key, Job.status.in_(ACTIVE))
        )
    assert job_id is not None
    return job_id


async def cancel_pending(session: AsyncSession, task: str, target_id: uuid.UUID) -> None:
    """Annule un job pas encore pris ; un job en cours vérifie lui-même l'état avant d'écrire."""
    await session.execute(
        update(Job)
        .where(Job.dedup_key == dedup_key(task, target_id), Job.status.in_(PENDING))
        .values(status="cancelled", finished_at=func.now())
    )


def missing_model(settings: Settings, task: str) -> str | None:
    """Modèle absent de la configuration, visible sans attendre le passage du worker."""
    if task == COMPARISON and settings.rag_components == "none":
        return EMBEDDER_MISSING
    if chat_completion_target(settings) is None:
        return LLM_NOT_CONFIGURED
    return None


async def state(
    session: AsyncSession, settings: Settings, task: str, target_id: uuid.UUID
) -> AnalysisState | None:
    """État du dernier job de cette cible ; `None` s'il n'y en a jamais eu."""
    job = await session.scalar(
        select(Job)
        .where(Job.dedup_key == dedup_key(task, target_id))
        .order_by(Job.status.in_(ACTIVE).desc(), Job.created_at.desc())
        .limit(1)
        .execution_options(populate_existing=True)
    )
    if job is None:
        return None
    out = AnalysisState(job_id=job.id, state=job.status, queued_at=job.created_at)
    if job.status in PENDING:
        code = missing_model(settings, task)
        if code is None and job.last_error_code in WAITING_REASONS:
            code = job.last_error_code
        if code is not None:
            out.state, out.reason_code, out.reason = (
                "waiting_for_model",
                code,
                WAITING_REASONS[code],
            )
    elif job.status == "failed":
        out.reason_code = job.last_error_code
        out.reason = FAILURE_REASONS.get(
            job.last_error_code or "", "Analyse automatique impossible."
        )
    return out
