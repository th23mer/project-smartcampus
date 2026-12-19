"""Orchestrateur de l'agent sur LangGraph (SA-62, décision SA-61 / ADR-07).

Un **seul agent** (Qwen3 via `llama-server --jinja`) et des **scénarios guidés**, orchestrés
par un graphe LangGraph :

    START ─┬─ démarche en cours ──► scenario ──────────────────────────► END
           └─ sinon ──────────────► agent ─┬─ appels d'outils ──► tools ─► agent
                                           ├─ limite atteinte ──► limit_fallback ─► END
                                           └─ réponse texte ─────────────────────► END

- `agent` : un appel Chat Completions (`app.agents.llm.generate_with_tools`) avec la consigne
  `prompts/agent_system_fr.txt`, l'historique (SA-37) et les outils **autorisés pour
  l'appelant** ; au-delà de `agent_max_tool_calls`, les outils ne sont plus proposés.
- `tools` : chaque appel passe par le registre (`app.agents.registry`) : validation, identité de
  la session, point de sauvegarde, résultat `{"ok": ...}`, cartes sources.
- `scenario` : une démarche guidée (préinscription, rendez-vous…) enregistrée avec
  `register_scenario` prend la main ; le code mène les étapes (SA-61).

Les nœuds sont des fonctions Python : LangGraph orchestre, le client LLM et le registre restent
ceux du projet (pas de modèle LangChain, pas de SDK OpenAI). Chaque appel LLM et chaque appel
d'outil est écrit dans `agent_action_log` (insertion seule).

Erreurs : LLM absent ou inutilisable → secours déterministe (503, comme `LLMResponder`) ;
dépassement du délai → `LLM_TIMEOUT` (504).

Hors périmètre (autres tâches) : confirmation des écritures et limites par session (SA-63),
recherche documentaire `search_documents` (SA-55), vérificateur de chiffres, flux SSE.
"""

from __future__ import annotations

import asyncio
import hashlib
import logging
import operator
import time
from collections.abc import Callable
from dataclasses import dataclass, field
from datetime import UTC, datetime
from functools import lru_cache
from typing import Annotated, Any, Protocol, TypedDict

from httpx import AsyncClient
from langgraph.errors import GraphRecursionError
from langgraph.graph import END, START, StateGraph
from langgraph.graph.state import CompiledStateGraph
from langgraph.runtime import Runtime
from sqlalchemy.ext.asyncio import AsyncSession

from app.agents.llm import LLMTurn, ToolCallRequest, generate_with_tools
from app.agents.registry import ToolOutcome, ToolRegistry, caller_role, default_registry
from app.core.config import BACKEND_DIR, REPO_DIR, Settings
from app.core.errors import AppError, ErrorCode
from app.core.request_id import get_request_id
from app.models import AgentActionLog, Conversation, Message
from app.services.chat import AssistantReply, unavailable_error
from app.services.conversations import ChatCaller

log = logging.getLogger(__name__)

AGENT_NAME = "smartcampus_agent"
AGENT_PROMPT_FILE = "agent_system_fr.txt"
_PROMPT_DIRS = (REPO_DIR / "prompts", BACKEND_DIR / "prompts")

TOOL_LIMIT_REACHED = "TOOL_LIMIT_REACHED"

#: Réponse fixe si le LLM n'aboutit pas à un texte après la limite d'appels d'outils.
LIMIT_FALLBACK_TEXT = (
    "Je n'ai pas pu rassembler toutes les informations officielles pour cette question. "
    "Peux-tu la préciser (formation, année universitaire) ou demander à être recontacté "
    "par un conseiller ?"
)

#: Libellés des cartes sources selon le type de donnée officielle.
SOURCE_TITLES = {
    "fee_schedule": "Grille des frais",
    "admission_condition": "Conditions d'admission",
    "programme": "Fiche formation",
    "speciality": "Fiche spécialité",
    "bridge": "Passerelle officielle",
    "curriculum": "Plan d'études",
    "subject": "Fiche matière",
    "institution": "Établissement",
    "document_version": "Document officiel",
}


# --- Consigne système ----------------------------------------------------------------------------


@dataclass(frozen=True)
class AgentPrompt:
    text: str
    version: str


@lru_cache
def agent_prompt() -> AgentPrompt:
    """Consigne versionnée : la version est l'empreinte du fichier (traçable dans le journal)."""
    for folder in _PROMPT_DIRS:
        path = folder / AGENT_PROMPT_FILE
        if path.is_file():
            text = path.read_text(encoding="utf-8").strip()
            digest = hashlib.sha256(text.encode("utf-8")).hexdigest()[:8]
            return AgentPrompt(text=text, version=f"agent_system_fr@{digest}")
    raise FileNotFoundError(f"Consigne de l'agent introuvable : {AGENT_PROMPT_FILE}")


