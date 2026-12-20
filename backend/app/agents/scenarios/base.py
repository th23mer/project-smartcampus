"""Déclaration commune des scénarios guidés et construction de leur sous-graphe (ADR-07).

Un scénario est une suite d'**étapes** connues. Chaque étape déclare :

- sa question : fichier versionné `prompts/scenarios/<scénario>/<étape>.txt` (champs `{nom}`
  remplis par le code avec les valeurs déjà collectées) ;
- ses choix (`choices`) : boutons proposés, calculés par le code (catalogue, années…) ;
- un `parse_text` **déterministe** pour une réponse écrite (choix, oui/non, nombre, année) ;
- l'extraction par le LLM (`llm_extraction`) quand le texte est libre et ambigu : le LLM ne fait
  que **choisir une valeur parmi les choix** (schéma JSON avec `enum`), jamais décider.

Étape de confirmation (`confirm=True`, SA-63) : seuls le bouton « oui » ou un « oui » écrit sans
ambiguïté (`parse_explicit_yes_no`) confirment ; le LLM n'est **jamais** consulté et toute autre
réponse fait reposer la question. Un « oui » produit une `Confirmation` (scénario, empreinte des
valeurs récapitulées, heure), transmise à `finish` : sans elle, `execute_tool` refuse l'écriture.

Étape avec service (`apply`, SA-79) : une réponse valide est aussitôt transmise au code métier, qui
peut terminer le scénario ou **reposer l'étape** avec la question suivante (test à N questions).

Chaque étape est un nœud LangGraph qui pose sa question par `interrupt()` ; le message suivant de
l'utilisateur reprend le graphe par `Command(resume=...)`. La réponse est analysée, journalisée,
puis le nœud passe à l'étape suivante (ou repose la question avec une remarque).
"""

from __future__ import annotations

import re
from collections.abc import Awaitable, Callable
from dataclasses import dataclass, field
from datetime import UTC, datetime
from typing import Any, Literal

from langgraph.graph import END, START, StateGraph
from langgraph.graph.state import CompiledStateGraph
from langgraph.runtime import Runtime
from langgraph.types import Command, interrupt

from app.agents import actions
from app.agents.llm import chat_completion_target, chat_with_tools, json_object
from app.agents.prompts import load_prompt, render_prompt
from app.agents.routing import normalize
from app.agents.state import AgentContext, AgentReply, AgentState, TurnInput
from app.agents.tools_registry import Confirmation, values_hash
from app.core.errors import AppError, ErrorCode

# --- Choix et analyse déterministe --------------------------------------------------------------


@dataclass(frozen=True)
class Choice:
    """Une valeur possible d'une étape (bouton) ; `aliases` = autres écritures acceptées."""

    value: str
    label: str
    aliases: tuple[str, ...] = ()


@dataclass(frozen=True)
class Parsed:
    status: Literal["ok", "ambiguous", "unavailable", "cancel", "gone"]
    value: str | None = None
    label: str | None = None

    @classmethod
    def of(cls, choice: Choice) -> Parsed:
        return cls("ok", choice.value, choice.label)


AMBIGUOUS = Parsed("ambiguous")
#: Réponse libre que seul le LLM peut interpréter, alors qu'il est absent ou en panne.
UNAVAILABLE = Parsed("unavailable")
#: Bouton proposé plus tôt, mais retiré depuis (ex. créneau pris par un autre candidat).
GONE = Parsed("gone")
_CANCEL = re.compile(
    r"^(annuler|annule|annulez|stop|arrete|arreter|laisse tomber|abandon\w*|cancel"
    r"|khalli|5alli|barra|ma nhebch)\b"
)


#: Étape qui se met en pause : le message **entier** doit le demander (une réponse libre peut
#: commencer par « arrêter »).
_PAUSE = re.compile(
    r"^(annuler|annule|annulez|stop|arrete|arreter|laisse tomber|abandonner|cancel|khalli|5alli"
    r"|pause|(?:mettre |mets )?en pause|plus tard|je continue plus tard)( svp| stp| merci)?$"
)


