"""ADR-07 : routeur, boucle agent ⇄ outils et mécanique des scénarios.

Seul le LLM est une doublure (`httpx.MockTransport` scripté, aucun appel réseau). Les outils sont
les vrais, sur PostgreSQL ; l'état du graphe est gardé par un `MemorySaver`.
"""

from __future__ import annotations

import json
import uuid
from collections.abc import Iterator
from datetime import UTC, datetime
from pathlib import Path
from typing import Any

import httpx
import pytest
from langgraph.checkpoint.memory import MemorySaver
from langgraph.graph.state import CompiledStateGraph
from sqlalchemy.ext.asyncio import AsyncSession

from app.agents import prompts as prompts_mod
from app.agents import tools_registry
from app.agents.graph import compiled_graph, run_turn
from app.agents.routing import detect_intent, route_turn
from app.agents.scenarios.base import (
    Choice,
    Scenario,
    Step,
    build_subgraph,
    parse_academic_year,
    parse_level,
    parse_yes_no,
    reply,
)
from app.agents.state import AgentContext, fresh_turn_state
from app.agents.tools_registry import CallerContext, Confirmation, execute_tool, values_hash
from app.core.errors import AppError, ErrorCode
from app.services.agent_config import ToolAvailability
from tests.api.conftest import World
from tests.conftest import make_settings


class ScriptedChatLlm:
    """Doublure du serveur Chat Completions (niveau HTTP) : réponses scriptées, dans l'ordre."""

    def __init__(self, *responses: dict[str, Any]) -> None:
        self.responses = list(responses)
        self.requests: list[dict[str, Any]] = []

    def __call__(self, request: httpx.Request) -> httpx.Response:
        body = json.loads(request.content)
        self.requests.append(body)
        message = self.responses.pop(0) if len(self.responses) > 1 else self.responses[0]
        return httpx.Response(
            200,
            json={
                "choices": [{"message": message, "finish_reason": "stop"}],
                "usage": {"prompt_tokens": 10, "completion_tokens": 5},
            },
        )


def text_msg(text: str) -> dict[str, Any]:
    return {"role": "assistant", "content": text}


def tool_msg(name: str, arguments: Any, call_id: str = "c1") -> dict[str, Any]:
    args = arguments if isinstance(arguments, str) else json.dumps(arguments)
    return {
        "role": "assistant",
        "content": None,
        "tool_calls": [
            {"id": call_id, "type": "function", "function": {"name": name, "arguments": args}}
        ],
    }


def make_ctx(
    llm: ScriptedChatLlm | None = None,
    *,
    user=None,
    session: AsyncSession | None = None,
    **settings_overrides: Any,
) -> AgentContext:
    """Contexte d'un tour ; `session` est nécessaire dès que la boucle de l'agent est utilisée."""
    if llm is None:
        settings = make_settings(**settings_overrides)
        transport = httpx.MockTransport(lambda r: pytest.fail("aucun appel LLM attendu"))
    else:
        settings = make_settings(
            llm_base_url="https://llm.test/v1", llm_model="doublure-llm", **settings_overrides
        )
        transport = httpx.MockTransport(llm)
    caller = CallerContext(
        session=session or AsyncSession(),
        settings=settings,
        conversation_id=uuid.uuid4(),
        user=user,
    )
    return AgentContext(caller=caller, history=[], http=httpx.AsyncClient(transport=transport))


def confirmed(
    values: dict[str, Any], scenario: str = "preregistration", at: datetime | None = None
) -> Confirmation:
    """Confirmation telle que le moteur des scénarios la produit (SA-63)."""
    return Confirmation(scenario, values_hash(values), at or datetime.now(UTC))


def text_turn(text: str) -> dict[str, Any]:
    return {"kind": "text", "text": text}


def action_turn(action: dict[str, Any]) -> dict[str, Any]:
    return {"kind": "action", "text": action.get("label", ""), "action": action}


# --- Routeur (code pur) --------------------------------------------------------------------------


