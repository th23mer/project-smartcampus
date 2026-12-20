"""SA-63 : sécuriser l'exécution des actions de l'agent.

- droits vérifiés avant chaque action (rôles de l'outil) ;
- appels répétés limités (appel identique, nombre d'appels par outil, tentatives d'écriture,
  tours d'un candidat) ;
- confirmation explicite avant toute écriture : produite par le moteur des scénarios, jamais
  par le LLM, liée au scénario, aux valeurs récapitulées et à un délai.
"""

from __future__ import annotations

from datetime import UTC, datetime, timedelta
from typing import Any

import pytest
from langgraph.checkpoint.memory import MemorySaver
from langgraph.types import Command
from sqlalchemy.ext.asyncio import AsyncSession

from app.agents.scenarios.base import (
    Choice,
    Scenario,
    Step,
    build_subgraph,
    parse_explicit_yes_no,
    parse_yes_no,
    reply,
    yes_no_choices,
)
from app.agents.state import fresh_turn_state
from app.agents.tools_registry import Confirmation, execute_tool, values_hash
from app.core.security import CurrentUser, Role
from app.models import AgentActionLog, Conversation, Message
from tests.agents.test_agent_graph import (
    SEARCH,
    ScriptedChatLlm,
    confirmed,
    make_ctx,
    text_msg,
    text_turn,
    tool_msg,
    turn,
)
from tests.api.conftest import World

WRITE = "create_preregistration"
YES_NO = [Choice("yes", "Oui"), Choice("no", "Non")]


def candidate(world: World) -> CurrentUser:
    return CurrentUser(id=world.candidate, roles=frozenset({Role.CANDIDATE}))


# --- Confirmation explicite : analyse stricte --------------------------------------------------


@pytest.mark.parametrize(
    ("text", "value"),
    [
        ("oui", "yes"),
        ("Oui, je confirme !", "yes"),
        ("ok merci", "yes"),
        ("na3am", "yes"),
        ("non", "no"),
        ("non merci", "no"),
        ("oui mais change l'année", None),
        ("c'est bon le prix ?", None),
        ("je ne sais pas", None),
        ("oui non", None),
        ("", None),
    ],
)
def test_confirmation_ecrite_sans_ambiguite(text: str, value: str | None) -> None:
    parsed = parse_explicit_yes_no(text, YES_NO)
    assert parsed.value == value
    assert parsed.status == ("ok" if value else "ambiguous")


@pytest.fixture
def confirm_graph(tmp_path, monkeypatch: pytest.MonkeyPatch):
    """Scénario minimal : une étape de confirmation, puis `finish` qui garde sa Confirmation."""
    from app.agents import prompts as prompts_mod

    folder = tmp_path / "scenarios" / "write_test"
    folder.mkdir(parents=True)
    (folder / "confirm.txt").write_text("Confirmez-vous ?\n", encoding="utf-8")
    monkeypatch.setattr(prompts_mod, "PROMPT_DIRS", (*prompts_mod.PROMPT_DIRS, tmp_path))
    received: list[Confirmation | None] = []

    async def finish(ctx, data, confirmation):
        received.append(confirmation)
        return reply("écrit")

    async def choices(ctx, data):
        return yes_no_choices()

    scenario = Scenario(
        "write_test",
        (
            Step(
                "confirm",
                choices=choices,
                parse_text=parse_yes_no,
                confirm=True,
                stop_on={"no": "confirm"},
            ),
        ),
        finish=finish,
    )
    graph = build_subgraph(scenario).copy(update={"checkpointer": MemorySaver()})
    yield graph, received
    prompts_mod.load_prompt.cache_clear()


async def _answer(graph, ctx, text: str | None) -> dict[str, Any]:
    """Premier appel (`None`) : démarre le scénario ; ensuite : reprend avec la réponse."""
    config = {"configurable": {"thread_id": "t1"}}
    payload: Any = (
        {**fresh_turn_state(text_turn("go")), "route": "intent"}
        if text is None
        else Command(resume=text_turn(text))
    )
    out = await graph.ainvoke(payload, config, context=ctx)
    return out["__interrupt__"][0].value if "__interrupt__" in out else out["reply"]


