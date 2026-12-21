"""Schémas de la configuration des outils de l'agent (SA-67, admin plateforme)."""

from __future__ import annotations

import uuid
from datetime import datetime
from typing import Literal

from pydantic import BaseModel, ConfigDict, Field

AgentConfigItemType = Literal["tool", "source"]


class AgentConfigUpdate(BaseModel):
    """Corps de `PATCH /admin/agent-tools/{name}` et `/admin/agent-sources/{name}`."""

    model_config = ConfigDict(extra="forbid")

    is_enabled: bool
    reason: str | None = Field(default=None, min_length=3, max_length=500)


class AgentConfigItem(BaseModel):
    """Interrupteur d'un élément prédéfini dans le code."""

    name: str
    label: str
    description: str
    is_enabled: bool = Field(description="Choix de l'admin (actif tant que rien n'est changé).")
    etag: str = Field(description="À renvoyer dans `If-Match` pour modifier cet élément.")
    updated_at: datetime | None = Field(description="null = jamais modifié.")
    updated_by: uuid.UUID | None


class AgentSourceOut(AgentConfigItem):
    """Famille de données lue par les outils."""

    is_available: bool = Field(
        description=(
            "Vrai si au moins un outil du registre lit cette source et est configuré sur ce "
            "serveur."
        )
    )
    tools: list[str]


class AgentToolOut(AgentConfigItem):
    """Outil du registre de l'agent."""

    access: Literal["read", "write", "official"]
    kind: Literal["deterministic", "retrieval", "ai"]
    source: str | None = Field(description="Source lue ; null pour un outil d'action.")
    is_effective: bool = Field(
        description=(
            "Vrai si l'agent peut l'utiliser : outil actif, source active **et** outils dont il "
            "dépend utilisables."
        )
    )


class AgentConfigOut(BaseModel):
    sources: list[AgentSourceOut]
    tools: list[AgentToolOut]


class AgentConfigChangeOut(BaseModel):
    """Une ligne du journal des changements."""

    model_config = ConfigDict(from_attributes=True)

    id: uuid.UUID
    item_type: AgentConfigItemType
    item_name: str
    was_enabled: bool
    is_enabled: bool
    version: int
    reason: str | None
    changed_by: uuid.UUID
    created_at: datetime
