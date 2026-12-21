"""Registre unifié des outils de l'agent (ADR-07 ; contrat SA-4 §4.1).

Rassemble en **une seule liste** les outils déterministes existants (`catalogue_tools.TOOL_SPECS`
et `search_catalogue.TOOLS`) et les outils d'écriture utilisés par les scénarios guidés. Chaque
outil déclare :

- un nom stable `snake_case`, une description en français et un schéma JSON d'entrée (modèle
  Pydantic : le LLM produit du JSON, **le code le valide**) ;
- une classe : `read` (lecture libre), `write` (écriture, seulement depuis un scénario qui a
  obtenu la confirmation de l'utilisateur), `official` (crée seulement une demande de validation
  humaine, jamais la décision) ;
- les rôles autorisés (`allowed_roles`), vérifiés **avant chaque exécution** (SA-63) ;
- une fonction `run(ctx, params)` qui reçoit le **contexte de l'appelant injecté par le code**
  (identité, conversation, date du jour), jamais fourni par le LLM.

Chaque outil de lecture déclare sa **source** (`TOOL_SOURCES`). L'admin plateforme peut
désactiver un outil ou une source (SA-67) : il disparaît de la liste montrée au LLM et
`execute_tool` le refuse. Un outil qui exige une configuration du serveur (`is_configured`,
ex. `search_documents` : BGE-M3 et lecteur RAG) est traité de même tant qu'elle manque
(`TOOL_UNAVAILABLE`).

`execute_tool(...)` applique dans l'ordre : outil connu ? → activé ? → classe autorisée sur ce
chemin (écriture : confirmation explicite valide, SA-63) ? → droits de l'appelant ? → tentatives
d'écriture sous la limite ? → arguments valides ? → exécution. Il ne lève jamais
d'exception métier : il renvoie un `ToolOutcome` (succès ou erreur structurée) que la boucle
renvoie au LLM et qui est journalisé dans `agent_action_log`.
"""

from __future__ import annotations

import hashlib
import json
import logging
import time
import uuid
from collections.abc import Awaitable, Callable
from dataclasses import dataclass, field, replace
from datetime import UTC, date, datetime, timedelta
from typing import Any, Literal

from pydantic import BaseModel, ConfigDict, Field, ValidationError
from sqlalchemy import func, select
from sqlalchemy.ext.asyncio import AsyncSession

from app.agents.arguments import normalize_arguments, resolve_programme_code
from app.agents.tool_results import fit_result, to_json
from app.core.config import Settings
from app.core.errors import AppError
from app.core.security import CurrentUser, Role
from app.models import AgentActionLog
from app.schemas.appointments import AppointmentCreate
from app.schemas.catalogue_common import AcademicYear
from app.schemas.preregistrations import ConsentsIn, PreregistrationCreate
from app.services import appointments as appointment_svc
from app.services import preregistrations as prereg_svc
from app.services import qcm_attempts as qcm_attempt_svc
from app.services.agent_config import ToolAvailability, load_availability
from app.services.catalogue.publication import today_tunis
from app.tools import catalogue_tools, orientation, search_catalogue, search_documents

logger = logging.getLogger(__name__)

ToolAccess = Literal["read", "write", "official"]
ToolKind = Literal["deterministic", "retrieval", "ai"]

#: Taille maximale du résultat (JSON) renvoyé au LLM : au-delà, des éléments entiers en
#: sont retirés (`tool_results.fit_result`).
MAX_RESULT_CHARS = 6000


@dataclass(frozen=True)
class CallerContext:
    """Contexte de l'appelant, **construit par le code** à chaque tour (jamais par le LLM)."""

    session: AsyncSession
    settings: Settings
    conversation_id: uuid.UUID
    user: CurrentUser | None = None
    visitor_session_id: uuid.UUID | None = None
    today: date = field(default_factory=today_tunis)

    @property
    def is_candidate(self) -> bool:
        return self.user is not None and Role.CANDIDATE in self.user.roles

    @property
    def roles(self) -> frozenset[Role]:
        return frozenset(self.user.roles) if self.user is not None else frozenset()

    @property
    def actor_type(self) -> str:
        return "candidate" if self.user is not None else "visitor"