def build_agent_messages(
    history: list[dict[str, str]], question: str, *, max_history_messages: int
) -> list[dict[str, Any]]:
    recent = history[-max_history_messages:] if max_history_messages else []
    return [
        {"role": "system", "content": agent_prompt().text},
        *(dict(message) for message in recent),
        {"role": "user", "content": question},
    ]


# --- Scénarios guidés ----------------------------------------------------------------------------


@dataclass
class ScenarioTurn:
    """Ce qu'un scénario reçoit à chaque message de la conversation."""

    session: AsyncSession
    caller: ChatCaller
    conversation: Conversation
    user_message: Message
    context: list[dict[str, str]]
    settings: Settings


class GuidedScenario(Protocol):
    """Démarche guidée menée par le code (SA-61) : préinscription, rendez-vous, entretien…

    `is_active` dit si la démarche est en cours pour cette conversation ; `run` traite le
    message (en général en invoquant le sous-graphe LangGraph du scénario) et rend la réponse.
    """

    name: str

    async def is_active(self, turn: ScenarioTurn) -> bool: ...

    async def run(self, turn: ScenarioTurn) -> AssistantReply: ...


_scenarios: list[GuidedScenario] = []


def register_scenario(scenario: GuidedScenario) -> None:
    """Ajoute une démarche guidée (essayées dans l'ordre d'enregistrement)."""
    if any(existing.name == scenario.name for existing in _scenarios):
        raise ValueError(f"Scénario déjà enregistré : {scenario.name}")
    _scenarios.append(scenario)


def clear_scenarios() -> None:
    _scenarios.clear()


async def _active_scenario(turn: ScenarioTurn) -> GuidedScenario | None:
    for scenario in _scenarios:
        if await scenario.is_active(turn):
            return scenario
    return None


# --- Citations ------------------------------------------------------------------------------------


def citations_from(outcomes: list[ToolOutcome]) -> list[dict[str, Any]]:
    """Cartes sources au format `Citation` du frontend, sans doublon."""
    citations: list[dict[str, Any]] = []
    seen: set[str] = set()
    for outcome in outcomes:
        for source in outcome.sources:
            entity_type = str(source.get("entity_type") or "")
            citation_id = f"{entity_type}:{source.get('entity_id')}:{source.get('version')}"
            if citation_id in seen:
                continue
            seen.add(citation_id)
            title = SOURCE_TITLES.get(entity_type, "Source officielle")
            if source.get("version"):
                title = f"{title} (version {source['version']})"
            citations.append(
                {
                    "id": citation_id,
                    "kind": "document" if entity_type == "document_version" else "catalogue",
                    "title": title,
                    "institution": None,
                    "source": dict(source),
                }
            )
    return citations


# --- Journal --------------------------------------------------------------------------------------


@dataclass
class _Journal:
    """Écrit les étapes dans `agent_action_log` (insertion seule, D33)."""

    session: AsyncSession
    caller: ChatCaller
    conversation: Conversation
    user_message: Message
    prompt_version: str
    rows: list[AgentActionLog] = field(default_factory=list)

    def _base(self) -> dict[str, Any]:
        visitor = self.caller.visitor
        return {
            "conversation_id": self.conversation.id,
            "message_id": self.user_message.id,
            "request_id": get_request_id(),
            "agent": AGENT_NAME,
            "actor_type": caller_role(self.caller),
            "actor_user_id": self.caller.user.id if self.caller.user else None,
            "visitor_session_id": visitor.id if visitor is not None else None,
            "prompt_version": self.prompt_version,
        }

    def llm_call(
        self,
        *,
        status: str,
        duration_ms: int,
        model: str | None,
        turn: LLMTurn | None = None,
        error_code: str | None = None,
    ) -> None:
        summary = None
        if turn is not None:
            names = ", ".join(call.name for call in turn.tool_calls)
            summary = f"appels d'outils : {names}" if names else "réponse texte"
        self._add(
            step_type="llm_call",
            status=status,
            duration_ms=duration_ms,
            model_name=model,
            tokens_in=turn.tokens_in if turn else None,
            tokens_out=turn.tokens_out if turn else None,
            result_summary=summary,
            error_code=error_code,
        )

    def tool_call(self, call: ToolCallRequest, outcome: ToolOutcome, duration_ms: int) -> None:
        arguments = outcome.arguments
        if arguments is None:
            arguments = {"raw": call.arguments[:2000]}
        self._add(
            step_type="tool_call",
            tool_name=call.name,
            tool_kind=outcome.kind,
            call_id=call.id,
            arguments=arguments,
            result=outcome.payload,
            result_summary="ok" if outcome.payload.get("ok") else outcome.error_code,
            status=outcome.status,
            error_code=outcome.error_code,
            duration_ms=duration_ms,
        )

    def _add(self, **fields: Any) -> None:
        # Heure réelle de l'étape : toutes les lignes d'un tour partagent la même transaction,
        # donc le `now()` par défaut de PostgreSQL leur donnerait la même heure.
        row = AgentActionLog(**self._base(), occurred_at=datetime.now(UTC), **fields)
        self.session.add(row)
        self.rows.append(row)