@pytest.mark.parametrize(
    ("text", "expected"),
    [
        ("Je veux m'inscrire", "preregistration"),
        ("préinscription", "preregistration"),
        ("nheb ntsajel fi licence", "preregistration"),
        ("je voudrais prendre rendez-vous", "appointment"),
        ("rdv svp", "appointment"),
        ("je veux un rdv pour l'entretien", "appointment"),
        ("rendez-vous d'inscription", "appointment"),
        ("Je veux réserver mon entretien", "appointment"),
        ("je veux demander une équivalence", "equivalence"),
        ("je veux passer le QCM", "interview_mcq"),
        # Questions d'information ou sans demande évidente : l'agent répond.
        ("Combien coûtent les frais d'inscription ?", None),
        ("9adech el frais ?", None),
        ("Je souhaite étudier l'IA", None),
        ("Quels parcours conseillez-vous ?", None),
        ("quelles sont les conditions d'inscription en licence ?", None),
    ],
)
def test_intention_evidente(text: str, expected: str | None) -> None:
    assert detect_intent(text) == expected


def test_route_action_et_texte() -> None:
    assert route_turn(action_turn({"type": "start_preregistration"})) == (
        "action",
        "preregistration",
    )
    assert route_turn(action_turn({"type": "contact_human"})) == ("action", None)
    assert route_turn(text_turn("je veux m'inscrire")) == ("intent", "preregistration")
    assert route_turn(text_turn("bonjour")) == ("agent", None)


@pytest.mark.parametrize(
    ("parser", "text", "value"),
    [
        (parse_yes_no, "oui je confirme", "yes"),
        (parse_yes_no, "ey behi", "yes"),
        (parse_yes_no, "non merci", "no"),
        (parse_level, "en 2e année", "2"),
        (parse_level, "loula", "1"),
        (parse_academic_year, "2026/2027", "2026-2027"),
        (parse_academic_year, "pour 2026", "2026-2027"),
    ],
)
def test_analyse_deterministe(parser, text: str, value: str) -> None:
    choices = [
        Choice("yes", "Oui"),
        Choice("no", "Non"),
        Choice("1", "1re année"),
        Choice("2", "2e année"),
        Choice("2026-2027", "2026-2027"),
    ]
    assert parser(text, choices).value == value


# --- Registre d'outils ---------------------------------------------------------------------------


SEARCH = "search_catalogue"


async def test_registre_unifie_et_outils_montres_au_llm() -> None:
    names = set(tools_registry.REGISTRY)
    assert {
        "get_fees",
        "get_admission_conditions",
        "check_eligibility",
        "search_catalogue",
        "explore_paths_from",
        "recommend_orientation",
        "create_preregistration",
        "book_appointment",
        "start_interview_mcq",
    } <= names
    specs = tools_registry.llm_tools(ToolAvailability())
    shown = {t["function"]["name"] for t in specs}
    assert shown == names - {"create_preregistration", "book_appointment", "start_interview_mcq"}
    assert all(t["type"] == "function" for t in specs)


@pytest.mark.db
async def test_execute_tool_gardes(world: World, db_session: AsyncSession) -> None:
    ctx = make_ctx(session=db_session).caller
    unknown = await execute_tool("drop_database", "{}", ctx)
    assert unknown.status == "refused" and unknown.error_code == "UNKNOWN_TOOL"
    bad_json = await execute_tool(SEARCH, "{oops", ctx)
    assert bad_json.error_code == "INVALID_ARGUMENTS"
    # Le LLM ne peut pas injecter l'identité : champ inconnu refusé par le schéma.
    injected = await execute_tool(SEARCH, {"query": "a", "user_id": str(uuid.uuid4())}, ctx)
    assert injected.error_code == "INVALID_ARGUMENTS"
    write = await execute_tool("create_preregistration", {}, ctx)
    assert write.status == "refused" and write.error_code == "WRITE_REQUIRES_SCENARIO"
    visitor = await execute_tool(
        "create_preregistration", {}, ctx, confirmation=confirmed({}), confirmed_values={}
    )
    assert visitor.error_code == "FORBIDDEN"
    assert visitor.result["details"]["reason"] == "account_required"
    ok = await execute_tool(SEARCH, json.dumps({"query": world.programme_code}), ctx)
    assert ok.ok
    assert [r["code"] for r in ok.result["data"]["results"]] == [world.programme_code]


# --- Boucle de l'agent ---------------------------------------------------------------------------


