"""Jobs `qcm_report` (SA-80) : mise en file à la remise du test, état visible par le staff.

Si le LLM manque ou ne répond pas, le job **attend en file** sans consommer d'essai (même règle que
SA-70) : aucun rapport de remplacement n'est écrit.
"""

from __future__ import annotations

import uuid
from collections.abc import Sequence

from sqlalchemy import select
from sqlalchemy.dialects.postgresql import insert
from sqlalchemy.ext.asyncio import AsyncSession

from app.agents.llm import chat_completion_target
from app.core.config import Settings
from app.models import Job
from app.services.equivalences.queue import (
    ACTIVE,
    FAILURE_REASONS,
    LLM_NOT_CONFIGURED,
    PENDING,
    WAITING_REASONS,
)

JOB_TYPE = "qcm_report"

IN_PREPARATION = "in_preparation"
WAITING = "waiting_for_model"
FAILED = "failed"


def dedup_key(attempt_id: uuid.UUID) -> str:
    return f"{JOB_TYPE}:{attempt_id}"


async def enqueue(
    session: AsyncSession, attempt_id: uuid.UUID, requested_by: uuid.UUID | None
) -> None:
    """Ajoute le job dans la transaction de l'appelant ; sans effet s'il y en a déjà un actif."""
    key = dedup_key(attempt_id)
    await session.execute(
        insert(Job)
        .values(
            job_type=JOB_TYPE,
            dedup_key=key,
            concurrency_key=key,
            payload={"attempt_id": str(attempt_id)},
            requested_by=requested_by,
        )
        .on_conflict_do_nothing()
    )


async def states(
    session: AsyncSession, settings: Settings, attempt_ids: Sequence[uuid.UUID]
) -> dict[uuid.UUID, tuple[str, str | None]]:
    """État de préparation de chaque test remis : (état, explication)."""
    keys = {dedup_key(i): i for i in attempt_ids}
    jobs = await session.scalars(
        select(Job)
        .where(Job.dedup_key.in_(keys))
        .order_by(Job.status.in_(ACTIVE), Job.created_at)
        .execution_options(populate_existing=True)
    )
    # Le dernier l'emporte : un job actif, sinon le plus récent.
    latest = {keys[job.dedup_key]: job for job in jobs if job.dedup_key}
    out: dict[uuid.UUID, tuple[str, str | None]] = {}
    for attempt_id in attempt_ids:
        job = latest.get(attempt_id)
        if job is None:
            out[attempt_id] = (FAILED, "La préparation du rapport n'a pas été lancée.")
        elif job.status in PENDING:
            code = LLM_NOT_CONFIGURED if chat_completion_target(settings) is None else None
            if code is None and job.last_error_code in WAITING_REASONS:
                code = job.last_error_code
            out[attempt_id] = (WAITING, WAITING_REASONS[code]) if code else (IN_PREPARATION, None)
        elif job.status == "running":
            out[attempt_id] = (IN_PREPARATION, None)
        else:
            reason = FAILURE_REASONS.get(
                job.last_error_code or "", "La préparation automatique du rapport a échoué."
            )
            out[attempt_id] = (FAILED, reason)
    return out
