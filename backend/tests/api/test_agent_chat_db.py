"""Agent avec outils (SA-62) de bout en bout : route de chat, vrais outils, vraie base.

Seul le LLM est simulé (réponses scriptées au format Chat Completions de llama-server).
"""

from __future__ import annotations

import json
import uuid
from functools import partial
from typing import Any

import httpx
import pytest
from sqlalchemy import select

from app.agents.orchestrator import AgentResponder, agent_prompt
from app.models import AgentActionLog, Message
from app.services import chat
from tests.api.conftest import World
from tests.api.e3_helpers import send, visitor_with_messages
from tests.conftest import make_settings

pytestmark = pytest.mark.db


class ScriptedLLM:
    def __init__(self, *responses: dict[str, Any] | int) -> None:
        self.responses = list(responses)
        self.requests: list[dict[str, Any]] = []

    async def __call__(self, request: httpx.Request) -> httpx.Response:
        self.requests.append(json.loads(request.content))
        response = self.responses.pop(0)
        if isinstance(response, int):
            return httpx.Response(response, json={"error": "indisponible"})
        return httpx.Response(200, json=response)


def tool_turn(name: str, arguments: dict[str, Any]) -> dict[str, Any]:
    call = {
        "id": "call_0",
        "type": "function",
        "function": {"name": name, "arguments": json.dumps(arguments)},
    }
    return {
        "choices": [{"message": {"content": None, "tool_calls": [call]}, "finish_reason": "tool"}],
        "usage": {"prompt_tokens": 900, "completion_tokens": 25},
    }


def text_turn(content: str) -> dict[str, Any]:
    return {
        "choices": [{"message": {"content": content}, "finish_reason": "stop"}],
        "usage": {"prompt_tokens": 1100, "completion_tokens": 40},
    }


@pytest.fixture
def agent():
    def install(llm: ScriptedLLM) -> None:
        settings = make_settings(
            llm_base_url="https://provider.example/v1",
            llm_model="qwen3-14b",
            agent_enabled=True,
        )
        client_factory = partial(httpx.AsyncClient, transport=httpx.MockTransport(llm))
        chat.set_chat_responder(AgentResponder(settings, client_factory=client_factory))

    yield install
    chat.set_chat_responder(None)


@pytest.fixture
async def fee(world: World):
    row = await world.fee("2026-2027", "published", tuition="556", registration="0")
    await world.commit()
    return row


async def test_fees_question_is_answered_from_the_tool(api, db_session, world: World, fee, agent):
    llm = ScriptedLLM(
        tool_turn(
            "get_fees", {"programme_code": world.programme_code, "academic_year": "2026-2027"}
        ),
        text_turn("La 1re année coûte 556 TND (grille des frais 2026-2027)."),
    )
    agent(llm)
    _, conv = await visitor_with_messages(api, ())

    r = await send(api, conv, "Combien coûtent les études en 2026-2027 ?")

    assert r.status_code == 200, r.text
    answer = r.json()["assistant_message"]
    assert answer["text"] == "La 1re année coûte 556 TND (grille des frais 2026-2027)."
    [citation] = [c for c in answer["citations"] if c["source"]["entity_type"] == "fee_schedule"]
    assert citation["source"]["entity_id"] == str(fee.id)
    assert citation["kind"] == "catalogue"

    # Le résultat réel de get_fees (base) a bien été renvoyé au LLM.
    tool_message = llm.requests[1]["messages"][-1]
    assert tool_message["role"] == "tool"
    assert json.loads(tool_message["content"])["ok"] is True

    stored = await db_session.scalar(
        select(Message).where(
            Message.conversation_id == uuid.UUID(conv), Message.role == "assistant"
        )
    )
    assert stored.grounding == "grounded"
    assert stored.prompt_version == agent_prompt().version
    assert (stored.tokens_in, stored.tokens_out) == (2000, 65)
    assert stored.model_name == "qwen3-14b"

    logs = (
        await db_session.scalars(
            select(AgentActionLog)
            .where(AgentActionLog.conversation_id == uuid.UUID(conv))
            .order_by(AgentActionLog.occurred_at, AgentActionLog.step_type)
        )
    ).all()
    assert sorted((log.step_type, log.tool_name, log.status) for log in logs) == [
        ("llm_call", None, "succeeded"),
        ("llm_call", None, "succeeded"),
        ("tool_call", "get_fees", "succeeded"),
    ]
    assert all(log.actor_type == "visitor" and log.visitor_session_id for log in logs)
    assert all(log.message_id is not None for log in logs)


async def test_missing_year_leads_to_a_question(api, db_session, world: World, fee, agent):
    llm = ScriptedLLM(
        tool_turn("get_fees", {"programme_code": world.programme_code}),
        text_turn("Pour quelle année universitaire ? Disponible : 2026-2027."),
    )
    agent(llm)
    _, conv = await visitor_with_messages(api, ())

    r = await send(api, conv, "Combien coûtent les études ?")

    assert r.status_code == 200, r.text
    sent_back = json.loads(llm.requests[1]["messages"][-1]["content"])
    assert sent_back["code"] == "ACADEMIC_YEAR_REQUIRED"
    assert sent_back["details"]["available_academic_years"] == ["2026-2027"]
    assert r.json()["assistant_message"]["citations"] == []


async def test_llm_down_keeps_fallback_and_journal(api, db_session, world: World, fee, agent):
    llm = ScriptedLLM(503)
    agent(llm)
    _, conv = await visitor_with_messages(api, ())

    r = await send(api, conv, "Bonjour")

    assert r.status_code == 503, r.text
    assert r.json()["error"]["details"]["fallback"]["text"]
    [log] = (
        await db_session.scalars(
            select(AgentActionLog).where(AgentActionLog.conversation_id == uuid.UUID(conv))
        )
    ).all()
    assert (log.step_type, log.status, log.error_code) == ("llm_call", "failed", "LLM_UNAVAILABLE")
