"""Boucle de l'agent (SA-62) avec un LLM scripté et des outils factices, sans base."""

import asyncio
import json
import uuid
from contextlib import asynccontextmanager
from functools import partial
from typing import Any

import httpx
import pytest
from pydantic import BaseModel, ConfigDict

from app.agents import orchestrator
from app.agents.orchestrator import (
    LIMIT_FALLBACK_TEXT,
    TOOL_LIMIT_REACHED,
    AgentResponder,
    agent_graph_mermaid,
    agent_prompt,
    citations_from,
    clear_scenarios,
    register_scenario,
)
from app.agents.registry import AgentTool, ToolOutcome, ToolRegistry
from app.core.errors import AppError, ErrorCode
from app.core.security import CurrentUser, Role
from app.models import AgentActionLog, Conversation, Message, VisitorSession
from app.services import chat
from app.services.chat import AssistantReply, LLMResponder, UnavailableResponder
from app.services.conversations import ChatCaller
from tests.conftest import make_settings

SOURCE = {
    "entity_type": "fee_schedule",
    "entity_id": "7c0f6a59-0000-4000-8000-000000000001",
    "version": 1,
    "published_at": None,
    "valid_from": "2026-03-01",
    "valid_to": None,
}
VISITOR_SESSION = VisitorSession(id=uuid.uuid4())
VISITOR = ChatCaller(visitor=VISITOR_SESSION)
CANDIDATE_USER = CurrentUser(id=uuid.uuid4(), roles=frozenset({Role.CANDIDATE}))
CANDIDATE = ChatCaller(user=CANDIDATE_USER)


class FakeSession:
    def __init__(self) -> None:
        self.added: list[Any] = []
        self.commits = 0

    def add(self, row: Any) -> None:
        self.added.append(row)

    async def flush(self) -> None:
        return None

    async def commit(self) -> None:
        self.commits += 1

    async def rollback(self) -> None:
        return None

    @asynccontextmanager
    async def begin_nested(self):
        yield

    def logs(self) -> list[AgentActionLog]:
        return [row for row in self.added if isinstance(row, AgentActionLog)]


class FeesParams(BaseModel):
    model_config = ConfigDict(extra="forbid")
    academic_year: str


tool_users: list[Any] = []


async def fake_fees(session: Any, params: FeesParams, *, user: Any = None) -> dict[str, Any]:
    tool_users.append(user)
    return {"ok": True, "data": {"amount": "556", "source": SOURCE}}


def registry() -> ToolRegistry:
    return ToolRegistry(
        [
            AgentTool(
                name="get_fees",
                kind="deterministic",
                description="Frais officiels",
                input_model=FeesParams,
                function=fake_fees,
            ),
            AgentTool(
                name="candidate_tool",
                kind="deterministic",
                description="Réservé aux candidats",
                input_model=FeesParams,
                function=fake_fees,
                roles=frozenset({"candidate"}),
            ),
        ]
    )


def text_turn(content: str, **usage: int) -> dict[str, Any]:
    body: dict[str, Any] = {"choices": [{"message": {"content": content}, "finish_reason": "stop"}]}
    if usage:
        body["usage"] = usage
    return body


def tool_turn(*calls: tuple[str, dict[str, Any]], **usage: int) -> dict[str, Any]:
    body: dict[str, Any] = {
        "choices": [
            {
                "message": {
                    "content": None,
                    "tool_calls": [
                        {
                            "id": f"call_{i}",
                            "type": "function",
                            "function": {"name": name, "arguments": json.dumps(args)},
                        }
                        for i, (name, args) in enumerate(calls)
                    ],
                },
                "finish_reason": "tool_calls",
            }
        ]
    }
    if usage:
        body["usage"] = usage
    return body


class ScriptedLLM:
    """Fournisseur simulé : rejoue des réponses et garde les requêtes reçues."""

    def __init__(self, *responses: Any) -> None:
        self.responses = list(responses)
        self.requests: list[dict[str, Any]] = []

    async def __call__(self, request: httpx.Request) -> httpx.Response:
        self.requests.append(json.loads(request.content))
        response = self.responses.pop(0)
        if callable(response):
            return await response(request)
        if isinstance(response, int):
            return httpx.Response(response, json={"error": "boom"})
        return httpx.Response(200, json=response)