async def test_confirmation_ambigue_reposee_sans_llm(confirm_graph) -> None:
    graph, received = confirm_graph
    # Le LLM, s'il était consulté, répondrait « yes » : il ne doit jamais l'être.
    llm = ScriptedChatLlm(text_msg('{"value": "yes"}'))
    ctx = make_ctx(llm)
    first = await _answer(graph, ctx, None)
    yes = next(a for a in first["suggested_actions"] if a["payload"].get("value") == "yes")
    assert yes["requires_confirmation"] is True

    again = await _answer(graph, ctx, "oui mais change l'année")
    assert llm.requests == [] and received == []  # rien n'est écrit, le LLM n'est pas consulté
    assert again["finish_reason"] == "clarification_requested"
    assert "Confirmez-vous ?" in again["text"]

    done = await _answer(graph, ctx, "oui")
    assert done["text"] == "écrit" and llm.requests == []
    [confirmation] = received
    assert confirmation is not None and confirmation.scenario == "write_test"
    assert confirmation.values_hash == values_hash({"confirm": "yes", "confirm_label": "Oui"})
    assert any(s.tool_name == "confirmation" for s in ctx.steps)


async def test_confirmation_refusee_rien_n_est_ecrit(confirm_graph) -> None:
    graph, received = confirm_graph
    ctx = make_ctx()
    await _answer(graph, ctx, None)
    out = await _answer(graph, ctx, "non")
    assert received == [] and out["text"] == "Confirmez-vous ?"
    assert not any(s.tool_name == "confirmation" for s in ctx.steps)


# --- Confirmation vérifiée par execute_tool ----------------------------------------------------


@pytest.mark.db
async def test_ecriture_exige_une_confirmation_valide(
    world: World, db_session: AsyncSession
) -> None:
    caller = make_ctx(session=db_session, user=candidate(world)).caller
    values: dict[str, Any] = {"programme": "x", "confirm": "yes"}

    async def write(confirmation: Confirmation | None, shown: dict[str, Any] = values):
        return await execute_tool(
            WRITE, {}, caller, confirmation=confirmation, confirmed_values=shown
        )

    none = await write(None)
    assert none.error_code == "WRITE_REQUIRES_SCENARIO"
    other = await write(confirmed(values, scenario="appointment"))
    assert other.error_code == "CONFIRMATION_REQUIRED"
    assert other.result["details"]["reason"] == "other_scenario"
    changed = await write(confirmed(values), {**values, "programme": "y"})
    assert changed.result["details"]["reason"] == "values_changed"
    old = datetime.now(UTC) - timedelta(seconds=caller.settings.agent_confirmation_ttl_s + 1)
    expired = await write(confirmed(values, at=old))
    assert expired.result["details"]["reason"] == "expired"
    # Confirmation valide : les gardes passent, il reste la validation des arguments.
    valid = await write(confirmed(values))
    assert valid.error_code == "INVALID_ARGUMENTS"


# --- Droits avant chaque action ----------------------------------------------------------------


@pytest.mark.db
async def test_droits_verifies_par_role(world: World, db_session: AsyncSession) -> None:
    staff = CurrentUser(id=world.lead_a, roles=frozenset({Role.IIT_ACADEMIC_LEAD}))
    caller = make_ctx(session=db_session, user=staff).caller
    outcome = await execute_tool(WRITE, {}, caller, confirmation=confirmed({}), confirmed_values={})
    assert outcome.error_code == "FORBIDDEN"
    assert outcome.result["details"]["reason"] == "role_not_allowed"
    # Outil de lecture réservé au candidat : même contrôle hors scénario.
    orientation = await execute_tool("recommend_orientation", {}, caller)
    assert orientation.error_code == "FORBIDDEN"


# --- Appels répétés ----------------------------------------------------------------------------


def _log(world: World, **fields: Any) -> AgentActionLog:
    base = {
        "agent": "smartcampus_advisor",
        "step_type": "tool_call",
        "status": "refused",
        "duration_ms": 0,
        "actor_type": "candidate",
        "actor_user_id": world.candidate,
        "occurred_at": datetime.now(UTC) - timedelta(minutes=5),
    }
    return AgentActionLog(**{**base, **fields})


@pytest.mark.db
async def test_tentatives_d_ecriture_limitees(world: World, db_session: AsyncSession) -> None:
    caller = make_ctx(session=db_session, user=candidate(world)).caller
    limit = caller.settings.agent_write_attempts_per_hour
    # Tentatives anciennes (plus d'une heure) : ignorées.
    old = datetime.now(UTC) - timedelta(hours=2)
    db_session.add_all([_log(world, tool_name=WRITE, occurred_at=old) for _ in range(limit)])
    db_session.add_all([_log(world, tool_name=WRITE) for _ in range(limit - 1)])
    await db_session.flush()

    async def attempt():
        return await execute_tool(
            WRITE, {}, caller, confirmation=confirmed({}), confirmed_values={}
        )

    assert (await attempt()).error_code == "INVALID_ARGUMENTS"  # sous la limite
    db_session.add(_log(world, tool_name=WRITE))
    await db_session.flush()
    limited = await attempt()
    assert limited.error_code == "RATE_LIMITED"
    assert limited.result["details"] == {"limit": limit, "window_h": 1}


