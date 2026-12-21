"""Traitement des jobs `qcm_report` par le worker (SA-80).

`prepare` fait le travail long **hors transaction** (correction, deux appels au LLM, note), puis
renvoie l'écriture que le worker exécute avec la fin du job : `submitted → graded`. Les réponses du
candidat ne sont jamais modifiées. Le rapport attend ensuite la validation d'un responsable.
"""

from __future__ import annotations

import uuid
from typing import Any

import httpx
from sqlalchemy import select
from sqlalchemy.ext.asyncio import AsyncSession

from app.agents.llm import chat_completion_target
from app.core.config import Settings
from app.core.errors import AppError, ErrorCode
from app.jobs.equivalence import JobResult, Writer, model_error
from app.models import (
    Job,
    McqAttempt,
    McqAttemptItem,
    McqCriterion,
    Notification,
    Preregistration,
    Programme,
    StatusHistory,
)
from app.services.equivalences.queue import (
    LLM_NOT_CONFIGURED,
    ModelUnavailableError,
    llm_settings,
)
from app.services.qcm_attempts import lead_ids
from app.services.qcm_reports import analysis, scoring, synthesis
from app.services.qcm_reports.queue import JOB_TYPE

__all__ = ["JOB_TYPE", "prepare"]


async def _skipped(_: AsyncSession) -> JobResult:
    return "skipped", {"reason": "attempt_not_submitted"}


async def prepare(
    session_factory: Any, settings: Settings, http: httpx.AsyncClient, job_id: uuid.UUID
) -> Writer:
    async with session_factory() as session:
        payload = await session.scalar(select(Job.payload).where(Job.id == job_id))
        attempt_id = uuid.UUID(payload["attempt_id"])
        attempt = await session.get(McqAttempt, attempt_id)
        if attempt is None or attempt.status != "submitted":
            return _skipped
        programme = await session.scalar(
            select(Programme)
            .join(Preregistration, Preregistration.programme_id == Programme.id)
            .where(Preregistration.id == attempt.preregistration_id)
        )
        criteria = [
            scoring.Criterion(c.key, c.label_fr, c.weight_percent)
            for c in await session.scalars(
                select(McqCriterion)
                .where(McqCriterion.programme_id == programme.id)
                .order_by(McqCriterion.position)
            )
        ]
        items = list(
            await session.scalars(
                select(McqAttemptItem)
                .where(McqAttemptItem.mcq_attempt_id == attempt_id)
                .order_by(McqAttemptItem.position)
            )
        )
    if chat_completion_target(settings) is None:
        raise ModelUnavailableError(LLM_NOT_CONFIGURED)
    try:
        return await _grade(llm_settings(settings), http, attempt_id, programme, criteria, items)
    except AppError as exc:
        if exc.code in (ErrorCode.LLM_UNAVAILABLE, ErrorCode.LLM_TIMEOUT):
            raise model_error(exc) from exc
        raise


async def _grade(
    settings: Settings,
    http: httpx.AsyncClient,
    attempt_id: uuid.UUID,
    programme: Programme,
    criteria: list[scoring.Criterion],
    items: list[McqAttemptItem],
) -> Writer:
    opened = [
        analysis.OpenAnswer(
            position=i.position,
            stem=i.question_snapshot["stem"],
            expected=list(i.question_snapshot["expected_points"]),
            answer=i.answer_text or "",
        )
        for i in items
        if i.question_snapshot["question_type"] == "open"
    ]
    evaluations, _ = await analysis.evaluate(settings, http, opened)

    correct: dict[int, bool] = {}
    results: list[scoring.ItemResult] = []
    questions: list[synthesis.QuestionFacts] = []
    for item in items:
        snapshot, position = item.question_snapshot, item.position
        key, evaluation = snapshot["criterion_key"], evaluations.get(position)
        if evaluation is None:
            correct[position] = set(item.answer_keys or []) == set(snapshot["correct_keys"])
            result = scoring.ItemResult(position, key, int(correct[position]), 1)
        else:
            result = scoring.ItemResult(
                position,
                key,
                earned=sum(e.present for e in evaluation.elements),
                possible=len(evaluation.elements),
                reliable=evaluation.issue is None,
            )
        results.append(result)
        questions.append(
            synthesis.QuestionFacts(
                position, key, snapshot["stem"], correct.get(position) is False, evaluation
            )
        )

    by_criterion = scoring.by_criterion(criteria, results)
    score = scoring.total(by_criterion)
    if score is None:
        raise ValueError("Aucun critère mesurable : critères de la formation absents ou changés.")
    bounds = {
        "solid_min": settings.qcm_report.solid_min,
        "satisfactory_min": settings.qcm_report.satisfactory_min,
    }
    level = scoring.level(score, **bounds)
    text = await synthesis.write(
        settings,
        http,
        programme=programme.name_fr,
        score=score,
        level=level,
        results=by_criterion,
        findings=synthesis.find(by_criterion, questions, **bounds),
    )
    summary = {
        "level": level,
        "criteria": [
            {
                "key": r.key,
                "label": r.label,
                "weight_percent": r.weight,
                "earned": r.earned,
                "possible": r.possible,
                "percent": r.percent,
                "measured": r.measured,
            }
            for r in by_criterion
        ],
        "overview": text.overview,
        "strengths": text.strengths,
        "difficulties": text.difficulties,
        "interview_points": text.interview_points,
    }

    async def write(session: AsyncSession) -> JobResult:
        attempt = await session.get(McqAttempt, attempt_id, with_for_update=True)
        if attempt is None or attempt.status != "submitted":
            return await _skipped(session)
        attempt.status = "graded"
        attempt.score, attempt.max_score = score, scoring.MAX_SCORE
        attempt.ai_summary = summary
        attempt.candidate_feedback = text.candidate_feedback
        attempt.generator_model = text.model
        attempt.prompt_version = f"{analysis.PROMPT_VERSION}+{synthesis.PROMPT_VERSION}"
        rows = await session.scalars(
            select(McqAttemptItem).where(McqAttemptItem.mcq_attempt_id == attempt_id)
        )
        for row in rows:
            row.is_correct = correct.get(row.position)
            if (evaluation := evaluations.get(row.position)) is not None:
                row.evaluation = evaluation.to_json()
        session.add(
            StatusHistory(
                entity_type="mcq_attempt",
                entity_id=attempt_id,
                from_status="submitted",
                to_status="graded",
                actor_type="system",
                metadata_={"rule": "qcm_report"},
            )
        )
        for user_id in await lead_ids(session, programme):
            session.add(
                Notification(
                    user_id=user_id,
                    type="qcm_report_ready",
                    title=f"Rapport de test à valider : {programme.name_fr}",
                    body="Le candidat pourra réserver son entretien après votre validation.",
                    entity_type="mcq_attempt",
                    entity_id=attempt_id,
                )
            )
        await session.flush()
        unreliable = sum(not r.reliable for r in results)
        return "succeeded", {"questions": len(items), "unreliable": unreliable}

    return write
