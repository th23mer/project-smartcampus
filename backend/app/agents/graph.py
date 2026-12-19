"""Graphe LangGraph de l'agent unique + scénarios guidés (ADR-07).

```
START → route ─┬─ action ──────────────► END            (bouton simple, sans LLM)
               ├─ <scénario> (sous-graphe) ► END        (bouton ou intention évidente)
               └─ agent ⇄ tools ─► END                  (LLM + outils, ≤ agent_max_steps)
                      └──► fallback ─► END              (limite atteinte, erreurs d'outil)
```

Un scénario en attente d'une réponse est **repris** là où il s'est arrêté (`interrupt()` dans
l'étape, `Command(resume=...)` au message suivant) : voir `run_turn`. Le graphe est compilé une
fois ; le checkpointer (Postgres en production, `MemorySaver` dans les tests) est attaché à chaque
tour par `graph.copy(update={"checkpointer": ...})`.
"""

from __future__ import annotations

from dataclasses import dataclass
from functools import lru_cache
from typing import Any

from langgraph.checkpoint.base import BaseCheckpointSaver
from langgraph.graph import END, START, StateGraph
from langgraph.graph.state import CompiledStateGraph
from langgraph.runtime import Runtime
from langgraph.types import Command

from app.agents.agent_loop import action_node, agent_node, fallback_node, tools_node
from app.agents.routing import route_turn
from app.agents.scenarios import SCENARIOS
from app.agents.scenarios.base import build_subgraph
from app.agents.state import AgentContext, AgentReply, AgentState, TurnInput, fresh_turn_state


async def route_node(state: AgentState, runtime: Runtime[AgentContext]) -> dict[str, Any]:
    """Routeur en code pur (aucun LLM) : action, intention évidente ou agent."""
    route, scenario = route_turn(state["turn"])
    runtime.context.record(
        agent="router",
        step_type="guardrail",
        status="succeeded",
        tool_name="route",
        tool_kind="deterministic",
        result={"route": route, "scenario": scenario},
        result_summary=f"{route} → {scenario or route}",
    )
    return {"route": route, "scenario": scenario}


def _after_route(state: AgentState) -> str:
    if state.get("scenario"):
        return state["scenario"]
    return "action" if state.get("route") == "action" else "agent"


def build_graph() -> StateGraph:
    graph = StateGraph(AgentState, context_schema=AgentContext)
    graph.add_node("route", route_node)
    graph.add_node("action", action_node)
    graph.add_node("agent", agent_node, destinations=("tools", "fallback", END))
    graph.add_node("tools", tools_node, destinations=("agent", "fallback"))
    graph.add_node("fallback", fallback_node)
    for code, scenario in SCENARIOS.items():
        graph.add_node(code, build_subgraph(scenario))
        graph.add_edge(code, END)
    graph.add_edge(START, "route")
    graph.add_conditional_edges("route", _after_route, ["action", "agent", *SCENARIOS.keys()])
    graph.add_edge("action", END)
    graph.add_edge("fallback", END)
    return graph


@lru_cache
def compiled_graph() -> CompiledStateGraph:
    """Graphe compilé une seule fois (sans checkpointer : il est attaché à chaque tour)."""
    return build_graph().compile(name="smartcampus_agent")


@dataclass
class TurnResult:
    reply: AgentReply
    route: str


def _pending_interrupt(snapshot: Any) -> bool:
    return any(task.interrupts for task in snapshot.tasks)


async def run_turn(
    checkpointer: BaseCheckpointSaver, thread_id: str, turn: TurnInput, ctx: AgentContext
) -> TurnResult:
    """Exécute un tour : reprise du scénario en attente, sinon nouveau passage par `route`.

    Les erreurs `LLM_UNAVAILABLE` / `LLM_TIMEOUT` d'un nœud remontent telles quelles.
    """
    graph = compiled_graph().copy(update={"checkpointer": checkpointer})
    config = {"configurable": {"thread_id": thread_id}}
    snapshot = await graph.aget_state(config)
    payload: Any = Command(resume=turn) if _pending_interrupt(snapshot) else fresh_turn_state(turn)
    result = await graph.ainvoke(payload, config, context=ctx)
    interrupts = result.get("__interrupt__") or []
    if interrupts:  # question d'un scénario : elle porte aussi la route du tour
        value = dict(interrupts[0].value)
        route = value.pop("route", None) or "scenario_code"
        return TurnResult(reply=value, route=route)  # type: ignore[arg-type]
    return TurnResult(reply=result["reply"], route=result.get("route") or "agent")