async def turn(ctx: AgentContext, text: str, saver=None, thread: str | None = None):
    return await run_turn(saver or MemorySaver(), thread or str(uuid.uuid4()), text_turn(text), ctx)


@pytest.mark.db
async def test_texte_libre_sans_llm_leve_llm_unavailable(db_session: AsyncSession) -> None:
    ctx = make_ctx(session=db_session)
    with pytest.raises(AppError) as err:
        await turn(ctx, "9adech el frais ?")
    assert err.value.code == ErrorCode.LLM_UNAVAILABLE
    assert [(s.step_type, s.status) for s in ctx.steps][-1] == ("llm_call", "failed")


@pytest.mark.db
async def test_boucle_outil_valide(world: World, db_session: AsyncSession) -> None:
    llm = ScriptedChatLlm(
        tool_msg(SEARCH, {"query": world.programme_code}), text_msg("Voici la réponse.")
    )
    ctx = make_ctx(llm, session=db_session)
    result = await turn(ctx, "Quels sont les frais ?")
    assert result.route == "agent" and result.reply["text"] == "Voici la réponse."
    first, second = llm.requests
    assert first["tools"] and first["messages"][0]["role"] == "system"
    sent = second["messages"][-1]
    assert (sent["role"], sent["tool_call_id"], sent["name"]) == ("tool", "c1", SEARCH)
    assert json.loads(sent["content"])["data"]["results"][0]["code"] == world.programme_code
    kinds = [(s.step_type, s.tool_name, s.status) for s in ctx.steps]
    assert ("tool_call", SEARCH, "succeeded") in kinds
    assert sum(1 for k in kinds if k[0] == "llm_call") == 2
    # Carte source relevée par le code dans le résultat de l'outil.
    [card] = result.reply["sources"]
    assert (card["id"], card["kind"], card["source"]["entity_type"]) == (
        "S1",
        "catalogue",
        "programme",
    )
    assert result.reply["grounding"] == "grounded"
    times = [s.occurred_at for s in ctx.steps]
    assert times == sorted(times) and len(set(times)) == len(times)


@pytest.mark.db
async def test_sources_remises_a_zero_a_chaque_tour(world: World, db_session: AsyncSession) -> None:
    llm = ScriptedChatLlm(
        tool_msg(SEARCH, {"query": world.programme_code}),
        text_msg("Réponse."),
        text_msg("De rien."),
    )
    saver, ctx = MemorySaver(), make_ctx(llm, session=db_session)
    assert (await turn(ctx, "Quelle licence ?", saver, "t")).reply["sources"]
    second = await turn(ctx, "merci", saver, "t")
    assert second.reply["sources"] == [] and second.reply["grounding"] == "not_applicable"


@pytest.mark.db
async def test_outil_inconnu_une_seule_nouvelle_tentative(db_session: AsyncSession) -> None:
    llm = ScriptedChatLlm(tool_msg("inconnu", {}), text_msg("Réponse après correction."))
    result = await turn(make_ctx(llm, session=db_session), "question")
    assert result.route == "agent"
    assert json.loads(llm.requests[1]["messages"][-1]["content"])["code"] == "UNKNOWN_TOOL"

    llm = ScriptedChatLlm(
        tool_msg("inconnu", {}), tool_msg(SEARCH, '{"mot": 1}'), text_msg("jamais")
    )
    ctx = make_ctx(llm, session=db_session)
    result = await turn(ctx, "question")
    assert result.route == "fallback" and result.reply["finish_reason"] == "fallback_human"
    assert [a["type"] for a in result.reply["suggested_actions"]] == ["contact_human"]
    assert [s.error_code for s in ctx.steps if s.step_type == "guardrail" and s.error_code] == [
        "UNKNOWN_TOOL",
        "INVALID_ARGUMENTS",
    ]


@pytest.mark.db
async def test_arguments_invalides_renvoyes_au_llm(db_session: AsyncSession) -> None:
    llm = ScriptedChatLlm(tool_msg(SEARCH, {"query": 3}), text_msg("ok"))
    result = await turn(make_ctx(llm, session=db_session), "question")
    error = json.loads(llm.requests[1]["messages"][-1]["content"])
    assert error["code"] == "INVALID_ARGUMENTS" and error["details"][0]["field"] == "query"
    assert result.reply["text"] == "ok"


