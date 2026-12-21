"""État des outils et sources de l'agent choisi par l'admin plateforme (SA-67).

- la liste des outils et sources vient du **code** (registre de l'agent) ; ce service ne connaît
  que leurs noms et leur interrupteur (aucune ligne en base = actif) ;
- `load_availability` est relu à chaque étape de l'agent : un changement vaut donc dès le message
  suivant, sans redémarrage ni cache ;
- une écriture exige `If-Match` (428 / 412), se fait sous verrou et ajoute une ligne au journal
  append-only dans la même transaction.
"""

from __future__ import annotations

from collections.abc import Iterable
from dataclasses import dataclass

from sqlalchemy import func, select
from sqlalchemy.dialects.postgresql import insert
from sqlalchemy.ext.asyncio import AsyncSession

from app.core.errors import AppError, ErrorCode
from app.core.pagination import Page, PageParams
from app.core.security import CurrentUser
from app.models import AgentToolConfig, AgentToolConfigHistory
from app.schemas.agent_config import AgentConfigChangeOut, AgentConfigItemType
from app.services.catalogue.tx import staff_transaction

ConfigKey = tuple[str, str]


@dataclass(frozen=True)
class ToolAvailability:
    """Outils et sources désactivés au moment de la lecture.

    `unconfigured_tools` : outils dont la configuration du serveur manque (ex. recherche
    documentaire sans BGE-M3 ni lecteur RAG) ; rempli par le registre, jamais par l'admin.
    """

    disabled_tools: frozenset[str] = frozenset()
    disabled_sources: frozenset[str] = frozenset()
    unconfigured_tools: frozenset[str] = frozenset()

    def allows(self, tool_name: str, source: str | None) -> bool:
        return (
            tool_name not in self.disabled_tools
            and source not in self.disabled_sources
            and tool_name not in self.unconfigured_tools
        )


def availability_of(disabled: Iterable[ConfigKey]) -> ToolAvailability:
    """Disponibilité déduite des éléments désactivés `(type, nom)`."""
    keys = list(disabled)
    return ToolAvailability(
        disabled_tools=frozenset(name for kind, name in keys if kind == "tool"),
        disabled_sources=frozenset(name for kind, name in keys if kind == "source"),
    )


async def load_availability(session: AsyncSession) -> ToolAvailability:
    rows = (
        await session.execute(
            select(AgentToolConfig.item_type, AgentToolConfig.item_name).where(
                AgentToolConfig.is_enabled.is_(False)
            )
        )
    ).all()
    return availability_of((kind, name) for kind, name in rows)


async def load_rows(session: AsyncSession) -> dict[ConfigKey, AgentToolConfig]:
    rows = await session.scalars(select(AgentToolConfig).execution_options(populate_existing=True))
    return {(r.item_type, r.item_name): r for r in rows}


def etag(item_type: str, name: str, version: int) -> str:
    return f'W/"{item_type}-{name}-{version}"'


def _check_if_match(current: str, if_match: str | None) -> None:
    """Même règle que le catalogue (SA-5 §1.6) : 428 si absent, 412 si périmé."""
    if if_match is None or not if_match.strip():
        raise AppError(ErrorCode.PRECONDITION_REQUIRED)
    candidates = {part.strip().removeprefix("W/") for part in if_match.split(",")}
    if "*" not in candidates and current.removeprefix("W/") not in candidates:
        raise AppError(ErrorCode.PRECONDITION_FAILED, details={"current_etag": current})


async def set_enabled(
    session: AsyncSession,
    user: CurrentUser,
    item_type: AgentConfigItemType,
    name: str,
    *,
    is_enabled: bool,
    reason: str | None,
    if_match: str | None,
) -> None:
    """Change un interrupteur (nom déjà vérifié par l'appelant) ; sans effet s'il est identique."""
    async with staff_transaction(session, user):
        # La ligne est créée à l'état par défaut puis verrouillée : deux premiers changements
        # simultanés passent l'un après l'autre, et le second reçoit 412.
        await session.execute(
            insert(AgentToolConfig)
            .values(
                item_type=item_type, item_name=name, is_enabled=True, version=0, updated_by=user.id
            )
            .on_conflict_do_nothing()
        )
        row = (
            await session.scalars(
                select(AgentToolConfig)
                .where(AgentToolConfig.item_type == item_type, AgentToolConfig.item_name == name)
                .with_for_update()
                .execution_options(populate_existing=True)
            )
        ).one()
        _check_if_match(etag(item_type, name, row.version), if_match)
        if row.is_enabled == is_enabled:
            return
        row.version += 1
        session.add(
            AgentToolConfigHistory(
                item_type=item_type,
                item_name=name,
                was_enabled=row.is_enabled,
                is_enabled=is_enabled,
                version=row.version,
                reason=reason,
                changed_by=user.id,
            )
        )
        row.is_enabled = is_enabled
        row.updated_by = user.id
        await session.flush()


async def history(
    session: AsyncSession, params: PageParams, *, item_name: str | None = None
) -> Page[AgentConfigChangeOut]:
    where = [AgentToolConfigHistory.item_name == item_name] if item_name else []
    total = await session.scalar(select(func.count(AgentToolConfigHistory.id)).where(*where))
    rows = await session.scalars(
        select(AgentToolConfigHistory)
        .where(*where)
        .order_by(
            AgentToolConfigHistory.created_at.desc(),
            AgentToolConfigHistory.version.desc(),
            AgentToolConfigHistory.id,
        )
        .offset(params.offset)
        .limit(params.limit)
    )
    items = [AgentConfigChangeOut.model_validate(r) for r in rows]
    return Page[AgentConfigChangeOut].build(items, total or 0, params)
