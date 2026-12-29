"""Schémas des sessions visiteur, conversations et messages (SA-25, SA-26 ; SA-5 §3, §5.3–5.4)."""

from __future__ import annotations

import uuid
from datetime import datetime
from typing import Annotated, Any, Literal

from pydantic import BaseModel, ConfigDict, Field

Language = Literal["fr", "aeb_arab", "aeb_latn", "ar", "en", "mixed", "unknown"]


class Quota(BaseModel):
    """Quota visiteur : messages utilisés dans la fenêtre courante (30 / 24 h, D-D)."""

    messages_used: int
    messages_limit: int
    resets_at: datetime


class VisitorSessionCreate(BaseModel):
    model_config = ConfigDict(extra="forbid")

    locale: Literal["fr", "ar"] | None = None


class VisitorSessionOut(BaseModel):
    id: uuid.UUID
    status: Literal["active", "attached", "expired", "purged"]
    created_at: datetime
    #: Fin de validité : la plus proche entre l'inactivité (24 h) et la durée maximale (7 j).
    expires_at: datetime
    quota: Quota
    #: Profil provisoire extrait en session par l'agent (E4) ; non conservé. Null pour l'instant.
    provisional_profile: dict[str, Any] | None = None


class ConversationCreate(BaseModel):
    model_config = ConfigDict(extra="forbid")

    channel: Literal["web"] = "web"
    title: str | None = Field(default=None, max_length=200)


class ConversationOut(BaseModel):
    id: uuid.UUID
    owner_type: Literal["visitor", "candidate"]
    status: Literal["open", "closed", "archived"]
    title: str | None
    created_at: datetime
    last_message_at: datetime | None
    message_count: int


class TextContent(BaseModel):
    model_config = ConfigDict(extra="forbid")

    type: Literal["text"]
    #: 1 à 2 000 caractères (SA-5 §3.1) ; un texte fait seulement d'espaces est refusé.
    text: str = Field(min_length=1, max_length=2000)


class ActionContent(BaseModel):
    """Clic sur un bouton proposé (ADR-07). Le serveur vérifie que `action_id` figure dans les
    `suggested_actions` du dernier message assistant ; il utilise le type et le `payload`
    **enregistrés**, jamais ceux envoyés par le navigateur (un bouton ne peut pas être forgé)."""

    model_config = ConfigDict(extra="forbid")

    type: Literal["action"]
    action_id: str = Field(min_length=1, max_length=64)
    payload: dict[str, Any] = Field(default_factory=dict)


class ChatMessageCreate(BaseModel):
    model_config = ConfigDict(extra="forbid")

    #: UUID créé par le front : un réessai avec le même identifiant ne duplique pas le message.
    client_message_id: uuid.UUID
    content: Annotated[TextContent | ActionContent, Field(discriminator="type")]
    language_hint: Language | None = None


class SuggestedAction(BaseModel):
    """Bouton proposé avec une réponse (SA-5 §3.2 ; ADR-07). `requires_confirmation` : action à
    effet métier, jamais exécutée par l'agent seul."""

    id: str
    type: str
    label: str
    payload: dict[str, Any] = Field(default_factory=dict)
    requires_confirmation: bool = False


class GroundingOut(BaseModel):
    """Fondement d'une réponse (contrat SA-5 §3, type `Grounding` du front)."""

    status: Literal["grounded", "partial", "no_official_source", "not_applicable"]
    #: Lacune où la question est rangée (`partial`, `no_official_source`), sinon null.
    knowledge_gap_id: uuid.UUID | None = None


class MessageOut(BaseModel):
    id: uuid.UUID
    conversation_id: uuid.UUID
    role: Literal["user", "assistant", "system_notice"]
    content_type: Literal["text", "audio"]
    text: str | None
    language: Language | None = None
    reply_language: Language | None = None
    transcription: dict[str, Any] | None = None
    audio_expires_at: datetime | None = None
    citations: list[dict[str, Any]] = Field(default_factory=list)
    #: Fondement de la réponse (SA-55) : `grounded` (sources officielles citées), `partial`,
    #: `no_official_source` (aucun passage fiable : réponse explicite, question enregistrée),
    #: `not_applicable` (démarche, bouton). Null pour un message de l'utilisateur.
    grounding: GroundingOut | None = None
    finish_reason: str | None = None
    #: Chemin suivi pour produire la réponse (ADR-07) : action, scenario_code, scenario_llm,
    #: intent, agent, fallback. Null pour un message de l'utilisateur.
    route: str | None = None
    suggested_actions: list[SuggestedAction] = Field(default_factory=list)
    created_at: datetime


class ChatReply(BaseModel):
    user_message: MessageOut
    assistant_message: MessageOut
    #: Renseigné pour un visiteur, null pour un candidat (SA-5 §3.2).
    quota: Quota | None = None