def _limit_outcome(call: ToolCallRequest) -> ToolOutcome:
    message = "Limite d'appels d'outils atteinte : réponds maintenant avec ce que tu as."
    return ToolOutcome(
        tool_name=call.name,
        status="refused",
        error_code=TOOL_LIMIT_REACHED,
        payload={"ok": False, "code": TOOL_LIMIT_REACHED, "message": message, "details": None},
    )


async def _keep_journal(session: AsyncSession) -> None:
    """Enregistre les étapes déjà journalisées avant de renvoyer l'erreur ; un échec ici ne doit
    pas masquer l'erreur d'origine."""
    try:
        await session.commit()
    except Exception:
        log.exception("Journal de l'agent non enregistré")
        await session.rollback()


def _ms(start: float) -> int:
    return max(0, round((time.perf_counter() - start) * 1000))


# --- Graphe LangGraph -----------------------------------------------------------------------------


class AgentState(TypedDict):
    """État d'un tour de l'agent (les listes et compteurs s'accumulent entre les nœuds)."""

    messages: Annotated[list[dict[str, Any]], operator.add]
    outcomes: Annotated[list[ToolOutcome], operator.add]
    tool_calls_done: Annotated[int, operator.add]
    tokens_in: Annotated[int, operator.add]
    tokens_out: Annotated[int, operator.add]
    pending_calls: list[ToolCallRequest]
    tools_offered: bool
    model: str | None
    text: str | None
    finish_reason: str
    use_scenario: bool
    scenario_reply: AssistantReply | None


@dataclass
class AgentContext:
    """Objets du tour courant, passés aux nœuds par LangGraph (`Runtime.context`)."""

    session: AsyncSession
    caller: ChatCaller
    settings: Settings
    registry: ToolRegistry
    journal: _Journal
    client: AsyncClient
    tools: list[dict[str, Any]]
    scenario: GuidedScenario | None = None
    scenario_turn: ScenarioTurn | None = None


async def _agent_node(state: AgentState, runtime: Runtime[AgentContext]) -> dict[str, Any]:
    ctx = runtime.context
    offered = ctx.tools if state["tool_calls_done"] < ctx.settings.agent_max_tool_calls else []
    step = time.perf_counter()
    try:
        turn = await generate_with_tools(ctx.settings, state["messages"], offered, ctx.client)
    except AppError as exc:
        ctx.journal.llm_call(
            status="timeout" if exc.code == ErrorCode.LLM_TIMEOUT else "failed",
            duration_ms=_ms(step),
            model=ctx.settings.llm_model,
            error_code=str(exc.code),
        )
        raise
    ctx.journal.llm_call(status="succeeded", duration_ms=_ms(step), model=turn.model, turn=turn)

    update: dict[str, Any] = {
        "tokens_in": turn.tokens_in or 0,
        "tokens_out": turn.tokens_out or 0,
        "model": turn.model or state["model"],
        "pending_calls": turn.tool_calls,
        "tools_offered": bool(offered),
    }
    if not turn.tool_calls:
        update["text"] = turn.content
    elif offered:
        update["messages"] = [
            {
                "role": "assistant",
                "content": turn.content,
                "tool_calls": [
                    {
                        "id": call.id,
                        "type": "function",
                        "function": {"name": call.name, "arguments": call.arguments},
                    }
                    for call in turn.tool_calls
                ],
            }
        ]
    return update


def _after_agent(state: AgentState) -> str:
    if not state["pending_calls"]:
        return END
    return "tools" if state["tools_offered"] else "limit_fallback"


async def _tools_node(state: AgentState, runtime: Runtime[AgentContext]) -> dict[str, Any]:
    ctx = runtime.context
    done = state["tool_calls_done"]
    executed = 0
    messages: list[dict[str, Any]] = []
    outcomes: list[ToolOutcome] = []
    for call in state["pending_calls"]:
        step = time.perf_counter()
        if done + executed >= ctx.settings.agent_max_tool_calls:
            outcome = _limit_outcome(call)
        else:
            outcome = await ctx.registry.execute(ctx.session, ctx.caller, call.name, call.arguments)
            executed += 1
        ctx.journal.tool_call(call, outcome, _ms(step))
        outcomes.append(outcome)
        messages.append(
            {"role": "tool", "tool_call_id": call.id, "content": outcome.content_for_llm()}
        )
    return {
        "messages": messages,
        "outcomes": outcomes,
        "tool_calls_done": executed,
        "pending_calls": [],
    }