@dataclass(frozen=True)
class ToolSource:
    """Famille de données officielles lue par des outils (activable en bloc, SA-67)."""

    name: str
    label: str
    description: str


CATALOGUE_SOURCE = "catalogue"

#: Sources prédéfinies. Une source sans outil configuré est « pas disponible » (`source_tools`).
TOOL_SOURCES: dict[str, ToolSource] = {
    s.name: s
    for s in (
        ToolSource(
            CATALOGUE_SOURCE,
            "Catalogue officiel",
            "Formations, conditions d'admission, frais et passerelles publiés.",
        ),
        ToolSource(
            "official_documents",
            "Documents officiels",
            "Recherche dans les guides et règlements publiés.",
        ),
    )
}

RunFn = Callable[[CallerContext, Any], Awaitable[Any]]


@dataclass(frozen=True)
class ToolDef:
    """Déclaration d'un outil (SA-4 §4.1)."""

    name: str
    description: str
    input_model: type[BaseModel]
    access: ToolAccess
    kind: ToolKind
    display_label: str
    run: RunFn
    #: Rôles autorisés (SA-63) ; None = tout appelant, visiteur compris. Vérifiés avant chaque
    #: exécution ; le service métier revérifie ses propres droits (SA-4 D7).
    allowed_roles: frozenset[Role] | None = None
    #: Outil d'écriture : scénario guidé qui le porte et dont la confirmation l'autorise.
    scenario: str | None = None
    #: Source lue (`TOOL_SOURCES`) ; None pour un outil d'action.
    source: str | None = None
    #: Outils dont il réutilise les données : l'un d'eux coupé, il l'est aussi.
    depends_on: tuple[str, ...] = ()
    #: Configuration du serveur requise (None : toujours configuré). Faux : l'outil n'est ni
    #: proposé au LLM ni exécutable, et sa source est « pas disponible » pour l'admin.
    is_configured: Callable[[Settings], bool] | None = None

    def openai_spec(self) -> dict[str, Any]:
        """Schéma de l'outil au format « tools » de Chat Completions."""
        return {
            "type": "function",
            "function": {
                "name": self.name,
                "description": self.description,
                "parameters": self.input_model.model_json_schema(),
            },
        }


@dataclass
class ToolOutcome:
    """Résultat d'un appel d'outil, prêt à renvoyer au LLM et à journaliser."""

    name: str
    status: Literal["succeeded", "failed", "refused"]
    result: dict[str, Any]
    arguments: dict[str, Any] | None = None
    error_code: str | None = None
    summary: str = ""
    duration_ms: int = 0
    kind: ToolKind = "deterministic"
    display_label: str = ""

    @property
    def ok(self) -> bool:
        return self.status == "succeeded"

    def shown_result(self) -> dict[str, Any]:
        """Résultat tel que le LLM le reçoit (les cartes sources ne citent que lui)."""
        return fit_result(self.result, MAX_RESULT_CHARS)

    def for_llm(self) -> str:
        """Texte (JSON) du résultat pour le message `tool` renvoyé au LLM."""
        return to_json(self.shown_result())


def _dump(value: Any) -> dict[str, Any]:
    if isinstance(value, BaseModel):
        return value.model_dump(mode="json")
    return dict(value)


