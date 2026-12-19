"""Configuration des outils de l'agent (SA-67) : état courant et journal des changements.

Les outils et leurs sources sont **prédéfinis dans le code** (`app/agents/tools_registry.py`) ; la
base ne garde que l'interrupteur choisi par l'admin plateforme. Aucune ligne = outil actif.
`agent_tool_config_history` est append-only pour le rôle applicatif (droits retirés par la
migration 0010), comme `status_history`.
"""

from __future__ import annotations

import uuid

from sqlalchemy import Boolean, CheckConstraint, Index, Integer, UniqueConstraint
from sqlalchemy.orm import Mapped, mapped_column

from app.core.db import Base
from app.models import enums
from app.models._common import (
    CreatedAt,
    Str,
    StrNull,
    Timestamps,
    UUIDPrimaryKey,
    enum_check,
    fk,
)


class AgentToolConfig(UUIDPrimaryKey, Timestamps, Base):
    """Interrupteur d'un outil ou d'une source ; `version` sert à l'ETag (If-Match)."""

    __tablename__ = "agent_tool_config"

    item_type: Mapped[Str]
    item_name: Mapped[Str]
    is_enabled: Mapped[bool] = mapped_column(Boolean)
    version: Mapped[int] = mapped_column(Integer)
    updated_by: Mapped[uuid.UUID] = fk("user_account.id", nullable=False)

    __table_args__ = (
        UniqueConstraint("item_type", "item_name"),
        enum_check("item_type", enums.AGENT_CONFIG_ITEM_TYPE),
        CheckConstraint("version >= 0", name="version"),
        Index(None, "updated_by"),
    )


class AgentToolConfigHistory(UUIDPrimaryKey, CreatedAt, Base):
    """Un changement d'interrupteur : qui, quand, quoi, pourquoi (append-only)."""

    __tablename__ = "agent_tool_config_history"

    item_type: Mapped[Str]
    item_name: Mapped[Str]
    was_enabled: Mapped[bool] = mapped_column(Boolean)
    is_enabled: Mapped[bool] = mapped_column(Boolean)
    version: Mapped[int] = mapped_column(Integer)
    reason: Mapped[StrNull]
    changed_by: Mapped[uuid.UUID] = fk("user_account.id", nullable=False)

    __table_args__ = (
        UniqueConstraint("item_type", "item_name", "version"),
        enum_check("item_type", enums.AGENT_CONFIG_ITEM_TYPE),
        CheckConstraint("was_enabled <> is_enabled", name="changed"),
        Index(None, "created_at"),
        Index(None, "changed_by"),
    )


__all__ = ["AgentToolConfig", "AgentToolConfigHistory"]