def parse_choice(text: str, choices: list[Choice]) -> Parsed:
    """Correspondance exacte (libellé, valeur, alias), puis inclusion **unique**."""
    norm = normalize(text)
    if not norm:
        return AMBIGUOUS
    keys = {c: [normalize(k) for k in (c.label, c.value, *c.aliases)] for c in choices}
    exact = [c for c, ks in keys.items() if norm in ks]
    if len(exact) == 1:
        return Parsed.of(exact[0])
    if len(norm) < 3:
        return AMBIGUOUS
    partial = [
        c
        for c, ks in keys.items()
        if any((len(k) >= 3 and re.search(rf"\b{re.escape(k)}\b", norm)) or norm in k for k in ks)
    ]
    return Parsed.of(partial[0]) if len(partial) == 1 else AMBIGUOUS


_YES = re.compile(
    r"\b(oui|ouais|yes|ok|okay|d'accord|daccord|je confirme|confirme|bien sur|volontiers"
    r"|j'accepte|accepte|ey+|eyh|aye|ayh|na3am|naam|behi|bahi|mrigel|c'est bon|ca marche)\b"
)
_NO = re.compile(r"\b(non|no|nope|pas du tout|jamais|je refuse|refuse|la+|le+|lala|mouch|nn)\b")


def parse_yes_no(text: str, choices: list[Choice]) -> Parsed:
    norm = normalize(text)
    yes, no = bool(_YES.search(norm)), bool(_NO.search(norm))
    if yes == no:
        return parse_choice(text, choices)
    wanted = "yes" if yes else "no"
    match = [c for c in choices if c.value == wanted]
    return Parsed.of(match[0]) if match else AMBIGUOUS


#: Réponses écrites qui valent confirmation **à elles seules** (étape `confirm=True`, SA-63).
_EXPLICIT_YES = (
    r"oui|ouais|yes|ok|okay|d'accord|daccord|je confirme|confirme|je confirme oui|j'accepte"
    r"|c'est bon|na3am|naam|ey+|eyh|behi|bahi|mrigel"
)
_EXPLICIT_NO = r"non|no|nope|je refuse|refuse|je ne confirme pas|la+|lala|mouch|nn"
_POLITE = r"merci|svp|stp|s'il vous plait|s'il te plait|bien sur"


def _only(words: str) -> re.Pattern[str]:
    return re.compile(rf"^(?:{words})(?: (?:{words}|{_POLITE}))*$")


_ONLY_YES, _ONLY_NO = _only(_EXPLICIT_YES), _only(_EXPLICIT_NO)


def parse_explicit_yes_no(text: str, choices: list[Choice]) -> Parsed:
    """Oui / non **sans ambiguïté** : la réponse entière doit l'être (« oui », « oui je
    confirme », « non merci »). « oui mais change l'année » reste ambigu : question reposée."""
    norm = re.sub(r"[.!?,;:]+", " ", normalize(text))
    norm = re.sub(r"\s+", " ", norm).strip()
    wanted = "yes" if _ONLY_YES.match(norm) else "no" if _ONLY_NO.match(norm) else None
    match = [c for c in choices if c.value == wanted]
    return Parsed.of(match[0]) if match else AMBIGUOUS


_ORDINALS = {
    "1": r"premiere|premier|1re|1ere|1er|loula|oula|first",
    "2": r"deuxieme|seconde|second|2e|2eme|thenya|thanya",
    "3": r"troisieme|3e|3eme|theltha|thalta",
    "4": r"quatrieme|4e|4eme",
    "5": r"cinquieme|5e|5eme",
}


def parse_level(text: str, choices: list[Choice]) -> Parsed:
    """Année d'entrée : chiffre seul ou ordinal (« 2e année », « loula »)."""
    norm = normalize(text)
    found = {n for n, pattern in _ORDINALS.items() if re.search(rf"\b({pattern})\b", norm)}
    found |= set(re.findall(r"\b([1-5])\b", norm))
    if len(found) == 1:
        level = found.pop()
        match = [c for c in choices if c.value == level]
        if match:
            return Parsed.of(match[0])
    return parse_choice(text, choices)