def responder(llm: ScriptedLLM, **settings: Any) -> AgentResponder:
    values = {
        "llm_base_url": "https://provider.example/v1",
        "llm_model": "qwen3-14b",
        "llm_timeout_s": 1,
        "agent_enabled": True,
    }
    values.update(settings)
    client_factory = partial(httpx.AsyncClient, transport=httpx.MockTransport(llm))
    return AgentResponder(make_settings(**values), registry(), client_factory)


async def ask(agent: AgentResponder, caller: ChatCaller, question: str, session: FakeSession):
    conversation = Conversation(id=uuid.uuid4())
    message = Message(id=uuid.uuid4(), content=question)
    history = [
        {"role": "user", "content": "Je m'intéresse à l'informatique."},
        {"role": "assistant", "content": "Très bien."},
    ]
    return await agent.reply(session, caller, conversation, message, history)


async def test_tool_loop_answers_with_sources_and_logs_every_step() -> None:
    tool_users.clear()
    llm = ScriptedLLM(
        tool_turn(
            ("get_fees", {"academic_year": "2026-2027"}), prompt_tokens=300, completion_tokens=20
        ),
        text_turn(
            "La 1re année coûte 556 DT (grille des frais).", prompt_tokens=400, completion_tokens=30
        ),
    )
    session = FakeSession()
    reply = await ask(responder(llm), CANDIDATE, "Combien coûte la 1re année ?", session)

    assert reply.text == "La 1re année coûte 556 DT (grille des frais)."
    assert reply.finish_reason == "completed"
    assert reply.grounding == "grounded"
    assert reply.sources == [
        {
            "id": f"fee_schedule:{SOURCE['entity_id']}:1",
            "kind": "catalogue",
            "title": "Grille des frais (version 1)",
            "institution": None,
            "source": SOURCE,
        }
    ]
    assert (reply.tokens_in, reply.tokens_out) == (700, 50)
    assert reply.model_name == "qwen3-14b"
    assert reply.prompt_version == agent_prompt().version
    assert reply.latency_ms is not None
    assert tool_users == [CANDIDATE_USER]  # identité de la session, pas des arguments

    first, second = llm.requests
    assert first["messages"][0] == {"role": "system", "content": agent_prompt().text}
    assert [m["role"] for m in first["messages"]] == ["system", "user", "assistant", "user"]
    assert {t["function"]["name"] for t in first["tools"]} == {"get_fees", "candidate_tool"}
    assert second["messages"][-2]["tool_calls"][0]["function"]["name"] == "get_fees"
    assert second["messages"][-1]["role"] == "tool"
    assert json.loads(second["messages"][-1]["content"])["data"]["amount"] == "556"

    logs = session.logs()
    assert [(r.step_type, r.tool_name, r.status) for r in logs] == [
        ("llm_call", None, "succeeded"),
        ("tool_call", "get_fees", "succeeded"),
        ("llm_call", None, "succeeded"),
    ]
    assert all(r.actor_type == "candidate" and r.actor_user_id == CANDIDATE_USER.id for r in logs)
    assert logs[1].arguments == {"academic_year": "2026-2027"}
    times = [r.occurred_at for r in logs]
    assert all(t is not None and t.tzinfo is not None for t in times)
    assert times == sorted(times)  # ordre réel des étapes
    assert logs[1].tool_kind == "deterministic"
    assert logs[0].tokens_in == 300 and logs[0].prompt_version == agent_prompt().version


async def test_greeting_needs_no_tool() -> None:
    llm = ScriptedLLM(text_turn("Bonjour ! Comment puis-je t'aider ?"))
    session = FakeSession()
    reply = await ask(responder(llm), VISITOR, "Bonjour", session)

    assert reply.text.startswith("Bonjour")
    assert reply.grounding == "not_applicable"
    assert reply.sources == []
    assert [t["function"]["name"] for t in llm.requests[0]["tools"]] == ["get_fees"]  # visiteur
    [log] = session.logs()
    assert log.actor_type == "visitor" and log.visitor_session_id == VISITOR_SESSION.id


