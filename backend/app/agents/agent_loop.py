"""Boucle de l'agent unique « conseiller SmartCampus » : LLM ⇄ outils (ADR-07 §3).

- nœud `agent` : envoie la consigne système (versionnée), l'historique, le message et les
  schémas des outils de **lecture** ; si le LLM demande des outils → nœud `tools`, sinon fin ;
- nœud `tools` : exécute chaque appel par `execute_tool` (validation Pydantic, droits, contexte
  injecté), renvoie les résultats au LLM et revient à `agent` ;
- limites : `agent_max_steps` passages et `agent_timeout_s` secondes par tour ; outil inconnu ou
  arguments invalides : **une seule** nouvelle tentative, puis nœud `fallback` (réponse fixe) ;
- un outil d'écriture demandé dans la boucle libre est **refusé** ; le code propose alors le
  bouton du scénario guidé correspondant ;
- LLM absent ou en panne : l'erreur `LLM_UNAVAILABLE` / `LLM_TIMEOUT` remonte au répondeur, qui
  applique le secours déterministe existant (503 / 504, SA-5 §3.5).
"""

from __future__ import annotations

from typing import Any

from langgraph.graph import END
from langgraph.runtime import Runtime
from langgraph.types import Command

from app.agents import actions
from app.agents.citations import collect_citations, final_citations, merge_citations
from app.agents.conversation_context import build_conversation_context
from app.agents.llm import chat_with_tools
from app.agents.prompts import load_prompt, render_prompt
from app.agents.state import AgentContext, AgentState
from app.agents.tools_registry import (
    WRITE_TOOL_SCENARIO,
    CallerContext,
    ToolOutcome,
    execute_tool,
    llm_tools,
)
from app.core.errors import AppError, ErrorCode
from app.services.agent_config import load_availability

AGENT_NAME = "smartcampus_advisor"
AGENT_PROMPT = "agent_tools_fr.txt"
#: Erreurs d'appel (outil inconnu ou désactivé, arguments invalides) tolérées avant la réponse
#: de secours.
MAX_TOOL_ERRORS = 1
_CALL_ERRORS = {"UNKNOWN_TOOL", "TOOL_DISABLED", "INVALID_ARGUMENTS"}


def _initial_messages(state: AgentState, ctx: AgentContext) -> list[dict[str, Any]]:
    turns = build_conversation_context(
        ctx.history,
        state["turn"].get("text", ""),
        max_history_messages=ctx.settings.memory_context_messages,
    )
    addendum = render_prompt(AGENT_PROMPT, {"today": ctx.caller.today.isoformat()})
    turns[0] = {"role": "system", "content": f"{turns[0]['content']}\n\n{addendum}"}
    return turns


async def agent_node(state: AgentState, runtime: Runtime[AgentContext]) -> Command:
    ctx = runtime.context
    messages = list(state.get("agent_messages") or []) or _initial_messages(state, ctx)
    steps = state.get("agent_steps", 0) + 1
    tools = llm_tools(await load_availability(ctx.caller.session))
    try:
        result = await chat_with_tools(
            ctx.settings,
            messages,
            ctx.http,
            tools=tools,
            timeout_s=ctx.remaining_s(),
        )
    except AppError as exc:
        ctx.record(
            agent=AGENT_NAME,
            step_type="llm_call",
            status="timeout" if exc.code == ErrorCode.LLM_TIMEOUT else "failed",
            error_code=str(exc.code),
            model_name=ctx.settings.llm_model,
            prompt_version=AGENT_PROMPT,
        )
        raise
    ctx.record(
        agent=AGENT_NAME,
        step_type="llm_call",
        status="succeeded",
        duration_ms=result.latency_ms,
        result_summary=(
            f"{len(result.tool_calls)} appel(s) d'outil demandé(s)"
            if result.tool_calls
            else "réponse rédigée"
        ),
        model_name=result.model,
        prompt_version=AGENT_PROMPT,
        tokens_in=result.tokens_in,
        tokens_out=result.tokens_out,
    )
    if not result.tool_calls:
        text = result.text or ""
        citations = final_citations(state.get("citations") or [])
        return Command(
            goto=END,
            update={
                "agent_steps": steps,
                "route": "agent",
                "reply": {
                    "text": text,
                    "suggested_actions": list(state.get("pending_actions") or []),
                    "finish_reason": "length" if result.finish_reason == "length" else "completed",
                    "grounding": "grounded" if citations else "not_applicable",
                    "sources": citations,
                },
            },
        )
    if steps >= ctx.settings.agent_max_steps:
        ctx.record(
            agent=AGENT_NAME,
            step_type="guardrail",
            status="refused",
            error_code="AGENT_MAX_STEPS",
            result_summary=f"limite de {ctx.settings.agent_max_steps} étapes atteinte",
        )
        return Command(goto="fallback", update={"agent_steps": steps})
    assistant = {
        "role": "assistant",
        "content": result.text,
        "tool_calls": [
            {"id": c.id, "type": "function", "function": {"name": c.name, "arguments": c.arguments}}
            for c in result.tool_calls
        ],
    }
    return Command(
        goto="tools", update={"agent_messages": [*messages, assistant], "agent_steps": steps}
    )


