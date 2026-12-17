"""Point de branchement de la réponse de l'agent (frontière E3 / E4).

E3 (SA-26) enregistre le message de l'utilisateur, compte le quota et prépare la mémoire de
travail ; **E4** (SA-36, SA-37) produit la réponse avec le LLM selon les réglages de
l'application. `set_chat_responder(...)` permet de substituer un autre `ChatResponder`.

Tant qu'aucun LLM n'est branché, `UnavailableResponder` applique le **secours déterministe**
de SA-5 §3.5 (D-E) : `503 LLM_UNAVAILABLE`, le message de l'utilisateur est conservé, et
`details.fallback` porte un texte fixe (fichier versionné `prompts/`) et des actions
proposées (créer un compte ou prendre rendez-vous, être recontacté). Il n'est jamais généré.
"""

from __future__ import annotations

from collections.abc import AsyncIterator
from contextlib import asynccontextmanager
from dataclasses import dataclass, field
from functools import lru_cache
from pathlib import Path
from typing import Any, Protocol

from httpx import AsyncClient
from langgraph.checkpoint.base import BaseCheckpointSaver
from langgraph.checkpoint.memory import MemorySaver
from langgraph.checkpoint.postgres.aio import AsyncPostgresSaver
from sqlalchemy.ext.asyncio import AsyncSession

from app.agents.conversation_context import build_conversation_context
from app.agents.graph import run_turn
from app.agents.llm import generate_reply
from app.agents.state import AgentContext, TurnInput
from app.agents.tools_registry import CallerContext
from app.core.config import BACKEND_DIR, REPO_DIR, Settings, get_settings
from app.core.errors import AppError, ErrorCode
from app.core.request_id import get_request_id
from app.models import AgentActionLog, Conversation, Message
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
    #: Chemin suivi (ADR-07, `message.route`) et boutons proposés (`message.suggested_actions`).
    route: str | None = None
    suggested_actions: list[dict[str, Any]] = field(default_factory=list)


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