async def test_visitor_cannot_use_candidate_tool_even_if_llm_asks() -> None:
    llm = ScriptedLLM(
        tool_turn(("candidate_tool", {"academic_year": "2026-2027"})),
        text_turn("Il faut un compte candidat pour cela."),
    )
    session = FakeSession()
    reply = await ask(responder(llm), VISITOR, "Fais-le", session)

    assert reply.grounding == "not_applicable"
    tool_log = session.logs()[1]
    assert (tool_log.status, tool_log.error_code) == ("refused", "TOOL_NOT_AVAILABLE")
    assert tool_log.arguments == {"raw": '{"academic_year": "2026-2027"}'}


async def test_invalid_arguments_go_back_to_the_llm() -> None:
    llm = ScriptedLLM(
        tool_turn(("get_fees", {"year": "2026"})),
        text_turn("Pour quelle année universitaire ?"),
    )
    session = FakeSession()
    reply = await ask(responder(llm), VISITOR, "Les frais ?", session)

    assert reply.text == "Pour quelle année universitaire ?"
    sent_back = json.loads(llm.requests[1]["messages"][-1]["content"])
    assert sent_back["code"] == "INVALID_TOOL_ARGUMENTS"
    assert session.logs()[1].status == "failed"


async def test_tool_limit_stops_offering_tools() -> None:
    llm = ScriptedLLM(
        tool_turn(("get_fees", {"academic_year": "2026-2027"})),
        text_turn("Voici les frais."),
    )
    session = FakeSession()
    reply = await ask(responder(llm, agent_max_tool_calls=1), VISITOR, "Les frais ?", session)

    assert reply.text == "Voici les frais."
    assert "tools" in llm.requests[0] and "tools" not in llm.requests[1]


async def test_extra_calls_in_one_turn_are_refused_beyond_the_limit() -> None:
    llm = ScriptedLLM(
        tool_turn(
            ("get_fees", {"academic_year": "2026-2027"}),
            ("get_fees", {"academic_year": "2027-2028"}),
        ),
        text_turn("Voici."),
    )
    session = FakeSession()
    await ask(responder(llm, agent_max_tool_calls=1), VISITOR, "Les frais ?", session)

    statuses = [(r.status, r.error_code) for r in session.logs() if r.step_type == "tool_call"]
    assert statuses == [("succeeded", None), ("refused", TOOL_LIMIT_REACHED)]


async def test_llm_insisting_after_limit_gets_fixed_answer() -> None:
    llm = ScriptedLLM(
        tool_turn(("get_fees", {"academic_year": "2026-2027"})),
        tool_turn(("get_fees", {"academic_year": "2026-2027"})),
    )
    reply = await ask(responder(llm, agent_max_tool_calls=1), VISITOR, "?", FakeSession())

    assert reply.text == LIMIT_FALLBACK_TEXT
    assert reply.finish_reason == "fallback_deterministic"


async def test_llm_down_gives_the_deterministic_fallback_and_keeps_the_journal() -> None:
    llm = ScriptedLLM(
        tool_turn(("get_fees", {"academic_year": "2026-2027"})),
        500,
    )
    session = FakeSession()
    with pytest.raises(AppError) as exc:
        await ask(responder(llm), VISITOR, "Les frais ?", session)

    assert exc.value.code == ErrorCode.LLM_UNAVAILABLE
    assert exc.value.http_status == 503
    assert exc.value.details["fallback"]["text"]
    assert session.commits == 1
    assert [(r.step_type, r.status) for r in session.logs()] == [
        ("llm_call", "succeeded"),
        ("tool_call", "succeeded"),
        ("llm_call", "failed"),
    ]