def _summary(result: dict[str, Any], name: str) -> str:
    """Résumé court et déterministe (puce « tool_calls » de l'interface, journal)."""
    if result.get("ok") is False:
        return f"Erreur {result.get('code')}"
    data = result.get("data", result)
    if isinstance(data, dict) and data.get("status") == "no_official_condition":
        return "Aucune condition officielle publiée"
    if result.get("published") is False:
        return "Aucune donnée officielle publiée"
    if isinstance(data, dict):
        if "recommendations" in data:
            if data.get("status") == "incomplete":
                return f"{len(data['missing'])} information(s) à demander"
            return f"{len(data['recommendations'])} formation(s) recommandée(s)"
        if name == "search_documents":
            return f"{data['total']} passage(s) trouvé(s)"
        if "results" in data:
            return f"{data.get('total', len(data['results']))} formation(s) trouvée(s)"
        if "options" in data:
            return f"{len(data['options'])} passerelle(s)"
    return "Données officielles trouvées"


# --- Adaptateurs des outils existants -----------------------------------------------------------


def _catalogue_run(fn: Callable[..., Awaitable[Any]]) -> RunFn:
    """`catalogue_tools` : coroutine `(session, params, *, user)` → succès ou `ToolError`."""

    async def run(ctx: CallerContext, params: Any) -> Any:
        return await fn(ctx.session, params, user=ctx.user)

    return run


def _search_run(fn: Callable[..., Awaitable[Any]]) -> RunFn:
    """`search_catalogue` : lève `AppError` → converti par `execute_tool` en erreur structurée."""

    async def run(ctx: CallerContext, params: Any) -> Any:
        return {"ok": True, "data": _dump(await fn(ctx.session, params, ctx.user))}

    return run


DISPLAY_LABELS = {
    "get_fees": "Consultation des frais officiels",
    "get_admission_conditions": "Consultation des conditions d'admission",
    "check_eligibility": "Vérification indicative de l'éligibilité",
    "search_catalogue": "Recherche dans le catalogue des formations",
    "explore_paths_from": "Recherche des passerelles officielles",
    "recommend_orientation": "Comparaison du profil aux formations officielles",
}


def _catalogue_defs() -> list[ToolDef]:
    defs = [
        ToolDef(
            name=spec["name"],
            description=spec["description"],
            input_model={
                "get_fees": catalogue_tools.GetFeesInput,
                "get_admission_conditions": catalogue_tools.GetAdmissionConditionsInput,
                "check_eligibility": catalogue_tools.CheckEligibilityInput,
            }[spec["name"]],
            access="read",
            kind=spec.get("kind", "deterministic"),
            display_label=DISPLAY_LABELS[spec["name"]],
            run=_catalogue_run(spec["function"]),
            source=CATALOGUE_SOURCE,
        )
        for spec in catalogue_tools.TOOL_SPECS
    ]
    for name, (fn, input_model, _output, description) in search_catalogue.TOOLS.items():
        defs.append(
            ToolDef(
                name=name,
                description=description,
                input_model=input_model,
                access="read",
                kind="deterministic",
                display_label=DISPLAY_LABELS[name],
                run=_search_run(fn),
                source=CATALOGUE_SOURCE,
            )
        )
    return defs


async def _recommend_orientation(
    ctx: CallerContext, params: orientation.RecommendOrientationInput
) -> Any:
    assert ctx.user is not None
    availability = await current_availability(ctx.session, ctx.settings)
    data = await orientation.recommend_orientation(
        ctx.session,
        params,
        user=ctx.user,
        as_of=ctx.today,
        max_results=ctx.settings.orientation_max_recommendations,
        max_chars=MAX_RESULT_CHARS,
        with_fees=is_available(REGISTRY["get_fees"], availability),
    )
    return {"ok": True, "data": data}


ORIENTATION_TOOL = ToolDef(
    name="recommend_orientation",
    description=orientation.DESCRIPTION,
    input_model=orientation.RecommendOrientationInput,
    access="read",
    kind="deterministic",
    display_label=DISPLAY_LABELS["recommend_orientation"],
    run=_recommend_orientation,
    allowed_roles=frozenset({Role.CANDIDATE}),
    source=CATALOGUE_SOURCE,
    # `get_fees` coupé : l'orientation reste possible, sans tarif (`with_fees`).
    depends_on=("search_catalogue", "get_admission_conditions", "check_eligibility"),
)


