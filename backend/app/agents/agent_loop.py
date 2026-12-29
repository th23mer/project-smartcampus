"""Boucle de l'agent unique « conseiller SmartCampus » : LLM ⇄ outils (ADR-07 §3).

- nœud `agent` : envoie la consigne système (versionnée), l'historique, le message et les
  schémas des outils de **lecture** ; si le LLM demande des outils → nœud `tools`, sinon fin ;
- nœud `tools` : exécute chaque appel par `execute_tool` (validation Pydantic, droits, contexte
  injecté), renvoie les résultats au LLM et revient à `agent` ;
- limites : `agent_max_steps` passages et `agent_timeout_s` secondes par tour ; outil inconnu ou
  arguments invalides : **une seule** nouvelle tentative, puis nœud `fallback` (réponse fixe) ;
- un outil d'écriture demandé dans la boucle libre est **refusé** ; le code propose alors le
  bouton du scénario guidé correspondant ;
- appels répétés (SA-63) : un appel identique (même outil, mêmes arguments) n'est jamais rejoué
  dans un tour (`DUPLICATE_CALL`), un même outil est appelé `agent_max_calls_per_tool` fois au
  plus (`TOOL_CALL_LIMIT`). Un appel identique compte comme une erreur d'appel ; un appel
  au-delà de la limite non : les résultats déjà obtenus (comparaison) restent utilisables et
  `agent_max_steps` borne la boucle ;
- un candidat connecté a au plus `agent_candidate_turns_per_day` tours traités par le LLM sur
  24 h ; au-delà, réponse fixe sans appel au LLM (boutons et scénarios restent utilisables) ;
- la boucle libre n'écrit rien et ne lit aucun rendez-vous : une réponse qui annonce une démarche
  enregistrée ou une date de rendez-vous est **inventée**, elle est remplacée par un texte fixe et
  le bouton du scénario guidé (`false_claim`) ;
- réponses avec sources (SA-55, `grounding.py`) : seuls les passages documentaires fiables sont
  transmis au LLM et cités ; si le tour ne s'appuie sur aucune source officielle après une
  recherche sans passage fiable, le texte du LLM est remplacé par une réponse fixe ;
- LLM absent ou en panne : l'erreur `LLM_UNAVAILABLE` / `LLM_TIMEOUT` remonte au répondeur, qui
  applique le secours déterministe existant (503 / 504, SA-5 §3.5).
"""

from __future__ import annotations

import re
from dataclasses import replace
from datetime import UTC, datetime, timedelta
from typing import Any

from langgraph.graph import END
from langgraph.runtime import Runtime
from langgraph.types import Command
from sqlalchemy import distinct, func, select

from app.agents import actions
from app.agents.citations import collect_citations, final_citations, merge_citations
from app.agents.conversation_context import build_conversation_context
from app.agents.documentary import RESPONSE_FORMAT, DocumentContext, parse_answer
from app.agents.grounding import (
    DOCUMENT_TOOL,
    Reliability,
    asks_candidate,
    decide_grounding,
    filter_reliable,
    merge_reliability,
    no_source_reply,
)
from app.agents.llm import LLMResult, chat_with_tools
from app.agents.prompts import load_prompt, render_prompt
from app.agents.routing import normalize
from app.agents.state import AgentContext, AgentState
from app.agents.tools_registry import (
    WRITE_TOOL_SCENARIO,
    CallerContext,
    ToolOutcome,
    call_signature,
    current_availability,
    execute_tool,
    llm_tools,
    refused,
)
from app.core.errors import AppError, ErrorCode
from app.models import AgentActionLog