def _unavailable_error(
    caller: ChatCaller, user_message: Message, code: ErrorCode = ErrorCode.LLM_UNAVAILABLE
) -> AppError:
    retry_after_s = 30
    return AppError(
        code,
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
        raise _unavailable_error(caller, user_message)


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
                raise _unavailable_error(caller, user_message) from None
            raise
        return AssistantReply(text=text, model_name=self.settings.llm_model)


def _plain_url(url: str) -> str:
    """URL SQLAlchemy (`postgresql+asyncpg://…`) → URL libpq pour psycopg (checkpointer)."""
    scheme, rest = url.split("://", 1)
    return "postgresql://" + rest if scheme.startswith("postgresql") else url


#: Checkpointer en mémoire (tests, base non configurée) : un seul par processus.
_memory_saver = MemorySaver()


class GraphResponder:
    """Répondeur ADR-07 : graphe LangGraph (routeur, scénarios guidés, agent ⇄ outils).

    Les chemins sans LLM (bouton, intention évidente, réponse claire dans un scénario)
    fonctionnent même sans `LLM_BASE_URL`. Si le LLM est nécessaire mais absent ou en panne :
    secours déterministe inchangé (503 `LLM_UNAVAILABLE`, ou 504 `LLM_TIMEOUT`, SA-5 §3.5).
    Chaque étape est journalisée dans `agent_action_log` ; l'état du graphe est conservé par le
    checkpointer Postgres (`thread_id` = conversation), ou en mémoire sans base configurée.
    """

    def __init__(self, settings: Settings, checkpointer: BaseCheckpointSaver | None = None) -> None:
        self.settings = settings
        self.checkpointer = checkpointer

    @asynccontextmanager
    async def _saver(self) -> AsyncIterator[BaseCheckpointSaver]:
        if self.checkpointer is not None:
            yield self.checkpointer
        elif self.settings.database_url:
            # Une connexion par tour (autocommit) : simple et sans pool lié à une boucle.
            url = _plain_url(self.settings.database_url)
            async with AsyncPostgresSaver.from_conn_string(url) as saver:
                yield saver
        else:
            yield _memory_saver

    async def reply(
        self,
        session: AsyncSession,
        caller: ChatCaller,
        conversation: Conversation,
        user_message: Message,
        context: list[dict[str, str]],
        action: dict[str, Any] | None = None,
    ) -> AssistantReply:
        turn: TurnInput = (
            {"kind": "action", "text": user_message.content or "", "action": action}
            if action is not None
            else {"kind": "text", "text": user_message.content or ""}
        )
        async with AsyncClient() as http:
            ctx = AgentContext(
                caller=CallerContext(
                    session=session,
                    settings=self.settings,
                    conversation_id=conversation.id,
                    user=caller.user,
                    visitor_session_id=caller.visitor.id if caller.visitor else None,
                ),
                history=context,
                http=http,
                user_message_id=user_message.id,
            )
            try:
                async with self._saver() as saver:
                    result = await run_turn(saver, str(conversation.id), turn, ctx)
            except AppError as exc:
                await _write_steps(session, ctx, caller, conversation, user_message)
                if exc.code in (ErrorCode.LLM_UNAVAILABLE, ErrorCode.LLM_TIMEOUT):
                    raise _unavailable_error(caller, user_message, exc.code) from None
                raise
        await _write_steps(session, ctx, caller, conversation, user_message)
        llm_steps = [s for s in ctx.steps if s.step_type == "llm_call" and s.status == "succeeded"]
        out = result.reply
        return AssistantReply(
            text=out.get("text", ""),
            finish_reason=out.get("finish_reason") or "completed",
            grounding=out.get("grounding"),
            model_name=llm_steps[-1].model_name if llm_steps else None,
            prompt_version=llm_steps[-1].prompt_version if llm_steps else None,
            tokens_in=sum(s.tokens_in or 0 for s in llm_steps) if llm_steps else None,
            tokens_out=sum(s.tokens_out or 0 for s in llm_steps) if llm_steps else None,
            latency_ms=sum(s.duration_ms for s in llm_steps) if llm_steps else None,
            route=result.route,
            suggested_actions=list(out.get("suggested_actions") or []),
        )


async def _write_steps(
    session: AsyncSession,
    ctx: AgentContext,
    caller: ChatCaller,
    conversation: Conversation,
    user_message: Message,
) -> None:
    """Une ligne `agent_action_log` par étape du tour (rattachée au message de l'utilisateur)."""
    if not ctx.steps:
        return
    for step in ctx.steps:
        session.add(
            AgentActionLog(
                conversation_id=conversation.id,
                message_id=user_message.id,
                request_id=get_request_id(),
                agent=step.agent,
                step_type=step.step_type,
                tool_name=step.tool_name,
                tool_kind=step.tool_kind,
                call_id=step.call_id,
                arguments=step.arguments,
                result=step.result,
                result_summary=step.result_summary,
                status=step.status,
                error_code=step.error_code,
                duration_ms=max(step.duration_ms, 0),
                model_name=step.model_name,
                prompt_version=step.prompt_version,
                tokens_in=step.tokens_in,
                tokens_out=step.tokens_out,
                actor_type="candidate" if caller.user is not None else "visitor",
                actor_user_id=caller.user.id if caller.user is not None else None,
                visitor_session_id=caller.visitor.id if caller.visitor else None,
            )
        )
    await session.commit()
    ctx.steps.clear()


_responder: ChatResponder | None = None


def set_chat_responder(responder: ChatResponder | None) -> None:
    """Force un répondeur. `None` rétablit la sélection selon les réglages."""
    global _responder
    _responder = responder


def get_chat_responder(settings: Settings | None = None) -> ChatResponder:
    if _responder is not None:
        return _responder
    settings = settings if settings is not None else get_settings()
    return GraphResponder(settings)