async def _limit_fallback_node(state: AgentState) -> dict[str, Any]:
    return {"text": LIMIT_FALLBACK_TEXT, "finish_reason": "fallback_deterministic"}


async def _scenario_node(state: AgentState, runtime: Runtime[AgentContext]) -> dict[str, Any]:
    ctx = runtime.context
    assert ctx.scenario is not None and ctx.scenario_turn is not None
    return {"scenario_reply": await ctx.scenario.run(ctx.scenario_turn)}


def _route_start(state: AgentState) -> str:
    return "scenario" if state["use_scenario"] else "agent"


@lru_cache
def agent_graph() -> CompiledStateGraph:
    """Graphe compilé une fois ; les objets du tour passent par `context`."""
    graph = StateGraph(AgentState, context_schema=AgentContext)
    graph.add_node("scenario", _scenario_node)
    graph.add_node("agent", _agent_node)
    graph.add_node("tools", _tools_node)
    graph.add_node("limit_fallback", _limit_fallback_node)
    graph.add_conditional_edges(START, _route_start, ["scenario", "agent"])
    graph.add_edge("scenario", END)
    graph.add_conditional_edges("agent", _after_agent, ["tools", "limit_fallback", END])
    graph.add_edge("tools", "agent")
    graph.add_edge("limit_fallback", END)
    return graph.compile()


def agent_graph_mermaid() -> str:
    """Schéma du graphe (Mermaid), pour la documentation et les preuves."""
    return agent_graph().get_graph().draw_mermaid()


# --- Répondeur ------------------------------------------------------------------------------------


class AgentResponder:
    """`ChatResponder` de l'agent LangGraph (activé par `AGENT_ENABLED=true`)."""

    def __init__(
        self,
        settings: Settings,
        registry: ToolRegistry | None = None,
        client_factory: Callable[[], AsyncClient] = AsyncClient,
    ) -> None:
        self.settings = settings
        self.registry = registry if registry is not None else default_registry()
        self.client_factory = client_factory

    async def reply(
        self,
        session: AsyncSession,
        caller: ChatCaller,
        conversation: Conversation,
        user_message: Message,
        context: list[dict[str, str]],
    ) -> AssistantReply:
        assert user_message.content is not None
        settings = self.settings
        prompt = agent_prompt()
        journal = _Journal(session, caller, conversation, user_message, prompt.version)
        scenario_turn = ScenarioTurn(session, caller, conversation, user_message, context, settings)
        scenario = await _active_scenario(scenario_turn)

        started = time.perf_counter()
        state: AgentState = {
            "messages": build_agent_messages(
                context, user_message.content, max_history_messages=settings.memory_context_messages
            ),
            "outcomes": [],
            "tool_calls_done": 0,
            "tokens_in": 0,
            "tokens_out": 0,
            "pending_calls": [],
            "tools_offered": False,
            "model": settings.llm_model,
            "text": None,
            "finish_reason": "completed",
            "use_scenario": scenario is not None,
            "scenario_reply": None,
        }
        # Garde-fou de LangGraph en plus de la limite d'outils : agent + outils par appel, plus
        # le dernier agent et la réponse de repli.
        recursion_limit = 2 * settings.agent_max_tool_calls + 4
        try:
            async with asyncio.timeout(settings.agent_turn_timeout_s):
                async with self.client_factory() as client:
                    run_context = AgentContext(
                        session=session,
                        caller=caller,
                        settings=settings,
                        registry=self.registry,
                        journal=journal,
                        client=client,
                        tools=self.registry.schemas_for(caller),
                        scenario=scenario,
                        scenario_turn=scenario_turn,
                    )
                    try:
                        final = await agent_graph().ainvoke(
                            state,
                            context=run_context,
                            config={"recursion_limit": recursion_limit},
                        )
                    except GraphRecursionError:
                        final = {**state, "text": None, "finish_reason": "fallback_deterministic"}
        except TimeoutError:
            await _keep_journal(session)
            raise AppError(ErrorCode.LLM_TIMEOUT) from None
        except AppError as exc:
            await _keep_journal(session)
            if exc.code == ErrorCode.LLM_UNAVAILABLE:
                raise unavailable_error(caller, user_message) from None
            raise

        if final.get("scenario_reply") is not None:
            return final["scenario_reply"]

        citations = citations_from(final["outcomes"])
        await session.flush()
        finish_reason = final["finish_reason"]
        return AssistantReply(
            text=final["text"] or LIMIT_FALLBACK_TEXT,
            finish_reason=finish_reason if final["text"] else "fallback_deterministic",
            grounding="grounded" if citations else "not_applicable",
            sources=citations,
            model_name=final["model"],
            prompt_version=prompt.version,
            tokens_in=final["tokens_in"] or None,
            tokens_out=final["tokens_out"] or None,
            latency_ms=_ms(started),
        )