def _follow_up_button(outcome: ToolOutcome, caller: CallerContext) -> dict[str, Any] | None:
    """Bouton ajouté par le code quand l'outil ne peut pas aboutir sans une action du candidat."""
    if outcome.error_code == "WRITE_REQUIRES_SCENARIO":
        scenario = WRITE_TOOL_SCENARIO.get(outcome.name)
        return actions.start_scenario(scenario) if scenario else None
    if outcome.error_code == "FORBIDDEN" and caller.user is None:
        return actions.create_account()
    if outcome.ok and outcome.name == "recommend_orientation":
        missing = outcome.result["data"]["missing"]
        if any(m["provide_via"] == "profile" for m in missing):
            return actions.complete_profile()
    return None


async def tools_node(state: AgentState, runtime: Runtime[AgentContext]) -> Command:
    ctx = runtime.context
    messages = list(state.get("agent_messages") or [])
    errors = state.get("tool_errors", 0)
    pending = list(state.get("pending_actions") or [])
    citations = list(state.get("citations") or [])
    for call in messages[-1].get("tool_calls") or []:
        name, raw = call["function"]["name"], call["function"].get("arguments")
        outcome = await execute_tool(name, raw, ctx.caller)
        guard = outcome.error_code in _CALL_ERRORS | {"WRITE_REQUIRES_SCENARIO", "FORBIDDEN"}
        ctx.record(
            agent=AGENT_NAME,
            step_type="guardrail" if guard else "tool_call",
            tool_name=name,
            tool_kind=outcome.kind,
            call_id=call.get("id"),
            status=outcome.status,
            duration_ms=outcome.duration_ms,
            arguments=outcome.arguments if outcome.arguments is not None else {"raw": raw},
            result=outcome.result,
            result_summary=outcome.summary,
            error_code=outcome.error_code,
        )
        if outcome.error_code in _CALL_ERRORS:
            errors += 1
        if outcome.ok:
            citations = merge_citations(citations, collect_citations(outcome.shown_result()))
        button = _follow_up_button(outcome, ctx.caller)
        if button and all(a["id"] != button["id"] for a in pending):
            pending.append(button)
        messages.append(
            {
                "role": "tool",
                "tool_call_id": call.get("id"),
                "name": name,
                "content": outcome.for_llm(),
            }
        )
    update = {
        "agent_messages": messages,
        "tool_errors": errors,
        "pending_actions": pending,
        "citations": citations,
    }
    if errors > MAX_TOOL_ERRORS:
        return Command(goto="fallback", update=update)
    return Command(goto="agent", update=update)


async def fallback_node(state: AgentState, runtime: Runtime[AgentContext]) -> dict[str, Any]:
    """Réponse fixe (jamais générée) quand la boucle ne peut pas conclure sans risque."""
    pending = list(state.get("pending_actions") or [])
    return {
        "route": "fallback",
        "reply": {
            "text": load_prompt("agent_fallback_fr.txt"),
            "suggested_actions": [*pending, actions.contact_human()],
            "finish_reason": "fallback_human",
            "grounding": "not_applicable",
        },
    }


async def action_node(state: AgentState, runtime: Runtime[AgentContext]) -> dict[str, Any]:
    """Bouton sans scénario (contact, compte, annulation…) : réponse fixe, sans LLM."""
    act = state["turn"].get("action") or {}
    type_ = act.get("type", "")
    known = {
        "contact_human",
        "create_account",
        "cancel",
        "complete_profile",
        "view_preregistration",
    }
    name = type_ if type_ in known else "unknown"
    text = load_prompt(f"actions/{name}.txt")
    runtime.context.record(
        agent="router",
        step_type="tool_call",
        tool_name=f"action.{type_}",
        tool_kind="deterministic",
        status="succeeded" if name != "unknown" else "refused",
        arguments={"action_id": act.get("id"), "payload": act.get("payload")},
        result_summary=name,
    )
    suggested = [actions.contact_human()] if name == "unknown" else []
    return {
        "route": "action",
        "reply": {
            "text": text,
            "suggested_actions": suggested,
            "finish_reason": "completed",
            "grounding": "not_applicable",
        },
    }