def parse_academic_year(text: str, choices: list[Choice]) -> Parsed:
    """« 2026-2027 », « 2026/2027 » ou « 2026 » (année de début)."""
    norm = normalize(text)
    full = re.search(r"\b(20\d\d)\s*[-/ ]\s*(20\d\d)\b", norm)
    if full:
        wanted = [c for c in choices if c.value == f"{full.group(1)}-{full.group(2)}"]
        return Parsed.of(wanted[0]) if wanted else AMBIGUOUS
    starts = set(re.findall(r"\b(20\d\d)\b", norm))
    if len(starts) == 1:
        start = starts.pop()
        wanted = [c for c in choices if c.value.startswith(f"{start}-")]
        if len(wanted) == 1:
            return Parsed.of(wanted[0])
    return parse_choice(text, choices)


def yes_no_choices() -> list[Choice]:
    return [
        Choice("yes", load_prompt("actions/yes_label.txt")),
        Choice("no", load_prompt("actions/no_label.txt")),
    ]


# --- Déclaration ---------------------------------------------------------------------------------

ChoicesFn = Callable[[AgentContext, dict[str, Any]], Awaitable[list[Choice]]]
TextParser = Callable[[str, list[Choice]], Parsed]


async def _no_choices(ctx: AgentContext, data: dict[str, Any]) -> list[Choice]:
    return []


def _never(data: dict[str, Any]) -> bool:
    return False


@dataclass(frozen=True)
class Applied:
    """Suite donnée par `Step.apply` à une réponse valide."""

    #: Réponse finale : le scénario s'arrête là.
    reply: AgentReply | None = None
    #: Vrai : la même étape est reposée (question suivante).
    repeat: bool = False
    #: Remarque placée devant la question suivante.
    notice: str | None = None


#: Reçoit la réponse analysée et la `Confirmation` (étape `confirm=True` seulement) ; peut modifier
#: `data`, persisté dans l'état du scénario.
ApplyFn = Callable[
    [AgentContext, dict[str, Any], Parsed, "Confirmation | None"], Awaitable[Applied]
]


@dataclass(frozen=True)
class Step:
    """Une étape : une question, des choix, une analyse déterministe (voir module)."""

    code: str
    choices: ChoicesFn = _no_choices
    parse_text: TextParser = parse_choice
    #: Bouton « oui » marqué `requires_confirmation` (confirmation explicite avant écriture).
    confirm: bool = False
    #: Valeur → prompt de fin : la réponse termine le scénario (ex. consentement refusé).
    stop_on: dict[str, str] = field(default_factory=dict)
    #: Valeur de `stop_on` → scénario proposé par un bouton (ex. passer le test d'abord).
    stop_start: dict[str, str] = field(default_factory=dict)
    llm_extraction: bool = True
    #: Vrai (selon `data`) : réponse libre, sans choix ; le texte est transmis tel quel à `apply`.
    free_text: Callable[[dict[str, Any]], bool] = _never
    #: Appel du service dès qu'une réponse est valide (voir `Applied`).
    apply: ApplyFn | None = None
    #: Nom du prompt d'arrêt, si quitter l'étape garde la progression (« mettre en pause ») ; le
    #: bouton prend le libellé `<nom>_label.txt` et la réponse propose de reprendre.
    pause: str | None = None
    #: Faux : la réponse n'est copiée ni dans l'état du scénario, ni dans le journal des actions.
    keep_value: bool = True


StartFn = Callable[[AgentContext, dict[str, Any]], Awaitable[AgentReply | None]]
#: Fin du scénario : reçoit la `Confirmation` obtenue à l'étape `confirm=True` (None sinon).
FinishFn = Callable[[AgentContext, dict[str, Any], Confirmation | None], Awaitable[AgentReply]]