@pytest.mark.db
async def test_appel_identique_jamais_rejoue(world: World, db_session: AsyncSession) -> None:
    args = {"query": world.programme_code}
    llm = ScriptedChatLlm(
        tool_msg(SEARCH, args, "c1"), tool_msg(SEARCH, args, "c2"), text_msg("Voici.")
    )
    ctx = make_ctx(llm, session=db_session)
    result = await turn(ctx, "Quelles formations ?")
    assert result.route == "agent" and result.reply["text"] == "Voici."
    calls = [s for s in ctx.steps if s.tool_name == SEARCH]
    assert [(s.step_type, s.error_code) for s in calls] == [
        ("tool_call", None),
        ("guardrail", "DUPLICATE_CALL"),
    ]


@pytest.mark.db
async def test_appel_identique_repete_puis_secours(db_session: AsyncSession) -> None:
    llm = ScriptedChatLlm(tool_msg(SEARCH, {"query": "encore"}))  # toujours le même appel
    ctx = make_ctx(llm, session=db_session)
    result = await turn(ctx, "question")
    assert result.route == "fallback"
    assert len(llm.requests) == 3  # 1 appel exécuté, 2 refusés, puis réponse de secours
    assert [s.error_code for s in ctx.steps if s.tool_name == SEARCH] == [
        None,
        "DUPLICATE_CALL",
        "DUPLICATE_CALL",
    ]


@pytest.mark.db
async def test_nombre_d_appels_par_outil_limite(db_session: AsyncSession) -> None:
    llm = ScriptedChatLlm(
        *(tool_msg(SEARCH, {"query": f"q{i}"}, f"c{i}") for i in range(3)), text_msg("Fin.")
    )
    ctx = make_ctx(llm, session=db_session, agent_max_calls_per_tool=2)
    result = await turn(ctx, "question")
    assert result.reply["text"] == "Fin."
    assert [s.error_code for s in ctx.steps if s.tool_name == SEARCH] == [
        None,
        None,
        "TOOL_CALL_LIMIT",
    ]


@pytest.mark.db
@pytest.mark.parametrize("count", [4, 6])
async def test_comparer_plusieurs_formations(db_session: AsyncSession, count: int) -> None:
    """Limite par défaut : 4 formations comparées ; au-delà, la réponse n'est pas perdue."""
    calls = [tool_msg(SEARCH, {"query": f"f{i}"}, f"c{i}")["tool_calls"][0] for i in range(count)]
    llm = ScriptedChatLlm(
        {"role": "assistant", "content": None, "tool_calls": calls}, text_msg("Comparaison.")
    )
    ctx = make_ctx(llm, session=db_session)
    result = await turn(ctx, "Compare ces formations")
    assert result.route == "agent" and result.reply["text"] == "Comparaison."
    codes = [s.error_code for s in ctx.steps if s.tool_name == SEARCH]
    assert codes == [None] * 4 + ["TOOL_CALL_LIMIT"] * (count - 4)


@pytest.mark.db
async def test_tours_d_un_candidat_limites(world: World, db_session: AsyncSession) -> None:
    conv = Conversation(user_id=world.candidate)
    db_session.add(conv)
    await db_session.flush()
    msgs = [Message(conversation_id=conv.id, seq=i, role="user", content="q") for i in (1, 2)]
    db_session.add_all(msgs)
    await db_session.flush()
    # Deux appels au LLM pour le même message = un seul tour.
    db_session.add_all(
        [
            _log(world, step_type="llm_call", status="succeeded", message_id=m.id)
            for m in (msgs[0], msgs[0], msgs[1])
        ]
    )
    await db_session.flush()

    llm = ScriptedChatLlm(text_msg("Réponse."))
    ok = make_ctx(llm, session=db_session, user=candidate(world), agent_candidate_turns_per_day=3)
    assert (await turn(ok, "question")).reply["text"] == "Réponse."

    llm = ScriptedChatLlm(text_msg("Réponse."))
    ctx = make_ctx(llm, session=db_session, user=candidate(world), agent_candidate_turns_per_day=2)
    result = await turn(ctx, "question")
    assert llm.requests == []  # aucun appel au LLM au-delà de la limite
    assert result.route == "fallback" and "2 questions" in result.reply["text"]
    assert [a["type"] for a in result.reply["suggested_actions"]] == ["contact_human"]
    assert any(s.error_code == "RATE_LIMITED" for s in ctx.steps)
