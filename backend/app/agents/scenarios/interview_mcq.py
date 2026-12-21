"""Scénario guidé `interview_mcq` (SA-79) : passer le test de sa préinscription dans le chat.

Étapes : dossier → consigne et confirmation → question, reposée jusqu'à la dernière → remise.

- le test est créé par l'outil d'écriture `start_interview_mcq`, **une seule fois**, après le
  « oui » du candidat (SA-63) ; reprendre un test commencé ne crée rien et n'utilise pas l'outil ;
- chaque réponse est enregistrée en base tout de suite par le service SA-79 : quitter, se
  déconnecter ou changer de conversation ne perd rien, on reprend à la question en cours ;
- la dernière réponse remet le test, ce qui ouvre la réservation de l'entretien (SA-76).

**Aucun LLM** : les questions viennent de la banque validée, un choix est reconnu par sa lettre ou
son texte exact, une réponse libre est gardée telle quelle. Le corrigé ne quitte jamais le service.
"""

from __future__ import annotations

import re
import uuid
from typing import Any

from app.agents import actions
from app.agents.prompts import load_prompt, render_prompt
from app.agents.routing import normalize
from app.agents.scenarios.base import (
    AMBIGUOUS,
    Applied,
    Choice,
    Parsed,
    Scenario,
    Step,
    reply,
    yes_no_choices,
)
from app.agents.state import AgentContext, AgentReply
from app.agents.tools_registry import Confirmation, execute_tool
from app.core.errors import AppError, ErrorCode
from app.core.pagination import MAX_PAGE_SIZE, PageParams
from app.schemas.qcm_attempts import QcmAnswerIn, QcmOut, QcmSessionOut
from app.services import preregistrations, qcm_attempts
from app.services.agent_config import load_availability
from app.services.catalogue.publication import TUNIS

CODE = "interview_mcq"
TOOL = "start_interview_mcq"
#: Une réponse libre plus courte est sans doute un envoi par erreur : elle serait définitive.
MIN_WORDS = 3


def _prompt(name: str) -> str:
    return f"scenarios/{CODE}/{name}.txt"


async def _dossiers(ctx: AgentContext) -> tuple[list[Any], dict[uuid.UUID, QcmOut]]:
    """Dossiers du candidat encore en cours, et leur dernier test."""
    caller = ctx.caller
    assert caller.user is not None
    page = await preregistrations.list_(
        caller.session, caller.user, PageParams(page_size=MAX_PAGE_SIZE)
    )
    final = ("admitted", "enrolled", "rejected", "withdrawn", "abandoned")
    dossiers = [p for p in page.items if p.status not in final]
    tests = await qcm_attempts.latest_by_preregistration(
        caller.session, caller.user, [p.id for p in dossiers]
    )
    return dossiers, tests


def _passable(dossier: Any, test: QcmOut | None) -> bool:
    return dossier.status in qcm_attempts.TESTABLE_STATUSES and (
        test is None or test.status in qcm_attempts.OPEN
    )


async def on_start(ctx: AgentContext, data: dict[str, Any]) -> AgentReply | None:
    """Explique tout de suite pourquoi le test n'est pas ouvert, le cas échéant."""
    if not ctx.caller.is_candidate:
        return reply(load_prompt(_prompt("need_account")), [actions.create_account()])
    if not (await load_availability(ctx.caller.session)).allows(TOOL, None):
        return reply(load_prompt(_prompt("disabled")), [actions.contact_human()])
    dossiers, tests = await _dossiers(ctx)
    if not dossiers:
        return reply(
            load_prompt(_prompt("need_preregistration")),
            [actions.start_scenario("preregistration")],
        )
    if any(_passable(p, tests.get(p.id)) for p in dossiers):
        return None
    statuses = {t.status for t in tests.values()}
    if statuses & set(qcm_attempts.DONE):
        return _finished(any(t.report_validated for t in tests.values()))
    if statuses:  # délai dépassé ou test annulé : un responsable peut en rouvrir un
        return reply(load_prompt(_prompt("closed")), [actions.contact_human()])
    return reply(load_prompt(_prompt("not_ready")), [actions.contact_human()])


