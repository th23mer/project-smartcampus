"""Tests de la construction du contexte conversationnel (SA-37)."""

import json
import uuid
from copy import deepcopy

import httpx
import pytest
from sqlalchemy.ext.asyncio import AsyncSession

from app.agents.conversation_context import SYSTEM_INSTRUCTION, build_conversation_context
from app.agents.llm import generate_reply
from app.core.errors import AppError, ErrorCode
from app.models import Conversation, Message
from app.services import chat
from app.services.conversations import ChatCaller
from tests.conftest import make_settings

SYSTEM = {"role": "system", "content": SYSTEM_INSTRUCTION}
NEW_USER = {"role": "user", "content": "Et les tarifs ?"}


@pytest.fixture
def history() -> list[dict[str, str]]:
    return [
        {"role": "user", "content": "Bonjour"},
        {"role": "assistant", "content": "Comment puis-je vous aider ?"},
        {"role": "user", "content": "Je cherche une formation."},
    ]


def test_empty_history():
    result = build_conversation_context([], NEW_USER["content"], max_history_messages=3)

    assert result == [SYSTEM, NEW_USER]


def test_limited_history(history):
    result = build_conversation_context(history, NEW_USER["content"], max_history_messages=2)

    assert result == [SYSTEM, history[1], history[2], NEW_USER]


def test_zero_history_limit(history):
    result = build_conversation_context(history, NEW_USER["content"], max_history_messages=0)

    assert result == [SYSTEM, NEW_USER]


def test_negative_history_limit(history):
    with pytest.raises(ValueError, match="max_history_messages"):
        build_conversation_context(history, NEW_USER["content"], max_history_messages=-1)


def test_message_order(history):
    result = build_conversation_context(history, NEW_USER["content"], max_history_messages=10)

    assert result == [SYSTEM, *history, NEW_USER]


def test_history_is_preserved(history):
    original = deepcopy(history)
    result = build_conversation_context(history, NEW_USER["content"], max_history_messages=3)

    assert history == original
    result[1]["content"] = "Message modifié"
    result.pop()
    assert history == original


async def test_generate_reply_sends_conversation_context():
    history = [
        {"role": "user", "content": "Quelle Licence proposez-vous en informatique ?"},
        {"role": "assistant", "content": "Une Licence en informatique est proposée."},
    ]
    follow_up = "Et combien de temps dure-t-elle ?"
    provider_reply = "Dans cet exemple, la Licence dure trois ans."
    settings = make_settings(
        llm_base_url="https://provider.example/v1",
        llm_model="test-model",
        llm_api_key=None,
        llm_timeout_s=2,
    )

    def provider(request: httpx.Request) -> httpx.Response:
        messages = json.loads(request.content)["messages"]
        assert messages == [SYSTEM, *history, {"role": "user", "content": follow_up}]
        return httpx.Response(200, json={"choices": [{"message": {"content": provider_reply}}]})

    turns = build_conversation_context(history, follow_up, max_history_messages=2)
    async with httpx.AsyncClient(transport=httpx.MockTransport(provider)) as client:
        assert await generate_reply(settings, turns, client) == provider_reply


@pytest.mark.parametrize("status", [200, 503, 504])
async def test_configured_chat_responder(monkeypatch, history, status):
    settings = make_settings(
        llm_base_url="https://provider.example/v1",
        llm_model="test-model",
        llm_probe_enabled=False,
        memory_context_messages=2,
    )
    message = Message(id=uuid.uuid4(), content=NEW_USER["content"])

    def provider(request: httpx.Request) -> httpx.Response:
        assert json.loads(request.content)["messages"] == [SYSTEM, *history[-2:], NEW_USER]
        if status == 504:
            raise httpx.ReadTimeout("provider timeout", request=request)
        return httpx.Response(status, json={"choices": [{"message": {"content": "Réponse"}}]})

    monkeypatch.setattr(
        chat, "AsyncClient", lambda: httpx.AsyncClient(transport=httpx.MockTransport(provider))
    )
    responder = chat.LLMResponder(settings)  # répondeur historique (SA-36), hors graphe
    async with AsyncSession() as session:
        if status == 200:
            reply = await responder.reply(session, ChatCaller(), Conversation(), message, history)
            assert reply.text == "Réponse"
            assert reply.model_name == "test-model"
            return

        with pytest.raises(AppError) as error:
            await responder.reply(session, ChatCaller(), Conversation(), message, history)
    if status == 503:
        assert error.value.code == ErrorCode.LLM_UNAVAILABLE
        assert error.value.headers == {"Retry-After": "30"}
        assert error.value.details["user_message_id"] == str(message.id)
        assert error.value.details["fallback"]["text"]
    else:
        assert error.value.code == ErrorCode.LLM_TIMEOUT