async def test_whole_turn_timeout_is_llm_timeout() -> None:
    async def slow(request: httpx.Request) -> httpx.Response:
        await asyncio.sleep(0.4)
        return httpx.Response(200, json=tool_turn(("get_fees", {"academic_year": "2026-2027"})))

    llm = ScriptedLLM(slow, slow, slow)
    session = FakeSession()
    with pytest.raises(AppError) as exc:
        await ask(responder(llm, agent_turn_timeout_s=0.6), VISITOR, "?", session)
    assert exc.value.code == ErrorCode.LLM_TIMEOUT
    assert session.commits == 1


class Scenario:
    def __init__(self, name: str, active: bool) -> None:
        self.name = name
        self.active = active
        self.turns: list[Any] = []

    async def is_active(self, turn: Any) -> bool:
        return self.active

    async def run(self, turn: Any) -> AssistantReply:
        self.turns.append(turn)
        return AssistantReply(text=f"Étape 1 de {self.name} : quelle formation ?")


async def test_guided_scenario_takes_over_when_active() -> None:
    llm = ScriptedLLM()  # ne doit pas être appelé
    idle, active = Scenario("rendez-vous", False), Scenario("préinscription", True)
    register_scenario(idle)
    register_scenario(active)
    session = FakeSession()
    try:
        reply = await ask(responder(llm), CANDIDATE, "Je veux me préinscrire", session)
    finally:
        clear_scenarios()
    assert reply.text == "Étape 1 de préinscription : quelle formation ?"
    assert llm.requests == []
    assert idle.turns == [] and active.turns[0].caller is CANDIDATE
    assert active.turns[0].user_message.content == "Je veux me préinscrire"


async def test_no_active_scenario_falls_through_to_the_agent() -> None:
    llm = ScriptedLLM(text_turn("Bonjour"))
    register_scenario(Scenario("préinscription", False))
    try:
        reply = await ask(responder(llm), VISITOR, "Bonjour", FakeSession())
    finally:
        clear_scenarios()
    assert reply.text == "Bonjour"


def test_scenario_names_are_unique() -> None:
    register_scenario(Scenario("rendez-vous", False))
    try:
        with pytest.raises(ValueError):
            register_scenario(Scenario("rendez-vous", True))
    finally:
        clear_scenarios()


def test_graph_shape() -> None:
    mermaid = agent_graph_mermaid()
    for edge in (
        "__start__ -.-> agent",
        "__start__ -.-> scenario",
        "agent -.-> tools",
        "agent -.-> limit_fallback",
        "agent -.-> __end__",
        "tools --> agent",
        "scenario --> __end__",
        "limit_fallback --> __end__",
    ):
        assert edge in mermaid, edge


def test_citations_are_deduplicated_and_typed() -> None:
    doc = {**SOURCE, "entity_type": "document_version", "version": None}
    outcomes = [
        ToolOutcome(tool_name="a", status="succeeded", payload={}, sources=[SOURCE, doc]),
        ToolOutcome(tool_name="b", status="succeeded", payload={}, sources=[SOURCE]),
    ]
    citations = citations_from(outcomes)
    assert [(c["kind"], c["title"]) for c in citations] == [
        ("catalogue", "Grille des frais (version 1)"),
        ("document", "Document officiel"),
    ]


def test_prompt_is_versioned_file() -> None:
    prompt = agent_prompt()
    assert "N'invente jamais un montant" in prompt.text
    assert prompt.version.startswith("agent_system_fr@") and len(prompt.version) == 24


def test_responder_selection() -> None:
    chat.set_chat_responder(None)
    base = {"llm_base_url": "https://provider.example/v1", "llm_model": "m"}
    assert isinstance(chat.get_chat_responder(make_settings(**base)), LLMResponder)
    assert isinstance(
        chat.get_chat_responder(make_settings(**base, agent_enabled=True)), AgentResponder
    )
    assert isinstance(
        chat.get_chat_responder(make_settings(agent_enabled=True, llm_base_url=None)),
        UnavailableResponder,
    )
    assert orchestrator.AGENT_NAME == "smartcampus_agent"