async def preregistration_choices(ctx: AgentContext, data: dict[str, Any]) -> list[Choice]:
    dossiers, tests = await _dossiers(ctx)
    choices = []
    for p in dossiers:
        test = tests.get(p.id)
        if not _passable(p, test):
            continue
        label = f"{p.programme.name} ({p.academic_year})"
        if test is not None and test.status == "in_progress":
            label += f", à reprendre ({test.answered_count}/{test.question_count})"
        choices.append(Choice(str(p.id), label, aliases=(p.programme.code, p.programme.name)))
    return choices


# --- Consigne et démarrage -----------------------------------------------------------------------


async def confirm_choices(ctx: AgentContext, data: dict[str, Any]) -> list[Choice]:
    """Oui / non ; prépare la consigne : premier départ ou reprise."""
    caller = ctx.caller
    assert caller.user is not None
    prereg_id = uuid.UUID(data["preregistration"])
    tests = await qcm_attempts.latest_by_preregistration(caller.session, caller.user, [prereg_id])
    test = tests.get(prereg_id)
    if test is not None and test.status not in qcm_attempts.OPEN:
        return []
    started = test is not None and test.status == "in_progress"
    data["resume_id"] = str(test.id) if test is not None and started else None
    values = {"total": qcm_attempts.QUESTION_COUNT, "deadline": ""}
    if test is not None:
        values = {
            "total": test.question_count,
            "number": test.answered_count + 1,
            "deadline": f"{test.expires_at.astimezone(TUNIS):%d/%m/%Y à %H:%M}",
        }
    name = "resume" if started else "instructions_assigned" if test else "instructions"
    data["intro"] = render_prompt(_prompt(name), values)
    return yes_no_choices()


def _finished(report_validated: bool) -> AgentReply:
    """Test déjà terminé : l'entretien n'est proposé qu'après la validation du rapport (SA-80)."""
    if report_validated:
        return reply(load_prompt(_prompt("already_done")), [actions.start_scenario("appointment")])
    return reply(load_prompt(_prompt("under_review")))


def _ended(exc: AppError) -> AgentReply:
    """Test fermé entre-temps, ou impossible à créer."""
    details = exc.details if isinstance(exc.details, dict) else {}
    if details.get("reason") in ("status_submitted", "status_graded"):
        return _finished(bool(details.get("report_validated")))
    return reply(load_prompt(_prompt("closed")), [actions.contact_human()], "fallback_human")


async def launch(
    ctx: AgentContext, data: dict[str, Any], parsed: Parsed, confirmation: Confirmation | None
) -> Applied:
    """Après le « oui » : crée le test par l'outil d'écriture, ou reprend celui qui est commencé."""
    caller = ctx.caller
    assert caller.user is not None
    if data.get("resume_id"):
        try:
            state = await qcm_attempts.current(
                caller.session, caller.user, uuid.UUID(data["resume_id"])
            )
        except AppError as exc:
            return Applied(reply=_ended(exc))
        data["attempt_id"] = str(state.qcm.id)
        return await _after(ctx, data, state)
    outcome = await execute_tool(
        TOOL,
        {"preregistration_id": data["preregistration"]},
        caller,
        confirmation=confirmation,
        confirmed_values=data,
    )
    ctx.record(
        agent=f"scenario:{CODE}",
        step_type="tool_call",
        tool_name=outcome.name,
        tool_kind=outcome.kind,
        status=outcome.status,
        duration_ms=outcome.duration_ms,
        arguments=outcome.arguments,
        result=outcome.result,
        result_summary=outcome.summary,
        error_code=outcome.error_code,
    )
    if not outcome.ok:
        if outcome.error_code == ErrorCode.QCM_NOT_AVAILABLE:
            text = load_prompt(_prompt("not_available"))
        else:
            error = outcome.result.get("message") or outcome.error_code
            text = render_prompt(_prompt("failed"), {"error": error})
        return Applied(reply=reply(text, [actions.contact_human()], "fallback_human"))
    data["attempt_id"] = outcome.result["data"]["id"]
    return Applied()


# --- Questions -----------------------------------------------------------------------------------


