"""Configuration des outils de l'agent (SA-67), réservée à l'admin plateforme.

- `GET /admin/agent-tools` : outils et sources prédéfinis dans le registre, avec leur état ;
- `PATCH /admin/agent-tools/{name}`, `PATCH /admin/agent-sources/{name}` : activer ou désactiver
  (`If-Match` obligatoire, 428 / 412) ; effet dès le message suivant du chat ;
- `GET /admin/agent-tools/history` : journal des changements.
"""

from __future__ import annotations

from typing import Annotated

from fastapi import APIRouter, Depends, Header, Query, Response
from sqlalchemy.ext.asyncio import AsyncSession

from app.agents import tool_admin
from app.core.config import Settings, get_settings
from app.core.db import get_session
from app.core.pagination import Page, PageParamsDep
from app.core.security import CurrentUser, Role, require_roles
from app.schemas.agent_config import (
    AgentConfigChangeOut,
    AgentConfigOut,
    AgentConfigUpdate,
    AgentSourceOut,
    AgentToolOut,
)
from app.schemas.common import ErrorResponse
from app.services import agent_config as svc


def _err(*codes: str) -> dict:
    return {"model": ErrorResponse, "description": f"Codes : {', '.join(codes)}"}


router = APIRouter(
    prefix="/admin",
    tags=["Administration de l'agent"],
    responses={401: _err("UNAUTHENTICATED"), 403: _err("FORBIDDEN")},
)

UPDATE_ERRORS: dict[int | str, dict] = {
    404: _err("NOT_FOUND"),
    412: _err("PRECONDITION_FAILED"),
    428: _err("PRECONDITION_REQUIRED"),
}

SessionDep = Annotated[AsyncSession, Depends(get_session)]
AdminDep = Annotated[CurrentUser, Depends(require_roles(Role.PLATFORM_ADMIN))]
SettingsDep = Annotated[Settings, Depends(get_settings)]
IfMatch = Annotated[
    str | None, Header(alias="If-Match", description="`etag` de l'élément, reçu à la lecture.")
]


@router.get("/agent-tools", response_model=AgentConfigOut, summary="Outils et sources de l'agent")
async def list_agent_tools(
    _user: AdminDep, session: SessionDep, settings: SettingsDep
) -> AgentConfigOut:
    return await tool_admin.overview(session, settings)


@router.get(
    "/agent-tools/history",
    response_model=Page[AgentConfigChangeOut],
    summary="Journal des changements de configuration de l'agent",
)
async def list_agent_tool_changes(
    _user: AdminDep,
    session: SessionDep,
    params: PageParamsDep,
    item_name: Annotated[str | None, Query(max_length=100)] = None,
) -> Page[AgentConfigChangeOut]:
    return await svc.history(session, params, item_name=item_name)


@router.patch(
    "/agent-tools/{name}",
    response_model=AgentToolOut,
    summary="Activer ou désactiver un outil de l'agent",
    responses=UPDATE_ERRORS,
)
async def update_agent_tool(
    name: str,
    data: AgentConfigUpdate,
    user: AdminDep,
    session: SessionDep,
    settings: SettingsDep,
    response: Response,
    if_match: IfMatch = None,
) -> AgentToolOut:
    out = await tool_admin.update_tool(session, user, name, data, if_match, settings)
    response.headers["ETag"] = out.etag
    return out


@router.patch(
    "/agent-sources/{name}",
    response_model=AgentSourceOut,
    summary="Activer ou désactiver une source de l'agent (tous ses outils)",
    responses={**UPDATE_ERRORS, 409: _err("CONFLICT")},
)
async def update_agent_source(
    name: str,
    data: AgentConfigUpdate,
    user: AdminDep,
    session: SessionDep,
    settings: SettingsDep,
    response: Response,
    if_match: IfMatch = None,
) -> AgentSourceOut:
    out = await tool_admin.update_source(session, user, name, data, if_match, settings)
    response.headers["ETag"] = out.etag
    return out