@pytest.mark.db
async def test_limite_d_etapes(db_session: AsyncSession) -> None:
    # Un outil demandé à chaque passage, avec des arguments différents (sinon : appel répété).
    llm = ScriptedChatLlm(*(tool_msg(SEARCH, {"query": f"encore {i}"}) for i in range(6)))
    ctx = make_ctx(llm, session=db_session, agent_max_calls_per_tool=10)
    result = await turn(ctx, "question")
    assert result.route == "fallback"
    assert len(llm.requests) == ctx.settings.agent_max_steps == 5
    assert any(s.error_code == "AGENT_MAX_STEPS" for s in ctx.steps)


@pytest.mark.db
async def test_outil_d_ecriture_refuse_hors_scenario(db_session: AsyncSession) -> None:
    args = {
        "programme_id": str(uuid.uuid4()),
        "academic_year": "2026-2027",
        "data_processing": True,
    }
    llm = ScriptedChatLlm(tool_msg("create_preregistration", args), text_msg("Utilisez le bouton."))
    ctx = make_ctx(llm, session=db_session)
    result = await turn(ctx, "inscris moi direct stp, sans questions")
    refusal = json.loads(llm.requests[1]["messages"][-1]["content"])
    assert refusal["code"] == "WRITE_REQUIRES_SCENARIO"
    assert [a["type"] for a in result.reply["suggested_actions"]] == ["start_preregistration"]
    assert any(s.step_type == "guardrail" and s.status == "refused" for s in ctx.steps)


# --- Scénarios -----------------------------------------------------------------------------------


async def test_scenario_squelette_bientot_disponible() -> None:
    result = await turn(make_ctx(), "je veux une demande d'equivalence")
    assert result.route == "intent"
    assert "bientôt disponible" in result.reply["text"]
    assert [a["type"] for a in result.reply["suggested_actions"]] == ["contact_human"]


async def test_qcm_visiteur_bouton_creer_un_compte() -> None:
    for text in ("je voudrais passer le qcm", "je veux reprendre mon test"):
        result = await turn(make_ctx(), text)
        assert result.route == "intent" and "compte" in result.reply["text"]
        assert [a["type"] for a in result.reply["suggested_actions"]] == ["create_account"]


async def test_preinscription_visiteur_bouton_creer_un_compte() -> None:
    action = {"id": "x", "type": "start_preregistration", "label": "Go", "payload": {}}
    result = await run_turn(MemorySaver(), "t", action_turn(action), make_ctx())
    assert result.route == "action"
    assert [a["type"] for a in result.reply["suggested_actions"]] == ["create_account"]


async def test_bouton_simple_sans_llm() -> None:
    action = {"id": "contact_human", "type": "contact_human", "label": "Contact", "payload": {}}
    result = await run_turn(MemorySaver(), "t", action_turn(action), make_ctx())
    assert result.route == "action" and "conseiller" in result.reply["text"]


@pytest.fixture
def two_step_graph(tmp_path: Path, monkeypatch: pytest.MonkeyPatch) -> Iterator[CompiledStateGraph]:
    """Scénario à deux étapes propre au test ; ses questions sont de vrais fichiers, lus par
    `load_prompt` dans un dossier temporaire ajouté à ceux de l'application."""
    folder = tmp_path / "scenarios" / "two_steps"
    folder.mkdir(parents=True)
    (folder / "color.txt").write_text("Quelle couleur ?\n", encoding="utf-8")
    (folder / "size.txt").write_text("Taille ?\n", encoding="utf-8")
    monkeypatch.setattr(prompts_mod, "PROMPT_DIRS", (*prompts_mod.PROMPT_DIRS, tmp_path))

    async def colors(ctx, data):
        return [Choice("red", "Rouge"), Choice("blue", "Bleu"), Choice("navy", "Bleu marine")]

    async def sizes(ctx, data):
        return [Choice("s", "Petite"), Choice("l", "Grande")]

    async def finish(ctx, data, confirmation):
        return reply(f"fini : {data['color']} {data['size']}")

    scenario = Scenario(
        "two_steps", (Step("color", choices=colors), Step("size", choices=sizes)), finish=finish
    )
    graph = build_subgraph(scenario).copy(update={"checkpointer": MemorySaver()})
    yield graph
    prompts_mod.load_prompt.cache_clear()  # les fichiers du test ne restent pas en cache


