"""Registre des outils de l'agent (SA-62, décision SA-61 / ADR-07).

Le registre est le seul chemin entre le LLM et les outils de `app/tools/` :

- il déclare au LLM **uniquement** les outils autorisés pour l'appelant (rôle visiteur ou
  candidat, liste blanche de configuration SA-67) ;
- il décode et **valide** les arguments proposés par le LLM avec le modèle Pydantic de l'outil ;
- il passe l'identité de l'utilisateur **depuis la session** (`ChatCaller`), jamais depuis les
  arguments : l'agent n'a jamais plus de droits que l'utilisateur servi ;
- il rend **toujours** un objet `{"ok": true, "data": ...}` ou `{"ok": false, "code", ...}` :
  une erreur d'outil ne casse jamais la conversation ;
- il relève les cartes `source` des résultats, que la réponse cite.

Les outils libres sont en **lecture** seule. Les écritures (préinscription, rendez-vous) passent
par les scénarios guidés, pas par ce registre.
"""

from __future__ import annotations

import json
import logging
from collections.abc import Awaitable, Callable, Collection, Iterable, Mapping
from dataclasses import dataclass, field
from typing import Any, Literal, get_type_hints

from pydantic import BaseModel, ValidationError
from sqlalchemy.ext.asyncio import AsyncSession

from app.core.errors import AppError
from app.services.conversations import ChatCaller
from app.tools.catalogue_tools import TOOL_SPECS
from app.tools.search_catalogue import explore_paths_from, search_catalogue

log = logging.getLogger(__name__)

Effect = Literal["read", "write"]
AgentRole = Literal["visitor", "candidate"]
ToolKind = Literal["deterministic", "retrieval", "ai"]
StepStatus = Literal["succeeded", "failed", "refused"]

#: Codes d'erreur propres au registre (les outils gardent leurs codes SA-5).
TOOL_NOT_AVAILABLE = "TOOL_NOT_AVAILABLE"
INVALID_TOOL_ARGUMENTS = "INVALID_TOOL_ARGUMENTS"
TOOL_FAILED = "TOOL_FAILED"

ToolFunction = Callable[..., Awaitable[Any]]


@dataclass(frozen=True)
class AgentTool:
    """Un outil tel que l'agent le voit (format standard SA-61)."""

    name: str
    kind: ToolKind
    description: str
    input_model: type[BaseModel]
    function: ToolFunction
    effect: Effect = "read"
    roles: frozenset[AgentRole] = frozenset({"visitor", "candidate"})

    def llm_schema(self) -> dict[str, Any]:
        """Déclaration « function calling » envoyée au LLM."""
        parameters = self.input_model.model_json_schema()
        parameters.pop("title", None)
        return {
            "type": "function",
            "function": {
                "name": self.name,
                "description": self.description,
                "parameters": parameters,
            },
        }


@dataclass(frozen=True)
class ToolOutcome:
    """Résultat d'un appel, prêt à renvoyer au LLM et à journaliser."""

    tool_name: str
    status: StepStatus
    payload: dict[str, Any]
    arguments: dict[str, Any] | None = None
    error_code: str | None = None
    sources: list[dict[str, Any]] = field(default_factory=list)
    kind: ToolKind | None = None

    def content_for_llm(self) -> str:
        return json.dumps(self.payload, ensure_ascii=False, default=str)


def caller_role(caller: ChatCaller) -> AgentRole:
    return "visitor" if caller.is_visitor else "candidate"


def _input_model(function: ToolFunction) -> type[BaseModel]:
    """Le modèle d'entrée est le type annoté du paramètre `params` de l'outil."""
    model = get_type_hints(function).get("params")
    if not (isinstance(model, type) and issubclass(model, BaseModel)):
        raise TypeError(f"{function.__name__} : paramètre `params` sans modèle Pydantic")
    return model


def _error(code: str, message: str, details: Any = None) -> dict[str, Any]:
    return {"ok": False, "code": code, "message": message, "details": details}


def _normalize(result: Any) -> dict[str, Any]:
    """Ramène tout résultat d'outil au contrat commun `{"ok": ...}`."""
    if isinstance(result, BaseModel):
        result = result.model_dump(mode="json")
    if isinstance(result, Mapping) and isinstance(result.get("ok"), bool):
        return dict(result)
    return {"ok": True, "data": result}


def collect_sources(value: Any) -> list[dict[str, Any]]:
    """Relève les cartes `source` (SourceRef) d'un résultat, sans doublon, dans l'ordre."""
    found: list[dict[str, Any]] = []
    seen: set[tuple[Any, ...]] = set()

    def walk(node: Any) -> None:
        if isinstance(node, Mapping):
            source = node.get("source")
            if isinstance(source, Mapping) and source.get("entity_id"):
                key = (source.get("entity_type"), source.get("entity_id"), source.get("version"))
                if key not in seen:
                    seen.add(key)
                    found.append(dict(source))
            for child in node.values():
                walk(child)
        elif isinstance(node, list):
            for child in node:
                walk(child)

    walk(value)
    return found


def _validation_details(exc: ValidationError) -> list[dict[str, str]]:
    return [
        {"field": ".".join(str(part) for part in err["loc"]) or "-", "issue": err["msg"]}
        for err in exc.errors()[:10]
    ]