AGENT_NAME = "smartcampus_advisor"
AGENT_PROMPT = "agent_tools_fr.txt"
#: Erreurs d'appel (outil inconnu ou désactivé, arguments invalides) tolérées avant la réponse
#: de secours.
MAX_TOOL_ERRORS = 1
_CALL_ERRORS = {
    "UNKNOWN_TOOL",
    "TOOL_DISABLED",
    "TOOL_UNAVAILABLE",
    "INVALID_ARGUMENTS",
    "DUPLICATE_CALL",
}
#: Refus de la garde (journalisés en `guardrail`, pas en `tool_call`).
_GUARD_ERRORS = _CALL_ERRORS | {
    "TOOL_CALL_LIMIT",
    "WRITE_REQUIRES_SCENARIO",
    "CONFIRMATION_REQUIRED",
    "FORBIDDEN",
    "RATE_LIMITED",
}
RATE_LIMITED_PROMPT = "agent_rate_limited_fr.txt"
NOTHING_SAVED_PROMPT = "agent_nothing_saved_fr.txt"

_DONE = (
    r"(est|sont|a ete|ont ete) (bien |maintenant |desormais )?(confirme|reserve|enregistre)e?s?\b"
)
_MEETING = r"\b(rendez-? ?vous|rdv|entretien|creneau|reservation)\b"
_MONTHS = r"(janvier|fevrier|mars|avril|mai|juin|juillet|aout|septembre|octobre|novembre|decembre)"
#: Démarche annoncée comme faite, ou date de rendez-vous (texte normalisé) → scénario à proposer.
_FALSE_CLAIMS: tuple[tuple[str, re.Pattern[str]], ...] = (
    (
        "appointment",
        re.compile(
            rf"{_MEETING}[^.!?]{{0,40}}\b{_DONE}"
            rf"|{_MEETING}[^.!?]{{0,60}}"
            rf"\b(\d{{1,2}} {_MONTHS}|\d{{1,2}} ?h(\d{{2}})?\b|\d{{1,2}}:\d{{2}})"
            rf"|\bj'ai (bien )?(reserve|confirme|fixe|planifie)\b[^.!?]{{0,40}}{_MEETING}"
        ),
    ),
    (
        "preregistration",
        re.compile(
            rf"\b(preinscription|inscription|candidature)\b[^.!?]{{0,40}}\b{_DONE}"
            r"|\bj'ai (bien )?(enregistre|confirme)\b[^.!?]{0,40}\b(pre)?inscription\b"
        ),
    ),
)


def _initial_messages(state: AgentState, ctx: AgentContext) -> list[dict[str, Any]]:
    turns = build_conversation_context(
        ctx.history,
        state["turn"].get("text", ""),
        max_history_messages=ctx.settings.memory_context_messages,
    )
    addendum = render_prompt(AGENT_PROMPT, {"today": ctx.caller.today.isoformat()})
    turns[0] = {"role": "system", "content": f"{turns[0]['content']}\n\n{addendum}"}
    return turns


def false_claim(text: str) -> str | None:
    """Scénario à proposer si le LLM annonce une démarche qu'il n'a pas pu faire, sinon `None`."""
    norm = normalize(text)
    return next((code for code, pattern in _FALSE_CLAIMS if pattern.search(norm)), None)


async def candidate_turns_today(caller: CallerContext) -> int:
    """Tours d'un candidat traités par le LLM sur 24 h glissantes (journal de l'agent)."""
    if caller.user is None:
        return 0
    since = datetime.now(UTC) - timedelta(hours=24)
    return (
        await caller.session.scalar(
            select(func.count(distinct(AgentActionLog.message_id))).where(
                AgentActionLog.actor_user_id == caller.user.id,
                AgentActionLog.agent == AGENT_NAME,
                AgentActionLog.step_type == "llm_call",
                AgentActionLog.occurred_at >= since,
            )
        )
        or 0
    )


def _rate_limited(ctx: AgentContext, limit: int) -> Command:
    """Réponse fixe, sans LLM : limite de tours atteinte (SA-63)."""
    ctx.record(
        agent=AGENT_NAME,
        step_type="guardrail",
        status="refused",
        error_code="RATE_LIMITED",
        result_summary=f"limite de {limit} tours par 24 h atteinte",
    )
    return Command(
        goto=END,
        update={
            "route": "fallback",
            "reply": {
                "text": render_prompt(RATE_LIMITED_PROMPT, {"limit": limit}),
                "suggested_actions": [actions.contact_human()],
                "finish_reason": "fallback_human",
                "grounding": "not_applicable",
            },
        },
    )