async def question_choices(ctx: AgentContext, data: dict[str, Any]) -> list[Choice]:
    """Question en cours, **relue en base** à chaque passage.

    La valeur d'un bouton contient l'identifiant de la question : un bouton resté affiché ne répond
    jamais à une autre question. `stale` signale la même chose pour une réponse écrite.
    """
    caller = ctx.caller
    assert caller.user is not None
    try:
        state = await qcm_attempts.current(
            caller.session, caller.user, uuid.UUID(data["attempt_id"])
        )
        question = state.question
    except AppError as exc:
        question = None
        data["end_text"] = _ended(exc)["text"]
    if question is None:
        data["question_type"] = None
        data.setdefault("end_text", load_prompt(_prompt("under_review")))
        return []
    shown = data.get("question_id")
    data["stale"] = shown is not None and shown != str(question.id)
    data.update(
        question_id=str(question.id),
        question_type=question.question_type,
        number=question.position,
        total=state.qcm.question_count,
        stem=question.stem,
        how_to=load_prompt(_prompt(f"how_to_{question.question_type}")),
    )
    return [
        Choice(f"{question.id}:{o.key}", f"{o.key}. {o.text}", aliases=(o.key, o.text))
        for o in question.options
    ]


_LETTER = re.compile(
    r"^(?:(?:c'est |je choisis |je dis )?(?:la |le |l')?(?:reponse |option |lettre |choix )?)"
    r"([a-z])$"
)


def parse_option(text: str, choices: list[Choice]) -> Parsed:
    """« B », « réponse b », ou le texte exact d'une option. Rien n'est deviné : la réponse est
    définitive, donc toute autre écriture fait reposer la question."""
    norm = normalize(text).rstrip(" .!)")
    by_key = {normalize(c.aliases[0]): c for c in choices}
    by_text = [
        c for c in choices if norm in {normalize(k).rstrip(" .!)") for k in (c.aliases[1], c.label)}
    ]
    letter = _LETTER.match(norm)
    if letter and letter[1] in by_key:
        return Parsed.of(by_key[letter[1]])
    return Parsed.of(by_text[0]) if len(by_text) == 1 else AMBIGUOUS


def is_open(data: dict[str, Any]) -> bool:
    return data.get("question_type") == "open"


async def record_answer(
    ctx: AgentContext, data: dict[str, Any], parsed: Parsed, confirmation: Confirmation | None
) -> Applied:
    """Enregistre la réponse ; la dernière remet le test."""
    caller = ctx.caller
    assert caller.user is not None and parsed.value is not None
    if data.get("stale"):  # question déjà traitée dans une autre fenêtre
        return Applied(repeat=True, notice=load_prompt(_prompt("already_answered")))
    question_id = uuid.UUID(data["question_id"])
    if is_open(data):
        if len(parsed.value.split()) < MIN_WORDS:
            return Applied(repeat=True, notice=load_prompt(_prompt("too_short")))
        answer = QcmAnswerIn(question_id=question_id, answer_text=parsed.value)
    else:
        answer = QcmAnswerIn(
            question_id=question_id, answer_key=parsed.value.removeprefix(f"{question_id}:")
        )
    try:
        state = await qcm_attempts.answer(
            caller.session,
            caller.user,
            uuid.UUID(data["attempt_id"]),
            answer,
            submit_when_complete=True,
        )
    except AppError as exc:
        details = exc.details if isinstance(exc.details, dict) else {}
        if details.get("reason") == "not_current_question":
            return Applied(repeat=True, notice=load_prompt(_prompt("already_answered")))
        return Applied(reply=_ended(exc))
    return await _after(ctx, data, state, recorded=True)


async def _after(
    ctx: AgentContext, data: dict[str, Any], state: QcmSessionOut, *, recorded: bool = False
) -> Applied:
    """Question suivante, ou fin du scénario une fois le test remis."""
    caller = ctx.caller
    assert caller.user is not None
    if state.question is not None:
        data["question_id"] = str(state.question.id)
        notice = load_prompt(_prompt("recorded")) if recorded else None
        return Applied(repeat=recorded, notice=notice)
    if state.qcm.status == "in_progress":  # tout répondu par l'API, sans remise
        await qcm_attempts.submit(caller.session, caller.user, state.qcm.id)
    return Applied(reply=reply(load_prompt(_prompt("done"))))


SCENARIO = Scenario(
    code=CODE,
    steps=(
        Step("preregistration", choices=preregistration_choices),
        Step(
            "confirm",
            choices=confirm_choices,
            confirm=True,
            stop_on={"no": "not_confirmed"},
            apply=launch,
        ),
        Step(
            "question",
            choices=question_choices,
            parse_text=parse_option,
            llm_extraction=False,
            free_text=is_open,
            apply=record_answer,
            pause="paused",
            keep_value=False,
        ),
    ),
    on_start=on_start,
    owners="SA-79 (Yosr)",
)