# --- Outils d'écriture (scénarios guidés seulement) ---------------------------------------------


class CreatePreregistrationInput(BaseModel):
    """Entrée de `create_preregistration` (rempli par le scénario, jamais par la boucle libre)."""

    model_config = ConfigDict(extra="forbid")

    programme_id: uuid.UUID
    academic_year: AcademicYear
    entry_level: int = Field(default=1, ge=1, le=5)
    data_processing: bool = Field(description="Consentement au traitement des données.")


#: L'agent agit au nom du candidat, depuis un bouton du chat (journal des consentements).
AGENT_ACTOR = prereg_svc.Actor(actor_type="ai_agent", channel="chat_button")


async def _create_preregistration(ctx: CallerContext, params: CreatePreregistrationInput) -> Any:
    assert ctx.user is not None
    out = await prereg_svc.create(
        ctx.session,
        ctx.settings,
        ctx.user,
        PreregistrationCreate(
            programme_id=params.programme_id,
            academic_year=params.academic_year,
            entry_level=params.entry_level,
            consents=ConsentsIn(data_processing=params.data_processing),
        ),
        actor=AGENT_ACTOR,
    )
    return {"ok": True, "data": out.model_dump(mode="json")}


class BookAppointmentInput(BaseModel):
    """Entrée de `book_appointment` (remplie par le scénario, jamais par la boucle libre)."""

    model_config = ConfigDict(extra="forbid")

    preregistration_id: uuid.UUID
    slot_id: uuid.UUID
    #: Proposition du staff acceptée par le candidat ; absente pour une réservation directe.
    appointment_id: uuid.UUID | None = None


async def _book_appointment(ctx: CallerContext, params: BookAppointmentInput) -> Any:
    assert ctx.user is not None
    channel = appointment_svc.Channel(booked_via="agent_tool")
    if params.appointment_id is not None:
        out = await appointment_svc.book(
            ctx.session, ctx.user, params.appointment_id, params.slot_id, channel=channel
        )
    else:
        out = await appointment_svc.create(
            ctx.session,
            ctx.user,
            AppointmentCreate(preregistration_id=params.preregistration_id, slot_id=params.slot_id),
            channel=channel,
        )
    return {"ok": True, "data": out.model_dump(mode="json")}


class StartInterviewMcqInput(BaseModel):
    """Entrée de `start_interview_mcq` (remplie par le scénario, jamais par la boucle libre)."""

    model_config = ConfigDict(extra="forbid")

    preregistration_id: uuid.UUID


async def _start_interview_mcq(ctx: CallerContext, params: StartInterviewMcqInput) -> Any:
    assert ctx.user is not None
    out = await qcm_attempt_svc.begin(ctx.session, ctx.user, params.preregistration_id)
    # Sans l'énoncé : le journal des actions n'a pas à contenir les questions du test.
    return {"ok": True, "data": out.qcm.model_dump(mode="json")}


WRITE_TOOLS = [
    ToolDef(
        name="create_preregistration",
        description=(
            "Crée le brouillon de préinscription du candidat connecté (service SA-74). "
            "Réservé au scénario guidé « preregistration », après confirmation explicite."
        ),
        input_model=CreatePreregistrationInput,
        access="write",
        kind="deterministic",
        display_label="Création du brouillon de préinscription",
        run=_create_preregistration,
        allowed_roles=frozenset({Role.CANDIDATE}),
        scenario="preregistration",
    ),
    ToolDef(
        name="book_appointment",
        description=(
            "Réserve un créneau libre pour un dossier du candidat connecté (service SA-75). "
            "Réservé au scénario guidé « appointment », après confirmation explicite."
        ),
        input_model=BookAppointmentInput,
        access="write",
        kind="deterministic",
        display_label="Réservation du rendez-vous",
        run=_book_appointment,
        allowed_roles=frozenset({Role.CANDIDATE}),
        scenario="appointment",
    ),
    ToolDef(
        name="start_interview_mcq",
        description=(
            "Compose et démarre le test du dossier du candidat connecté (service SA-79). "
            "Réservé au scénario guidé « interview_mcq », après confirmation explicite."
        ),
        input_model=StartInterviewMcqInput,
        access="write",
        kind="deterministic",
        display_label="Ouverture du test",
        run=_start_interview_mcq,
        allowed_roles=frozenset({Role.CANDIDATE}),
        scenario="interview_mcq",
    ),
]