def _no_source(state: AgentState, ctx: AgentContext, steps: int) -> Command:
    """Réponse fixe à la place du texte du LLM : aucune source officielle fiable (SA-55)."""
    ctx.record(
        agent=AGENT_NAME,
        step_type="guardrail",
        status="refused",
        error_code="NO_OFFICIAL_SOURCE",
        result_summary="aucun passage fiable ni autre source officielle",
    )
    reply = no_source_reply()
    # Les boutons déjà proposés par le code restent, sans doublon.
    known = {a["id"] for a in reply["suggested_actions"]}
    pending = [a for a in state.get("pending_actions") or [] if a["id"] not in known]
    reply["suggested_actions"] = [*pending, *reply["suggested_actions"]]
    return Command(goto=END, update={"agent_steps": steps, "route": "agent", "reply": reply})


def _question_to_candidate(
    state: AgentState, documents: DocumentContext, search: Reliability | None, text: str
) -> str | None:
    """Question du LLM à garder à la place d'une abstention documentaire (SA-55).

    Seulement si un outil attend une précision du candidat, ou si les passages trouvés ont tous
    été écartés pour un montant (la formation ou l'année manque alors pour `get_fees`).
    """
    withheld = search is not None and search.withheld and not documents.passages
    if not (state.get("awaiting_candidate") or withheld):
        return None
    answer = parse_answer(text)
    if answer is not None:
        # Une réponse qui cite des passages n'est pas une question : `resolve` la contrôle.
        return None if answer.chunk_ids else answer.answer
    return text.strip() or None if "{" not in text else None


