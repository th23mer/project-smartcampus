"""Tests du registre d'outils de l'agent (SA-62), sans base de données."""

import json
import uuid
from contextlib import asynccontextmanager
from typing import Any

from pydantic import BaseModel, ConfigDict, Field

from app.agents.registry import (
    INVALID_TOOL_ARGUMENTS,
    TOOL_FAILED,
    TOOL_NOT_AVAILABLE,
    AgentTool,
    ToolRegistry,
    collect_sources,
    default_registry,
)
from app.core.errors import AppError, ErrorCode
from app.core.security import CurrentUser, Role
from app.models import VisitorSession
from app.services.conversations import ChatCaller

SOURCE = {
    "entity_type": "fee_schedule",
    "entity_id": "7c0f6a59-0000-4000-8000-000000000001",
    "version": 1,
    "published_at": None,
    "valid_from": None,
    "valid_to": None,
}

VISITOR = ChatCaller(visitor=VisitorSession(id=uuid.uuid4()))
CANDIDATE_USER = CurrentUser(id=uuid.uuid4(), roles=frozenset({Role.CANDIDATE}))
CANDIDATE = ChatCaller(user=CANDIDATE_USER)


class FakeSession:
    """Session minimale : compte les points de sauvegarde ouverts par le registre."""

    def __init__(self) -> None:
        self.savepoints = 0

    @asynccontextmanager
    async def begin_nested(self):
        self.savepoints += 1
        yield


class FeesParams(BaseModel):
    model_config = ConfigDict(extra="forbid")
    academic_year: str = Field(pattern=r"^\d{4}-\d{4}$")


calls: list[dict[str, Any]] = []


async def fake_fees(session: Any, params: FeesParams, *, user: CurrentUser | None = None) -> Any:
    calls.append({"params": params, "user": user})
    return {"ok": True, "data": {"items": [{"amount": "556", "source": SOURCE}], "source": SOURCE}}


async def year_required(session: Any, params: FeesParams, *, user: Any = None) -> Any:
    raise AppError(ErrorCode.ACADEMIC_YEAR_REQUIRED, details={"available": ["2026-2027"]})


async def crashes(session: Any, params: FeesParams, *, user: Any = None) -> Any:
    raise RuntimeError("base indisponible")


class SearchOut(BaseModel):
    results: list[dict[str, Any]]


async def returns_model(session: Any, params: FeesParams, *, user: Any = None) -> SearchOut:
    return SearchOut(results=[{"code": "ING-INFO", "source": SOURCE}])


def tool(name: str, function: Any, **kw: Any) -> AgentTool:
    return AgentTool(
        name=name,
        kind="deterministic",
        description=f"Outil {name}",
        input_model=FeesParams,
        function=function,
        **kw,
    )


def registry(*tools: AgentTool) -> ToolRegistry:
    return ToolRegistry(tools or [tool("get_fees", fake_fees)])


async def test_valid_call_runs_tool_with_session_identity() -> None:
    calls.clear()
    session = FakeSession()
    outcome = await registry().execute(
        session, CANDIDATE, "get_fees", '{"academic_year": "2026-2027"}'
    )

    assert outcome.status == "succeeded"
    assert outcome.error_code is None
    assert outcome.payload["ok"] is True
    assert outcome.arguments == {"academic_year": "2026-2027"}
    assert outcome.sources == [SOURCE]  # dédoublonnée
    assert calls[0]["user"] is CANDIDATE_USER
    assert session.savepoints == 1
    assert json.loads(outcome.content_for_llm())["data"]["items"][0]["amount"] == "556"


async def test_identity_in_arguments_is_rejected_not_used() -> None:
    outcome = await registry().execute(
        FakeSession(),
        CANDIDATE,
        "get_fees",
        json.dumps({"academic_year": "2026-2027", "user_id": str(uuid.uuid4())}),
    )
    assert outcome.status == "failed"
    assert outcome.error_code == INVALID_TOOL_ARGUMENTS


