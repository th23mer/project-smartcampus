"""État du graphe de l'agent (ADR-07) et contexte d'exécution d'un tour.

- `AgentState` : état **persisté** par le checkpointer LangGraph (`thread_id` = conversation).
  Il ne contient que des valeurs JSON (dict, list, str, int, None).
- `AgentContext` : contexte **non persisté** d'un tour (session SQL, appelant, historique,
  client HTTP du LLM, journal des étapes), passé par `graph.ainvoke(..., context=...)` et lu
  par les nœuds via `runtime.context`.
"""

from __future__ import annotations

import time
import uuid
from dataclasses import dataclass, field
from datetime import UTC, datetime
from typing import Any, Literal, TypedDict

import httpx

from app.agents.tools_registry import CallerContext
from app.core.config import Settings

Route = Literal["action", "scenario_code", "scenario_llm", "intent", "agent", "fallback"]


class TurnInput(TypedDict, total=False):
    """Entrée d'un tour : texte libre ou clic sur un bouton (action vérifiée par l'API)."""

    kind: Literal["text", "action"]
    text: str
    #: Action enregistrée dans le dernier message assistant : {id, type, label, payload, ...}.
    action: dict[str, Any] | None


class AgentReply(TypedDict, total=False):
    """Réponse produite par un nœud (texte fixe, généré, ou question de scénario)."""

    text: str
    suggested_actions: list[dict[str, Any]]
    finish_reason: str
    grounding: str | None
    #: Cartes sources officielles (`app/agents/citations.py`).
    sources: list[dict[str, Any]]


class AgentState(TypedDict, total=False):
    turn: TurnInput
    #: Chemin suivi pour produire la réponse (colonne `message.route`).
    route: Route | None
    #: Scénario en cours (code) et valeurs déjà collectées.
    scenario: str | None
    scenario_data: dict[str, Any]
    #: Remarque ajoutée devant la prochaine question (réponse non comprise, etc.).
    notice: str | None
    #: Confirmation explicite obtenue dans le scénario en cours (SA-63) :
    #: {scenario, values_hash, given_at}. Effacée à la fin du scénario.
    confirmation: dict[str, Any] | None
    reply: AgentReply | None
    #: Boucle de l'agent (remise à zéro à chaque tour).
    agent_messages: list[dict[str, Any]]
    agent_steps: int
    tool_errors: int
    #: Appels d'outils du tour (SA-63) : empreintes `nom + arguments` déjà exécutées.
    tool_calls: list[str]
    #: Boutons proposés par le code en plus de la réponse de l'agent (ex. démarrer un scénario).
    pending_actions: list[dict[str, Any]]
    #: Cartes sources relevées dans les résultats des outils du tour.
    citations: list[dict[str, Any]]
    #: Bilan des recherches documentaires du tour (`grounding.Reliability`) ; None : aucune (SA-55).
    document_search: dict[str, Any] | None
    #: Un outil attend une précision du candidat : la réponse est une question (SA-55).
    awaiting_candidate: bool


def fresh_turn_state(turn: TurnInput) -> AgentState:
    """Entrée d'un nouveau tour (aucun scénario en attente) : on repart de `START`."""
    return {
        "turn": turn,
        "route": None,
        "scenario": None,
        "notice": None,
        "confirmation": None,
        "reply": None,
        "agent_messages": [],
        "agent_steps": 0,
        "tool_errors": 0,
        "tool_calls": [],
        "pending_actions": [],
        "citations": [],
        "document_search": None,
        "awaiting_candidate": False,
    }


@dataclass
class StepRecord:
    """Une étape journalisée dans `agent_action_log` à la fin du tour."""

    agent: str
    step_type: str
    status: str
    duration_ms: int = 0
    tool_name: str | None = None
    tool_kind: str | None = None
    call_id: str | None = None
    arguments: dict[str, Any] | None = None
    result: Any = None
    result_summary: str | None = None
    error_code: str | None = None
    model_name: str | None = None
    prompt_version: str | None = None
    tokens_in: int | None = None
    tokens_out: int | None = None
    #: Heure réelle de l'étape : toutes les lignes d'un tour sont écrites dans la même transaction,
    #: le `now()` de PostgreSQL leur donnerait la même heure.
    occurred_at: datetime = field(default_factory=lambda: datetime.now(UTC))


@dataclass
class AgentContext:
    """Contexte d'un tour, injecté par le code (jamais vu ni produit par le LLM)."""

    caller: CallerContext
    #: Mémoire de travail : N derniers messages {role, content} avant le message courant.
    history: list[dict[str, str]]
    http: httpx.AsyncClient
    user_message_id: uuid.UUID | None = None
    started: float = field(default_factory=time.monotonic)
    steps: list[StepRecord] = field(default_factory=list)

    @property
    def settings(self) -> Settings:
        return self.caller.settings

    def remaining_s(self) -> float:
        """Temps restant pour la boucle de l'agent (`agent_timeout_s`)."""
        return self.settings.agent_timeout_s - (time.monotonic() - self.started)

    def record(self, **fields: Any) -> StepRecord:
        step = StepRecord(**fields)
        self.steps.append(step)
        return step
