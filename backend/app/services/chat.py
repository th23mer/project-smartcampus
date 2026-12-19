"""Point de branchement de la réponse de l'agent (frontière E3 / E4).

E3 (SA-26) enregistre le message de l'utilisateur, compte le quota et prépare la mémoire de
travail ; **E4** (SA-36, SA-37) produit la réponse avec le LLM selon les réglages de
l'application. `set_chat_responder(...)` permet de substituer un autre `ChatResponder`.
Avec `AGENT_ENABLED=true`, c'est l'agent avec outils (SA-62, `app.agents.orchestrator`) qui
répond ; sinon le simple dialogue (`LLMResponder`).

Tant qu'aucun LLM n'est branché, `UnavailableResponder` applique le **secours déterministe**
de SA-5 §3.5 (D-E) : `503 LLM_UNAVAILABLE`, le message de l'utilisateur est conservé, et
`details.fallback` porte un texte fixe (fichier versionné `prompts/`) et des actions
proposées (créer un compte ou prendre rendez-vous, être recontacté). Il n'est jamais généré.
"""

from __future__ import annotations

from dataclasses import dataclass, field
from functools import lru_cache
from pathlib import Path
from typing import Any, Protocol

from httpx import AsyncClient
from sqlalchemy.ext.asyncio import AsyncSession

from app.agents.conversation_context import build_conversation_context
from app.agents.llm import chat_completion_target, generate_reply
from app.core.config import BACKEND_DIR, REPO_DIR, Settings, get_settings
from app.core.errors import AppError, ErrorCode
from app.models import Conversation, Message
from app.services.conversations import ChatCaller

FALLBACK_PROMPT = "chat_fallback_fr.txt"
#: Le texte de secours est cherché à la racine du dépôt (`prompts/`), puis dans `backend/prompts/`
#: (image Docker du backend, qui ne contient que `backend/`).
PROMPT_DIRS = (REPO_DIR / "prompts", BACKEND_DIR / "prompts")


@dataclass
class AssistantReply:
    """Réponse produite par l'agent (E4)."""

    text: str
    reply_language: str | None = None
    finish_reason: str = "completed"
    grounding: str | None = None
    sources: list[dict[str, Any]] = field(default_factory=list)
    model_name: str | None = None
    prompt_version: str | None = None
    tokens_in: int | None = None
    tokens_out: int | None = None
    latency_ms: int | None = None


class ChatResponder(Protocol):
    async def reply(
        self,
        session: AsyncSession,
        caller: ChatCaller,
        conversation: Conversation,
        user_message: Message,
        context: list[dict[str, str]],
    ) -> AssistantReply:
        """Produit la réponse à `user_message` à partir de l'historique qui le précède."""
        ...


@lru_cache
def fallback_text() -> str:
    for folder in PROMPT_DIRS:
        path: Path = folder / FALLBACK_PROMPT
        if path.is_file():
            return path.read_text(encoding="utf-8").strip()
    return "Je ne peux pas répondre pour le moment. Tu peux réessayer plus tard."


def fallback_actions(caller: ChatCaller) -> list[dict[str, Any]]:
    first = (
        {
            "type": "create_account",
            "label": "Créer un compte pour être accompagné",
            "requires_confirmation": True,
            "payload": {},
        }
        if caller.is_visitor
        else {
            "type": "book_appointment",
            "label": "Prendre rendez-vous avec un conseiller",
            "requires_confirmation": True,
            "payload": {"appointment_type": "advisory"},
        }
    )
    return [
        first,
        {
            "type": "contact_human",
            "label": "Être recontacté",
            "requires_confirmation": True,
            "payload": {},
        },
    ]


def unavailable_error(caller: ChatCaller, user_message: Message) -> AppError:
    """503 `LLM_UNAVAILABLE` avec le secours déterministe (aussi utilisé par l'agent, SA-62)."""
    retry_after_s = 30
    return AppError(
        ErrorCode.LLM_UNAVAILABLE,
        details={
            "retry_after_s": retry_after_s,
            "user_message_id": str(user_message.id),
            "fallback": {
                "text": fallback_text(),
                "links": [],
                "suggested_actions": fallback_actions(caller),
            },
        },
        headers={"Retry-After": str(retry_after_s)},
    )


class UnavailableResponder:
    """Secours déterministe pour une configuration LLM absente ou invalide (SA-5 §3.5)."""

    async def reply(
        self,
        session: AsyncSession,
        caller: ChatCaller,
        conversation: Conversation,
        user_message: Message,
        context: list[dict[str, str]],
    ) -> AssistantReply:
        raise unavailable_error(caller, user_message)


class LLMResponder:
    """Génère une réponse à partir de l'historique et du message courant déjà enregistré."""

    def __init__(self, settings: Settings) -> None:
        self.settings = settings

    async def reply(
        self,
        session: AsyncSession,
        caller: ChatCaller,
        conversation: Conversation,
        user_message: Message,
        context: list[dict[str, str]],
    ) -> AssistantReply:
        assert user_message.content is not None
        turns = build_conversation_context(
            context,
            user_message.content,
            max_history_messages=self.settings.memory_context_messages,
        )
        try:
            async with AsyncClient() as client:
                text = await generate_reply(self.settings, turns, client)
        except AppError as exc:
            if exc.code == ErrorCode.LLM_UNAVAILABLE:
                raise unavailable_error(caller, user_message) from None
            raise
        return AssistantReply(text=text, model_name=self.settings.llm_model)


_responder: ChatResponder | None = None


def set_chat_responder(responder: ChatResponder | None) -> None:
    """Force un répondeur. `None` rétablit la sélection selon les réglages."""
    global _responder
    _responder = responder


def get_chat_responder(settings: Settings | None = None) -> ChatResponder:
    if _responder is not None:
        return _responder
    settings = settings if settings is not None else get_settings()
    if chat_completion_target(settings) is None:
        return UnavailableResponder()
    if settings.agent_enabled:
        # Import local : l'orchestrateur réutilise `AssistantReply` et le secours de ce module.
        from app.agents.orchestrator import AgentResponder

        return AgentResponder(settings)
    return LLMResponder(settings)