async def test_unknown_tool_is_refused() -> None:
    outcome = await registry().execute(FakeSession(), CANDIDATE, "delete_everything", "{}")
    assert outcome.status == "refused"
    assert outcome.payload == {
        "ok": False,
        "code": TOOL_NOT_AVAILABLE,
        "message": "L'outil « delete_everything » n'est pas disponible.",
        "details": None,
    }


async def test_role_filter_hides_and_refuses_candidate_tools() -> None:
    reg = registry(
        tool("get_fees", fake_fees),
        tool("candidate_only", fake_fees, roles=frozenset({"candidate"})),
    )
    assert [t.name for t in reg.available_for(VISITOR)] == ["get_fees"]
    assert [s["function"]["name"] for s in reg.schemas_for(CANDIDATE)] == [
        "get_fees",
        "candidate_only",
    ]
    session = FakeSession()
    outcome = await reg.execute(session, VISITOR, "candidate_only", '{"academic_year":"2026-2027"}')
    assert outcome.status == "refused"
    assert session.savepoints == 0  # l'outil n'a pas été exécuté


async def test_invalid_json_and_non_object_arguments() -> None:
    for raw in ("{pas du json", "[1, 2]"):
        outcome = await registry().execute(FakeSession(), CANDIDATE, "get_fees", raw)
        assert outcome.status == "failed"
        assert outcome.error_code == INVALID_TOOL_ARGUMENTS


async def test_validation_error_lists_fields() -> None:
    outcome = await registry().execute(
        FakeSession(), CANDIDATE, "get_fees", '{"academic_year": "l\'an prochain"}'
    )
    assert outcome.status == "failed"
    assert outcome.payload["details"][0]["field"] == "academic_year"


async def test_business_error_is_returned_to_the_agent() -> None:
    reg = registry(tool("get_fees", year_required))
    outcome = await reg.execute(FakeSession(), VISITOR, "get_fees", '{"academic_year":"2026-2027"}')
    assert outcome.status == "succeeded"
    assert outcome.error_code == "ACADEMIC_YEAR_REQUIRED"
    assert outcome.payload["ok"] is False
    assert outcome.payload["details"] == {"available": ["2026-2027"]}
    assert outcome.sources == []


async def test_crash_is_contained() -> None:
    reg = registry(tool("get_fees", crashes))
    outcome = await reg.execute(FakeSession(), VISITOR, "get_fees", '{"academic_year":"2026-2027"}')
    assert outcome.status == "failed"
    assert outcome.error_code == TOOL_FAILED
    assert "base indisponible" not in outcome.content_for_llm()


async def test_pydantic_output_is_wrapped() -> None:
    reg = registry(tool("search", returns_model))
    outcome = await reg.execute(FakeSession(), VISITOR, "search", '{"academic_year":"2026-2027"}')
    assert outcome.payload == {
        "ok": True,
        "data": {"results": [{"code": "ING-INFO", "source": SOURCE}]},
    }
    assert outcome.sources == [SOURCE]


def test_duplicate_tool_names_are_rejected() -> None:
    try:
        registry(tool("get_fees", fake_fees), tool("get_fees", crashes))
    except ValueError as exc:
        assert "get_fees" in str(exc)
    else:
        raise AssertionError("doublon accepté")


def test_collect_sources_ignores_incomplete_cards() -> None:
    assert collect_sources({"source": {"entity_type": "x"}, "items": [{"source": None}]}) == []


def test_default_registry_declares_catalogue_tools() -> None:
    reg = default_registry()
    assert reg.names == [
        "get_fees",
        "get_admission_conditions",
        "check_eligibility",
        "search_catalogue",
        "explore_paths_from",
    ]
    for agent_tool in reg.available_for(VISITOR):
        schema = agent_tool.llm_schema()
        assert schema["type"] == "function"
        assert schema["function"]["parameters"]["type"] == "object"
        assert "title" not in schema["function"]["parameters"]
        assert agent_tool.effect == "read"


def test_default_registry_applies_allow_list() -> None:
    reg = default_registry(allowed={"get_fees", "search_catalogue", "inconnu"})
    assert reg.names == ["get_fees", "search_catalogue"]