@dataclass(frozen=True)
class Scenario:
    code: str
    steps: tuple[Step, ...]
    #: Faux : scénario déclaré (squelette) ; il répond « bientôt disponible » + contact humain.
    available: bool = True
    #: Vérifications avant la première question (compte, profil…) ; une réponse → fin.
    on_start: StartFn | None = None
    #: Fin du scénario : appel du service métier (après confirmation explicite).
    finish: FinishFn | None = None
    #: Propriétaires de la logique métier (documentation).
    owners: str = ""

    def prompt(self, name: str) -> str:
        return f"scenarios/{self.code}/{name}.txt"


def reply(
    text: str, suggested: list[dict[str, Any]] | None = None, finish_reason: str = "completed"
) -> AgentReply:
    return {
        "text": text,
        "suggested_actions": suggested or [],
        "finish_reason": finish_reason,
        "grounding": "not_applicable",
    }


# --- Extraction par le LLM (réponse libre ambiguë) ----------------------------------------------


async def extract_choice(
    ctx: AgentContext,
    scenario: Scenario,
    step: Step,
    question: str,
    text: str,
    choices: list[Choice],
) -> Parsed | None:
    """Demande au LLM de **choisir** une valeur parmi `choices` (ou `null`).

    Renvoie `None` si le LLM n'est pas configuré ou en panne (le code le dit, puis repose la
    question).
    """
    settings = ctx.settings
    if chat_completion_target(settings) is None:
        return None
    values = [c.value for c in choices]
    schema = {
        "type": "object",
        "properties": {"value": {"enum": [*values, None]}},
        "required": ["value"],
        "additionalProperties": False,
    }
    messages = [
        {"role": "system", "content": load_prompt("scenarios/extraction_system_fr.txt")},
        {
            "role": "user",
            "content": render_prompt(
                "scenarios/extraction_user_fr.txt",
                {
                    "question": question,
                    "options": "\n".join(f"- {c.value} : {c.label}" for c in choices),
                    "answer": text,
                },
            ),
        },
    ]
    name = f"{scenario.code}.{step.code}"
    try:
        result = await chat_with_tools(
            settings,
            messages,
            ctx.http,
            timeout_s=max(ctx.remaining_s(), 0.1),
            response_format={
                "type": "json_schema",
                "json_schema": {"name": "extraction", "schema": schema},
            },
        )
    except AppError as exc:
        ctx.record(
            agent="scenario_extractor",
            step_type="llm_call",
            status="timeout" if exc.code == ErrorCode.LLM_TIMEOUT else "failed",
            tool_name=name,
            error_code=str(exc.code),
            model_name=settings.llm_model,
        )
        return None
    data = json_object(result.text or "") or {}
    value = data.get("value")
    match = [c for c in choices if c.value == value]
    ctx.record(
        agent="scenario_extractor",
        step_type="llm_call",
        status="succeeded",
        tool_name=name,
        duration_ms=result.latency_ms,
        result={"value": value},
        result_summary="valeur extraite" if match else "aucune valeur sûre",
        model_name=result.model,
        prompt_version="extraction_system_fr",
        tokens_in=result.tokens_in,
        tokens_out=result.tokens_out,
    )
    return Parsed.of(match[0]) if match else AMBIGUOUS


# --- Sous-graphe ---------------------------------------------------------------------------------


def _question(
    scenario: Scenario, step: Step, choices: list[Choice], data: dict[str, Any], notice: str | None
) -> AgentReply:
    text = render_prompt(scenario.prompt(step.code), data)
    if notice:
        text = f"{notice}\n\n{text}"
    buttons = [
        actions.action(
            f"{step.code}-{i}",
            "choose",
            c.label,
            {"scenario": scenario.code, "step": step.code, "value": c.value},
            requires_confirmation=step.confirm and c.value == "yes",
        )
        for i, c in enumerate(choices, start=1)
    ]
    leave = actions.cancel()
    if step.pause:
        leave["label"] = load_prompt(scenario.prompt(f"{step.pause}_label"))
    return reply(text, [*buttons, leave], "clarification_requested")