async def _call_llm(
    ctx: AgentContext,
    messages: list[dict[str, Any]],
    *,
    tools: list[dict[str, Any]] | None = None,
    response_format: dict[str, Any] | None = None,
) -> LLMResult:
    """Un appel au LLM dans le temps restant du tour, journalisé même en cas d'échec."""
    try:
        result = await chat_with_tools(
            ctx.settings,
            messages,
            ctx.http,
            tools=tools,
            response_format=response_format,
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
    return result


async def _format_answer(
    ctx: AgentContext, messages: list[dict[str, Any]], text: str
) -> LLMResult | None:
    """Une seule remise en forme JSON, sans outil ; `None` si elle échoue."""
    request = [
        *messages,
        {"role": "assistant", "content": text},
        {"role": "user", "content": load_prompt("documentary_format_fr.txt")},
    ]
    try:
        result = await _call_llm(ctx, request, response_format=RESPONSE_FORMAT)
    except AppError:
        return None
    return result if parse_answer(result.text or "") is not None else None


async def agent_node(state: AgentState, runtime: Runtime[AgentContext]) -> Command:
    ctx = runtime.context
    first = not state.get("agent_messages")
    if first and ctx.caller.user is not None:
        limit = ctx.settings.agent_candidate_turns_per_day
        if await candidate_turns_today(ctx.caller) >= limit:
            return _rate_limited(ctx, limit)
    messages = list(state.get("agent_messages") or []) or _initial_messages(state, ctx)
    steps = state.get("agent_steps", 0) + 1
    tools = llm_tools(await current_availability(ctx.caller.session, ctx.caller.settings))
    documents = DocumentContext.from_messages(messages)
    if documents is not None:
        # Enrichir uniquement la requête courante, sans accumuler la consigne dans l'état.
        system = messages[0]["content"] + "\n\n" + load_prompt("documentary_answer_fr.txt")
        request_messages = [{**messages[0], "content": system}, *messages[1:]]
    else:
        request_messages = messages
    # Pas de `response_format` tant que des outils sont proposés : llama-server interdirait alors
    # tout nouvel appel d'outil (get_fees après une recherche). Le JSON est contrôlé par le code.
    result = await _call_llm(ctx, request_messages, tools=tools)
    if not result.tool_calls:
        text = result.text or ""
        citations = state.get("citations") or []
        grounded = bool(citations)
        bilan = state.get("document_search")
        search = Reliability(**bilan) if bilan else None
        question = None
        if documents is not None:
            if documents.needs_format(text, citations):
                formatted = await _format_answer(ctx, request_messages, text)
                if formatted is not None:
                    result, text = formatted, formatted.text or ""
            question = _question_to_candidate(state, documents, search, text)
            text, citations, grounded = documents.resolve(text, citations)
            if question and not citations:
                text = question
            else:
                question = None
        if scenario := false_claim(text):
            ctx.record(
                agent=AGENT_NAME,
                step_type="guardrail",
                status="refused",
                error_code="FALSE_CLAIM",
                result_summary=f"démarche annoncée sans être faite → {scenario}",
            )
            return Command(
                goto=END,
                update={
                    "agent_steps": steps,
                    "route": "agent",
                    "reply": {
                        "text": load_prompt(NOTHING_SAVED_PROMPT),
                        "suggested_actions": [actions.start_scenario(scenario)],
                        "finish_reason": "completed",
                        "grounding": "not_applicable",
                    },
                },
            )
        citations = final_citations(citations)
        grounding = (
            "not_applicable"
            if question
            else decide_grounding(citations=citations, document_search=search, sufficient=grounded)
        )
        if grounding == "no_official_source":
            if not state.get("citations"):
                return _no_source(state, ctx, steps)
            # Réponse refusée (référence inventée), mais un autre outil a trouvé une source.
            grounding = "not_applicable"
        return Command(
            goto=END,
            update={
                "agent_steps": steps,
                "route": "agent",
                "reply": {
                    "text": text,
                    "suggested_actions": list(state.get("pending_actions") or []),
                    "finish_reason": "length" if result.finish_reason == "length" else "completed",
                    "grounding": grounding,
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


async def _guarded_call(name: str, raw: Any, seen: list[str], ctx: AgentContext) -> ToolOutcome:
    """Refuse un appel répété ou au-delà de la limite par outil, sinon l'exécute (SA-63)."""
    signature = call_signature(name, raw)
    if signature in seen:
        return refused(
            name,
            "DUPLICATE_CALL",
            "Appel identique déjà fait dans ce tour : réutilisez son résultat.",
        )
    limit = ctx.settings.agent_max_calls_per_tool
    if sum(s.split(":", 1)[0] == name for s in seen) >= limit:
        return refused(
            name,
            "TOOL_CALL_LIMIT",
            f"Cet outil a déjà été appelé {limit} fois dans ce tour.",
            {"limit": limit},
        )
    seen.append(signature)
    return await execute_tool(name, raw, ctx.caller)


async def tools_node(state: AgentState, runtime: Runtime[AgentContext]) -> Command:
    ctx = runtime.context
    messages = list(state.get("agent_messages") or [])
    errors = state.get("tool_errors", 0)
    pending = list(state.get("pending_actions") or [])
    citations = list(state.get("citations") or [])
    seen = list(state.get("tool_calls") or [])
    search = state.get("document_search")
    awaiting = bool(state.get("awaiting_candidate"))
    for call in messages[-1].get("tool_calls") or []:
        name, raw = call["function"]["name"], call["function"].get("arguments")
        outcome = await _guarded_call(name, raw, seen, ctx)
        if name == DOCUMENT_TOOL and outcome.ok:
            threshold = ctx.settings.rag_min_similarity
            result, reliability = filter_reliable(outcome.result, threshold)
            outcome = replace(outcome, result=result, summary=reliability.summary(threshold))
            search = merge_reliability(search, reliability)
        awaiting = awaiting or asks_candidate(outcome)
        guard = outcome.error_code in _GUARD_ERRORS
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
        if outcome.ok and name != "search_documents":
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
        "tool_calls": seen,
        "tool_errors": errors,
        "pending_actions": pending,
        "citations": citations,
        "document_search": search,
        "awaiting_candidate": awaiting,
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