class ToolRegistry:
    def __init__(self, tools: Iterable[AgentTool]) -> None:
        self._tools: dict[str, AgentTool] = {}
        for tool in tools:
            if tool.name in self._tools:
                raise ValueError(f"Outil déclaré deux fois : {tool.name}")
            self._tools[tool.name] = tool

    @property
    def names(self) -> list[str]:
        return list(self._tools)

    def get(self, name: str) -> AgentTool | None:
        return self._tools.get(name)

    def available_for(self, caller: ChatCaller) -> list[AgentTool]:
        role = caller_role(caller)
        return [tool for tool in self._tools.values() if role in tool.roles]

    def schemas_for(self, caller: ChatCaller) -> list[dict[str, Any]]:
        return [tool.llm_schema() for tool in self.available_for(caller)]

    async def execute(
        self, session: AsyncSession, caller: ChatCaller, name: str, raw_arguments: str
    ) -> ToolOutcome:
        """Exécute un appel demandé par le LLM, sans jamais lever d'exception métier."""
        tool = self._tools.get(name)
        if tool is None or caller_role(caller) not in tool.roles:
            return ToolOutcome(
                tool_name=name,
                status="refused",
                error_code=TOOL_NOT_AVAILABLE,
                payload=_error(TOOL_NOT_AVAILABLE, f"L'outil « {name} » n'est pas disponible."),
                kind=tool.kind if tool else None,
            )

        try:
            arguments = json.loads(raw_arguments or "{}")
        except json.JSONDecodeError:
            return ToolOutcome(
                tool_name=name,
                status="failed",
                error_code=INVALID_TOOL_ARGUMENTS,
                payload=_error(INVALID_TOOL_ARGUMENTS, "Les arguments ne sont pas du JSON."),
                kind=tool.kind,
            )
        if not isinstance(arguments, dict):
            return ToolOutcome(
                tool_name=name,
                status="failed",
                error_code=INVALID_TOOL_ARGUMENTS,
                payload=_error(INVALID_TOOL_ARGUMENTS, "Les arguments doivent être un objet."),
                kind=tool.kind,
            )

        try:
            params = tool.input_model.model_validate(arguments)
        except ValidationError as exc:
            return ToolOutcome(
                tool_name=name,
                status="failed",
                arguments=arguments,
                error_code=INVALID_TOOL_ARGUMENTS,
                payload=_error(
                    INVALID_TOOL_ARGUMENTS,
                    "Arguments invalides : corriger ou demander l'information au candidat.",
                    _validation_details(exc),
                ),
                kind=tool.kind,
            )

        try:
            # Point de sauvegarde : une panne de l'outil n'annule que son propre travail, pas la
            # transaction de la conversation (message de l'utilisateur, quota).
            async with session.begin_nested():
                result = await tool.function(session, params, user=caller.user)
        except AppError as exc:
            payload = _error(str(exc.code), exc.message, exc.details)
        except Exception:
            log.exception("Échec de l'outil %s", name)
            return ToolOutcome(
                tool_name=name,
                status="failed",
                arguments=arguments,
                error_code=TOOL_FAILED,
                payload=_error(TOOL_FAILED, "Le service est momentanément indisponible."),
                kind=tool.kind,
            )
        else:
            payload = _normalize(result)

        ok = payload.get("ok") is True
        return ToolOutcome(
            tool_name=name,
            # Une erreur métier (ex. ACADEMIC_YEAR_REQUIRED) est une exécution réussie de l'outil :
            # l'agent doit en tenir compte (demander l'année), pas la traiter comme une panne.
            status="succeeded",
            arguments=arguments,
            error_code=None if ok else str(payload.get("code")),
            payload=payload,
            sources=collect_sources(payload.get("data")) if ok else [],
            kind=tool.kind,
        )


def _catalogue_tools() -> list[AgentTool]:
    tools = [
        AgentTool(
            name=spec["name"],
            kind=spec["kind"],
            description=spec["description"],
            input_model=_input_model(spec["function"]),
            function=spec["function"],
        )
        for spec in TOOL_SPECS
    ]
    tools += [
        AgentTool(
            name="search_catalogue",
            kind="deterministic",
            description=(
                "Cherche des formations publiées par mots-clés (français ou arabe), "
                "établissement (IIT ou ISB), niveau ou spécialité. À utiliser quand le candidat "
                "demande quelles formations existent ou cherche une formation par son nom."
            ),
            input_model=_input_model(search_catalogue),
            function=search_catalogue,
        ),
        AgentTool(
            name="explore_paths_from",
            kind="deterministic",
            description=(
                "Passerelles officielles au départ d'une formation (code ou identifiant), avec la "
                "durée totale du parcours calculée par le code. À utiliser pour « que puis-je "
                "faire après X ? »."
            ),
            input_model=_input_model(explore_paths_from),
            function=explore_paths_from,
        ),
    ]
    return tools


def default_registry(allowed: Collection[str] | None = None) -> ToolRegistry:
    """Registre des outils libres de l'agent.

    `allowed` : liste blanche de la configuration des outils (SA-67). `None` = tous les outils
    catalogue. Les noms inconnus de `allowed` sont ignorés.
    """
    tools = _catalogue_tools()
    if allowed is not None:
        allowed_names = set(allowed)
        tools = [tool for tool in tools if tool.name in allowed_names]
    return ToolRegistry(tools)