#: Scénario guidé qui porte chaque outil d'écriture (bouton proposé si l'agent tente l'outil).
WRITE_TOOL_SCENARIO = {t.name: t.scenario for t in WRITE_TOOLS if t.scenario}

DOCUMENT_TOOL = ToolDef(
    name="search_documents",
    description=(
        "Recherche dans les guides et règlements officiels publiés. "
        "Pour les frais, utiliser exclusivement get_fees."
    ),
    input_model=search_documents.SearchDocumentsInput,
    access="read",
    kind="retrieval",
    display_label="Recherche dans les documents officiels",
    run=search_documents.run,
    source="official_documents",
    is_configured=search_documents.is_configured,
)

REGISTRY: dict[str, ToolDef] = {
    t.name: t for t in [*_catalogue_defs(), ORIENTATION_TOOL, DOCUMENT_TOOL, *WRITE_TOOLS]
}


def get_tool(name: str) -> ToolDef | None:
    return REGISTRY.get(name)


def source_tools(source: str, settings: Settings | None = None) -> list[str]:
    """Outils du registre qui lisent une source ; avec `settings`, seulement les outils
    configurés sur ce serveur (vide : source pas disponible)."""
    return [
        t.name
        for t in REGISTRY.values()
        if t.source == source and (settings is None or t.name not in unconfigured_tools(settings))
    ]


def unconfigured_tools(settings: Settings) -> frozenset[str]:
    """Outils dont la configuration manque sur ce serveur (`ToolDef.is_configured`)."""
    return frozenset(
        t.name
        for t in REGISTRY.values()
        if t.is_configured is not None and not t.is_configured(settings)
    )


async def current_availability(session: AsyncSession, settings: Settings) -> ToolAvailability:
    """Interrupteurs de l'admin (relus en base) + outils non configurés sur ce serveur."""
    availability = await load_availability(session)
    return replace(availability, unconfigured_tools=unconfigured_tools(settings))


def is_available(tool: ToolDef, availability: ToolAvailability) -> bool:
    """Outil et source activés, ainsi que les outils dont il dépend."""
    return availability.allows(tool.name, tool.source) and all(
        is_available(REGISTRY[name], availability) for name in tool.depends_on
    )


def readable_tools(availability: ToolAvailability) -> list[ToolDef]:
    """Outils de lecture utilisables."""
    return [t for t in REGISTRY.values() if t.access == "read" and is_available(t, availability)]


def llm_tools(availability: ToolAvailability) -> list[dict[str, Any]]:
    """Outils montrés au LLM dans la boucle libre : **lecture seulement**, et activés."""
    return [t.openai_spec() for t in readable_tools(availability)]


# --- Confirmation explicite (SA-63) --------------------------------------------------------------


def values_hash(values: dict[str, Any]) -> str:
    """Empreinte stable des valeurs montrées à l'utilisateur au moment de sa confirmation."""
    shown = {k: v for k, v in values.items() if not k.startswith("_")}
    return hashlib.sha256(
        json.dumps(shown, sort_keys=True, ensure_ascii=False, default=str).encode()
    ).hexdigest()