async def _interpret(
    ctx: AgentContext,
    scenario: Scenario,
    step: Step,
    question: str,
    answer: TurnInput,
    choices: list[Choice],
    data: dict[str, Any],
) -> tuple[Parsed, str]:
    """Analyse la réponse : bouton → code ; texte → code, puis LLM si ambigu."""
    if answer.get("kind") == "action":
        act = answer.get("action") or {}
        payload = act.get("payload") or {}
        if act.get("type") == "cancel":
            return Parsed("cancel"), "action"
        if act.get("type") == "choose" and payload.get("step") == step.code:
            match = [c for c in choices if c.value == payload.get("value")]
            if match:
                return Parsed.of(match[0]), "action"
            return GONE, "action"
        return AMBIGUOUS, "action"
    text = answer.get("text", "")
    if (_PAUSE if step.pause else _CANCEL).search(normalize(text).rstrip(" .!")):
        return Parsed("cancel"), "scenario_code"
    if step.free_text(data):
        return Parsed("ok", text.strip()), "scenario_code"
    if step.confirm:  # SA-63 : confirmation explicite, jamais interprétée par le LLM
        return parse_explicit_yes_no(text, choices), "scenario_code"
    parsed = step.parse_text(text, choices)
    if parsed.status != "ambiguous" or not step.llm_extraction:
        return parsed, "scenario_code"
    extracted = await extract_choice(ctx, scenario, step, question, text, choices)
    if extracted is None:
        return UNAVAILABLE, "scenario_code"
    return extracted, "scenario_llm"


def _end(update: dict[str, Any]) -> Command:
    return Command(
        goto=END, update={"scenario": None, "notice": None, "confirmation": None, **update}
    )


def _next_node(scenario: Scenario, index: int) -> str:
    """Étape suivante, puis `finish` ; sans `finish`, la dernière étape conclut par `apply`."""
    if index + 1 < len(scenario.steps):
        return scenario.steps[index + 1].code
    return "finish" if scenario.finish else END


def _step_node(scenario: Scenario, index: int) -> Callable[..., Awaitable[Command]]:
    step = scenario.steps[index]
    next_node = _next_node(scenario, index)

    async def node(state: AgentState, runtime: Runtime[AgentContext]) -> Command:
        ctx = runtime.context
        data = dict(state.get("scenario_data") or {})
        choices = await step.choices(ctx, data)
        if not choices and not step.free_text(data):  # rien à proposer : fin claire
            text = render_prompt(scenario.prompt(f"{step.code}_empty"), data)
            return _end({"reply": reply(text, [actions.contact_human()], "fallback_human")})

        question = _question(scenario, step, choices, data, state.get("notice"))
        # Pause : la question part au candidat ; la réponse revient par Command(resume=...).
        answer: TurnInput = interrupt({**question, "route": state.get("route")})

        parsed, route = await _interpret(
            ctx, scenario, step, question["text"], answer, choices, data
        )
        ctx.record(
            agent=f"scenario:{scenario.code}",
            step_type="tool_call",
            tool_name=f"scenario.{scenario.code}.{step.code}",
            tool_kind="deterministic" if route != "scenario_llm" else "ai",
            status="succeeded" if parsed.status in ("ok", "cancel") else "refused",
            arguments={"answer_kind": answer.get("kind")},
            result={"status": parsed.status, "value": parsed.value if step.keep_value else None},
            result_summary=f"{step.code} : {parsed.status}",
        )
        if parsed.status == "cancel":
            if step.pause:
                text = render_prompt(scenario.prompt(step.pause), data)
                resume = [actions.start_scenario(scenario.code)]
                return _end({"route": route, "reply": reply(text, resume)})
            text = load_prompt("scenarios/cancelled.txt")
            return _end({"route": route, "reply": reply(text)})
        if parsed.status != "ok":
            notices = {"unavailable": "llm_unavailable", "gone": "choice_gone"}
            notice = load_prompt(f"scenarios/{notices.get(parsed.status, 'not_understood')}.txt")
            return Command(
                goto=step.code, update={"route": route, "notice": notice, "scenario_data": data}
            )
        if step.keep_value:
            data[step.code] = parsed.value
            data[f"{step.code}_label"] = parsed.label
        if parsed.value in step.stop_on:
            text = render_prompt(scenario.prompt(step.stop_on[parsed.value]), data)
            other = step.stop_start.get(parsed.value)
            suggested = [actions.start_scenario(other)] if other else []
            return _end({"route": route, "scenario_data": data, "reply": reply(text, suggested)})
        update: dict[str, Any] = {"route": route, "scenario_data": data, "notice": None}
        if step.confirm and parsed.value == "yes":
            update["confirmation"] = {
                "scenario": scenario.code,
                "values_hash": values_hash(data),
                "given_at": datetime.now(UTC).isoformat(),
            }
            ctx.record(
                agent=f"scenario:{scenario.code}",
                step_type="guardrail",
                status="succeeded",
                tool_name="confirmation",
                tool_kind="deterministic",
                arguments={"answer_kind": answer.get("kind")},
                result_summary=f"confirmation explicite ({scenario.code})",
            )
        if step.apply is not None:
            given = _confirmation(update, scenario) if step.confirm else None
            applied = await step.apply(ctx, data, parsed, given)
            if applied.reply is not None:
                return _end({"route": route, "scenario_data": data, "reply": applied.reply})
            update["notice"] = applied.notice
            if applied.repeat:
                return Command(goto=step.code, update=update)
        return Command(goto=next_node, update=update)

    return node