async def _play(graph, ctx, payload, thread="t1"):
    config = {"configurable": {"thread_id": thread}}
    return await graph.ainvoke(payload, config, context=ctx)


async def test_scenario_reponse_claire_puis_reprise(two_step_graph) -> None:
    from langgraph.types import Command

    ctx = make_ctx()
    out = await _play(two_step_graph, ctx, {**fresh_turn_state(text_turn("go")), "route": "intent"})
    question = out["__interrupt__"][0].value
    assert question["text"] == "Quelle couleur ?" and question["route"] == "intent"
    assert [a["id"] for a in question["suggested_actions"]] == [
        "color-1",
        "color-2",
        "color-3",
        "cancel",
    ]
    # Réponse claire : code seul (aucun appel LLM : le transport échouerait).
    out = await _play(two_step_graph, ctx, Command(resume=text_turn("rouge")))
    assert out["__interrupt__"][0].value["route"] == "scenario_code"
    # Bouton : route `action`.
    button = {"type": "choose", "payload": {"step": "size", "value": "l"}}
    out = await _play(two_step_graph, ctx, Command(resume=action_turn(button)))
    assert out["reply"]["text"] == "fini : red l" and out["route"] == "action"
    assert out["scenario"] is None


async def test_scenario_extraction_llm_si_ambigu(two_step_graph) -> None:
    from langgraph.types import Command

    llm = ScriptedChatLlm(text_msg('{"value": "navy"}'))
    ctx = make_ctx(llm)
    await _play(two_step_graph, ctx, fresh_turn_state(text_turn("go")), "t2")
    out = await _play(two_step_graph, ctx, Command(resume=text_turn("comme la mer la nuit")), "t2")
    question = out["__interrupt__"][0].value
    assert question["route"] == "scenario_llm" and question["text"] == "Taille ?"
    request = llm.requests[0]
    assert request["response_format"]["json_schema"]["schema"]["properties"]["value"]["enum"] == [
        "red",
        "blue",
        "navy",
        None,
    ]
    assert "tools" not in request
    assert any(s.agent == "scenario_extractor" for s in ctx.steps)


async def test_scenario_texte_libre_sans_llm_annonce_l_indisponibilite(two_step_graph) -> None:
    from langgraph.types import Command

    ctx = make_ctx()
    await _play(two_step_graph, ctx, fresh_turn_state(text_turn("go")), "t3")
    out = await _play(
        two_step_graph, ctx, Command(resume=text_turn("quelque chose de sombre")), "t3"
    )
    question = out["__interrupt__"][0].value
    assert question["text"].startswith("L'assistant ne peut pas interpréter")
    assert question["text"].endswith("Quelle couleur ?")
    out = await _play(two_step_graph, ctx, Command(resume=text_turn("annuler")), "t3")
    assert "annulée" in out["reply"]["text"] and out["scenario"] is None


def test_graphe_exportable_en_mermaid() -> None:
    mermaid = compiled_graph().get_graph(xray=True).draw_mermaid()
    for node in ("route", "agent", "tools", "fallback", "preregistration", "consent"):
        assert node in mermaid


@pytest.mark.parametrize(
    ("text", "expected"),
    [
        ("Votre rendez-vous est confirmé pour le 24 décembre 2026 à 10h00.", "appointment"),
        ("Le premier rendez-vous est le 24 décembre 2026. Voulez-vous confirmer ?", "appointment"),
        ("J'ai bien réservé votre entretien.", "appointment"),
        ("Votre préinscription a été enregistrée.", "preregistration"),
        ("Votre rendez-vous n'est pas confirmé.", None),
        ("Vous pouvez prendre rendez-vous avec un conseiller.", None),
        ("Les frais de la licence sont de 5 200 DT, source : fiche officielle.", None),
    ],
)
def test_demarche_annoncee_sans_etre_faite(text: str, expected: str | None) -> None:
    """Vu avec Qwen3-14B le 21/12 : « Votre rendez-vous est confirmé », sans rien en base."""
    from app.agents.agent_loop import false_claim

    assert false_claim(text) == expected
