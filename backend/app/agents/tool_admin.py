"""Administration des outils de l'agent (SA-67) : registre du code + interrupteurs en base.

L'admin plateforme **active ou désactive** des éléments prédéfinis ; il ne peut ni créer un outil,
ni changer ses droits ou son schéma. Un nom inconnu du registre est refusé (404).
"""

from __future__ import annotations

from dataclasses import replace
from typing import Any

from sqlalchemy.ext.asyncio import AsyncSession

from app.agents.tools_registry import (
    REGISTRY,
    TOOL_SOURCES,
    is_available,
    source_tools,
    unconfigured_tools,
)
from app.core.config import Settings
from app.core.errors import AppError, ErrorCode
from app.core.security import CurrentUser
from app.models import AgentToolConfig
from app.schemas.agent_config import (
    AgentConfigItemType,
    AgentConfigOut,
    AgentConfigUpdate,
    AgentSourceOut,
    AgentToolOut,
)
from app.services import agent_config as svc


def _state(rows: dict[svc.ConfigKey, AgentToolConfig], item_type: str, name: str) -> dict[str, Any]:
    row = rows.get((item_type, name))
    # Version 0 : ligne créée par une requête sans changement, donc jamais modifiée.
    changed = row is not None and row.version > 0
    return {
        "name": name,
        "is_enabled": row.is_enabled if row else True,
        "etag": svc.etag(item_type, name, row.version if row else 0),
        "updated_at": row.updated_at if changed else None,
        "updated_by": row.updated_by if changed else None,
    }


async def overview(session: AsyncSession, settings: Settings) -> AgentConfigOut:
    """Tous les outils et sources prédéfinis, avec leur état courant.

    Une source n'est disponible que si au moins un de ses outils est configuré sur ce serveur
    (ex. `official_documents` : BGE-M3 et lecteur RAG).
    """
    rows = await svc.load_rows(session)
    sources = [
        AgentSourceOut(
            **_state(rows, "source", s.name),
            label=s.label,
            description=s.description,
            is_available=bool(source_tools(s.name, settings)),
            tools=source_tools(s.name),
        )
        for s in TOOL_SOURCES.values()
    ]
    availability = replace(
        svc.availability_of(key for key, row in rows.items() if not row.is_enabled),
        unconfigured_tools=unconfigured_tools(settings),
    )
    tools = []
    for tool in REGISTRY.values():
        state = _state(rows, "tool", tool.name)
        tools.append(
            AgentToolOut(
                **state,
                label=tool.display_label,
                description=tool.description,
                access=tool.access,
                kind=tool.kind,
                source=tool.source,
                is_effective=is_available(tool, availability),
            )
        )
    return AgentConfigOut(sources=sources, tools=tools)


async def _update(
    session: AsyncSession,
    user: CurrentUser,
    item_type: AgentConfigItemType,
    name: str,
    data: AgentConfigUpdate,
    if_match: str | None,
    settings: Settings,
) -> AgentConfigOut:
    await svc.set_enabled(
        session,
        user,
        item_type,
        name,
        is_enabled=data.is_enabled,
        reason=data.reason,
        if_match=if_match,
    )
    return await overview(session, settings)


async def update_tool(
    session: AsyncSession,
    user: CurrentUser,
    name: str,
    data: AgentConfigUpdate,
    if_match: str | None,
    settings: Settings,
) -> AgentToolOut:
    if name not in REGISTRY:
        raise AppError(ErrorCode.NOT_FOUND, details={"reason": "unknown_tool"})
    out = await _update(session, user, "tool", name, data, if_match, settings)
    return next(t for t in out.tools if t.name == name)


async def update_source(
    session: AsyncSession,
    user: CurrentUser,
    name: str,
    data: AgentConfigUpdate,
    if_match: str | None,
    settings: Settings,
) -> AgentSourceOut:
    if name not in TOOL_SOURCES:
        raise AppError(ErrorCode.NOT_FOUND, details={"reason": "unknown_source"})
    if not source_tools(name, settings):
        raise AppError(
            ErrorCode.CONFLICT,
            message="Cette source n'est pas disponible : aucun outil configuré ne la lit.",
            details={"reason": "source_unavailable"},
        )
    out = await _update(session, user, "source", name, data, if_match, settings)
    return next(s for s in out.sources if s.name == name)