def _confirmation(state: AgentState | dict[str, Any], scenario: Scenario) -> Confirmation | None:
    """Confirmation obtenue dans **ce** scénario (état persisté), sinon None."""
    raw = state.get("confirmation") or {}
    if raw.get("scenario") != scenario.code:
        return None
    return Confirmation(
        scenario=raw["scenario"],
        values_hash=raw["values_hash"],
        given_at=datetime.fromisoformat(raw["given_at"]),
    )


def build_subgraph(scenario: Scenario) -> CompiledStateGraph:
    """Sous-graphe LangGraph du scénario : `start → étapes… → finish`."""
    first = scenario.steps[0].code

    async def start(state: AgentState, runtime: Runtime[AgentContext]) -> Command:
        ctx = runtime.context
        if not scenario.available:
            text = load_prompt(scenario.prompt("unavailable"))
            return _end({"reply": reply(text, [actions.contact_human()], "fallback_human")})
        data: dict[str, Any] = {}
        if scenario.on_start is not None:
            early = await scenario.on_start(ctx, data)
            if early is not None:
                return _end({"reply": early})
        # `on_start` peut laisser une information à dire avant la première question.
        notice = data.pop("notice", None)
        return Command(
            goto=first,
            update={
                "scenario": scenario.code,
                "scenario_data": data,
                "notice": notice,
                "confirmation": None,
            },
        )

    async def finish(state: AgentState, runtime: Runtime[AgentContext]) -> dict[str, Any]:
        data = dict(state.get("scenario_data") or {})
        assert scenario.finish is not None
        out = await scenario.finish(runtime.context, data, _confirmation(state, scenario))
        return {"reply": out, "scenario": None, "notice": None, "confirmation": None}

    graph = StateGraph(AgentState, context_schema=AgentContext)
    graph.add_node("start", start, destinations=(first, END))
    for i, step in enumerate(scenario.steps):
        destinations = tuple(dict.fromkeys((step.code, _next_node(scenario, i), END)))
        graph.add_node(step.code, _step_node(scenario, i), destinations=destinations)
    graph.add_edge(START, "start")
    if scenario.finish is not None:
        graph.add_node("finish", finish)
        graph.add_edge("finish", END)
    return graph.compile(name=scenario.code)