@dataclass(frozen=True)
class Confirmation:
    """Preuve qu'un utilisateur a confirmé **explicitement** une écriture (SA-63).

    Créée **seulement** par le moteur des scénarios (`scenarios/base.py`), quand l'étape
    `confirm=True` reçoit un « oui » clair (bouton ou texte sans ambiguïté, jamais le LLM). Elle
    lie l'écriture au scénario confirmé, aux valeurs récapitulées et à l'heure de la réponse.
    La boucle libre de l'agent n'en a jamais : ses écritures sont refusées.
    """

    scenario: str
    values_hash: str
    given_at: datetime

    def problem(self, tool: ToolDef, values: dict[str, Any], ttl_s: int) -> str | None:
        """Raison du refus (None : confirmation valide pour cet outil et ces valeurs)."""
        if tool.scenario is None or tool.scenario != self.scenario:
            return "other_scenario"
        if values_hash(values) != self.values_hash:
            return "values_changed"
        if datetime.now(UTC) - self.given_at > timedelta(seconds=ttl_s):
            return "expired"
        return None


# --- Exécution ----------------------------------------------------------------------------------


def _error(
    name: str,
    status: Literal["failed", "refused"],
    code: str,
    message: str,
    details: Any = None,
    arguments: dict[str, Any] | None = None,
) -> ToolOutcome:
    return ToolOutcome(
        name=name,
        status=status,
        result={"ok": False, "code": code, "message": message, "details": details},
        arguments=arguments,
        error_code=code,
        summary=f"Erreur {code}",
    )


def refused(name: str, code: str, message: str, details: Any = None) -> ToolOutcome:
    """Appel refusé avant exécution (garde de la boucle, SA-63)."""
    return _error(name, "refused", code, message, details)


def call_signature(name: str, raw_arguments: str | dict[str, Any] | None) -> str:
    """Empreinte d'un appel (outil + arguments normalisés) pour repérer un appel répété."""
    try:
        arguments: Any = normalize_arguments(_parse_arguments(raw_arguments))
    except ValueError:
        arguments = raw_arguments
    return f"{name}:{json.dumps(arguments, sort_keys=True, ensure_ascii=False, default=str)}"


def _parse_arguments(raw: str | dict[str, Any] | None) -> dict[str, Any]:
    if raw is None or raw == "":
        return {}
    if isinstance(raw, dict):
        return raw
    value = json.loads(raw)
    if not isinstance(value, dict):
        raise ValueError("les arguments doivent former un objet JSON")
    return value


def permission_error(tool: ToolDef, ctx: CallerContext) -> ToolOutcome | None:
    """Droits de l'appelant sur l'outil, vérifiés avant chaque exécution (SA-63)."""
    if tool.allowed_roles is None or ctx.roles & tool.allowed_roles:
        return None
    if ctx.user is None:
        return _error(
            tool.name,
            "refused",
            "FORBIDDEN",
            "Un compte connecté est requis pour cette action.",
            {"reason": "account_required"},
        )
    return _error(
        tool.name,
        "refused",
        "FORBIDDEN",
        "Votre compte n'a pas le droit d'effectuer cette action.",
        {"reason": "role_not_allowed"},
    )


async def write_attempts(ctx: CallerContext, tool_name: str, since: datetime) -> int:
    """Tentatives d'un outil d'écriture par l'utilisateur depuis `since` (journal de l'agent)."""
    if ctx.user is None:
        return 0
    return (
        await ctx.session.scalar(
            select(func.count())
            .select_from(AgentActionLog)
            .where(
                AgentActionLog.actor_user_id == ctx.user.id,
                AgentActionLog.tool_name == tool_name,
                AgentActionLog.step_type == "tool_call",
                AgentActionLog.occurred_at >= since,
            )
        )
        or 0
    )


