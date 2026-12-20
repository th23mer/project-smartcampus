"""Scénario guidé `preregistration` (ADR-07 ; service SA-74 de Yosr).

Étapes : formation → année universitaire → année d'entrée → consentement → confirmation, puis
appel de l'outil d'écriture `create_preregistration` (service `preregistrations.create`) **après
la confirmation explicite** du candidat. Un visiteur sans compte reçoit le bouton
`create_account` ; un candidat sans profil est invité à le compléter d'abord.

Tout est du code : les choix proposés viennent du catalogue publié (formations dont une
condition d'admission est publiée et valide, c.-à-d. campagne ouverte), les vérifications
finales (campagne, doublon, consentement) restent celles du service SA-74.
"""

from __future__ import annotations

import uuid
from typing import Any

from sqlalchemy import exists, select

from app.agents import actions
from app.agents.prompts import load_prompt, render_prompt
from app.agents.scenarios.base import (
    Choice,
    Scenario,
    Step,
    parse_academic_year,
    parse_level,
    parse_yes_no,
    reply,
    yes_no_choices,
)
from app.agents.state import AgentContext, AgentReply
from app.agents.tools_registry import Confirmation, execute_tool
from app.models import AdmissionCondition, CandidateProfile, Programme
from app.services.agent_config import load_availability
from app.services.catalogue.publication import official_academic_years, official_filter

CODE = "preregistration"
#: Nombre maximal de formations proposées en boutons (les autres se tapent au clavier).
MAX_PROGRAMMES = 12


def _prompt(name: str) -> str:
    return f"scenarios/{CODE}/{name}.txt"


async def on_start(ctx: AgentContext, data: dict[str, Any]) -> AgentReply | None:
    caller = ctx.caller
    if caller.user is None:
        return reply(load_prompt(_prompt("need_account")), [actions.create_account()])
    # Outil désactivé par l'admin (SA-67) : on le dit avant de poser la moindre question.
    if not (await load_availability(caller.session)).allows("create_preregistration", None):
        return reply(load_prompt(_prompt("disabled")), [actions.contact_human()])
    has_profile = await caller.session.scalar(
        select(CandidateProfile.id).where(CandidateProfile.user_id == caller.user.id)
    )
    if has_profile is None:
        return reply(load_prompt(_prompt("need_profile")), [actions.complete_profile()])
    return None


async def programme_choices(ctx: AgentContext, data: dict[str, Any]) -> list[Choice]:
    """Formations publiées et valides avec une condition d'admission publiée (campagne ouverte)."""
    today = ctx.caller.today
    open_campaign = exists().where(
        AdmissionCondition.programme_id == Programme.id,
        official_filter(AdmissionCondition, today),
    )
    rows = await ctx.caller.session.execute(
        select(Programme.id, Programme.code, Programme.name_fr)
        .where(official_filter(Programme, today), open_campaign)
        .order_by(Programme.name_fr)
        .limit(MAX_PROGRAMMES)
    )
    return [Choice(str(r.id), r.name_fr, aliases=(r.code,)) for r in rows]


async def year_choices(ctx: AgentContext, data: dict[str, Any]) -> list[Choice]:
    years = await official_academic_years(
        ctx.caller.session,
        AdmissionCondition,
        ctx.caller.today,
        AdmissionCondition.programme_id == uuid.UUID(data["programme"]),
    )
    return [Choice(y, y) for y in years]


async def level_choices(ctx: AgentContext, data: dict[str, Any]) -> list[Choice]:
    duration = await ctx.caller.session.scalar(
        select(Programme.duration_years).where(Programme.id == uuid.UUID(data["programme"]))
    )
    labels = load_prompt("scenarios/level_labels.txt").splitlines()
    return [Choice(str(n), labels[n - 1]) for n in range(1, min(duration or 1, 5) + 1)]


async def yes_no(ctx: AgentContext, data: dict[str, Any]) -> list[Choice]:
    return yes_no_choices()


async def finish(
    ctx: AgentContext, data: dict[str, Any], confirmation: Confirmation | None
) -> AgentReply:
    """Écriture **après confirmation** : outil `create_preregistration` (service SA-74).

    `execute_tool` vérifie la `Confirmation` (scénario, valeurs, délai) et les droits (SA-63)."""
    outcome = await execute_tool(
        "create_preregistration",
        {
            "programme_id": data["programme"],
            "academic_year": data["academic_year"],
            "entry_level": int(data["entry_level"]),
            "data_processing": data["consent"] == "yes",
        },
        ctx.caller,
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
    if outcome.ok:
        prereg_id = outcome.result["data"]["id"]
        view = actions.action(
            "view_preregistration",
            "view_preregistration",
            load_prompt("actions/view_preregistration_label.txt"),
            {"preregistration_id": prereg_id},
        )
        return reply(render_prompt(_prompt("done"), data), [view])
    values = {**data, "error": outcome.result.get("message") or outcome.error_code}
    return reply(
        render_prompt(_prompt("failed"), values), [actions.contact_human()], "fallback_human"
    )


SCENARIO = Scenario(
    code=CODE,
    steps=(
        Step("programme", choices=programme_choices),
        Step("academic_year", choices=year_choices, parse_text=parse_academic_year),
        Step("entry_level", choices=level_choices, parse_text=parse_level),
        Step("consent", choices=yes_no, parse_text=parse_yes_no, stop_on={"no": "consent_refused"}),
        Step(
            "confirm",
            choices=yes_no,
            parse_text=parse_yes_no,
            confirm=True,
            stop_on={"no": "not_confirmed"},
        ),
    ),
    on_start=on_start,
    finish=finish,
    owners="Thamer (squelette ADR-07) ; service SA-74 et outil SA-76 : Yosr",
)