async def execute_tool(
    name: str,
    raw_arguments: str | dict[str, Any] | None,
    ctx: CallerContext,
    *,
    confirmation: Confirmation | None = None,
    confirmed_values: dict[str, Any] | None = None,
) -> ToolOutcome:
    """Valide puis exécute un outil ; ne lève jamais d'erreur métier (résultat structuré).

    Un outil d'écriture exige une `Confirmation` (SA-63), produite par le moteur des scénarios,
    et les valeurs qu'elle couvre (`confirmed_values`, les valeurs du scénario) : sans elle, ou
    si elle ne couvre pas cet outil et ces valeurs, l'écriture est refusée.
    """
    tool = REGISTRY.get(name)
    availability = await current_availability(ctx.session, ctx.settings)
    if tool is None or not is_available(tool, availability):
        if tool is None:
            code, message = "UNKNOWN_TOOL", "Outil inconnu."
        elif tool.name in availability.unconfigured_tools:
            code, message = "TOOL_UNAVAILABLE", "Outil non configuré sur ce serveur."
        else:
            code, message = "TOOL_DISABLED", "Outil désactivé par l'administration."
        available = sorted(t.name for t in readable_tools(availability))
        return _error(name, "refused", code, message, {"available_tools": available})
    if tool.access != "read":
        if confirmation is None:
            return _error(
                name,
                "refused",
                "WRITE_REQUIRES_SCENARIO",
                "Cette action passe par une démarche guidée avec confirmation de l'utilisateur.",
                {"scenario": WRITE_TOOL_SCENARIO.get(name)},
            )
        problem = confirmation.problem(
            tool, confirmed_values or {}, ctx.settings.agent_confirmation_ttl_s
        )
        if problem is not None:
            return _error(
                name,
                "refused",
                "CONFIRMATION_REQUIRED",
                "Une confirmation explicite de l'utilisateur est requise avant cette action.",
                {"reason": problem, "scenario": tool.scenario},
            )
    denied = permission_error(tool, ctx)
    if denied is not None:
        return denied
    if tool.access != "read":
        limit = ctx.settings.agent_write_attempts_per_hour
        since = datetime.now(UTC) - timedelta(hours=1)
        if await write_attempts(ctx, name, since) >= limit:
            return _error(
                name,
                "refused",
                "RATE_LIMITED",
                "Trop de tentatives pour cette action. Réessayez plus tard.",
                {"limit": limit, "window_h": 1},
            )
    try:
        arguments = _parse_arguments(raw_arguments)
    except ValueError as exc:
        return _error(name, "failed", "INVALID_ARGUMENTS", f"JSON illisible : {exc}")
    # SA-62 : corrige l'écriture des valeurs (casse, accents, préfixe IIT-/ISB-) avant validation.
    arguments = await resolve_programme_code(ctx.session, normalize_arguments(arguments))
    try:
        params = tool.input_model.model_validate(arguments)
    except ValidationError as exc:
        details = [
            {"field": ".".join(str(p) for p in e["loc"]), "issue": e["type"], "message": e["msg"]}
            for e in exc.errors()
        ]
        return _error(
            name, "failed", "INVALID_ARGUMENTS", "Arguments invalides.", details, arguments
        )

    started = time.perf_counter()
    try:
        result = _dump(await tool.run(ctx, params))
    except AppError as exc:
        outcome = _error(name, "failed", str(exc.code), exc.message, exc.details, arguments)
    except Exception:  # erreur inattendue : jamais transmise telle quelle au LLM
        logger.exception("Échec de l'outil %s", name)
        await ctx.session.rollback()
        outcome = _error(name, "failed", "INTERNAL_ERROR", "Erreur interne de l'outil.")
    else:
        failed = result.get("ok") is False
        outcome = ToolOutcome(
            name=name,
            status="failed" if failed else "succeeded",
            result=result,
            arguments=arguments,
            error_code=result.get("code") if failed else None,
            summary=_summary(result, name),
        )
    outcome.duration_ms = int((time.perf_counter() - started) * 1000)
    outcome.kind = tool.kind
    outcome.display_label = tool.display_label
    return outcome
