"""Registre de l'agent (SA-62) sur les vrais outils catalogue et une vraie base."""

from __future__ import annotations

import json
import uuid
from datetime import date

import pytest

from app.agents.registry import default_registry
from app.core.security import CurrentUser, Role
from app.models import VisitorSession
from app.services.conversations import ChatCaller
from tests.api.conftest import World

pytestmark = pytest.mark.db

D = date(2026, 11, 17)
VISITOR = ChatCaller(visitor=VisitorSession(id=uuid.uuid4()))
CANDIDATE = ChatCaller(user=CurrentUser(id=uuid.uuid4(), roles=frozenset({Role.CANDIDATE})))


@pytest.fixture
async def fee(world: World):
    fee = await world.fee("2026-2027", "published")
    await world.commit()
    return fee


async def test_get_fees_through_registry_returns_data_and_source(world: World, db_session, fee):
    arguments = {
        "programme_code": world.programme_code,
        "academic_year": "2026-2027",
        "as_of": str(D),
    }
    outcome = await default_registry().execute(
        db_session, VISITOR, "get_fees", json.dumps(arguments)
    )

    assert outcome.status == "succeeded"
    assert outcome.payload["ok"] is True
    assert outcome.kind == "deterministic"
    assert str(fee.id) in {s["entity_id"] for s in outcome.sources}
    json.loads(outcome.content_for_llm())  # sérialisable pour le LLM


async def test_missing_year_reaches_the_agent_as_business_error(world: World, db_session, fee):
    arguments = {"programme_code": world.programme_code, "as_of": str(D)}
    outcome = await default_registry().execute(
        db_session, CANDIDATE, "get_fees", json.dumps(arguments)
    )

    assert outcome.status == "succeeded"
    assert outcome.error_code == "ACADEMIC_YEAR_REQUIRED"
    assert outcome.payload["details"] == {"available_academic_years": ["2026-2027"]}


async def test_unknown_programme_does_not_break_the_session(world: World, db_session, fee):
    registry = default_registry()
    bad = {"programme_code": "INCONNU", "academic_year": "2026-2027", "as_of": str(D)}
    first = await registry.execute(db_session, VISITOR, "get_fees", json.dumps(bad))
    assert first.error_code == "NOT_FOUND"

    good = {"programme_code": world.programme_code, "academic_year": "2026-2027", "as_of": str(D)}
    second = await registry.execute(db_session, VISITOR, "get_fees", json.dumps(good))
    assert second.payload["ok"] is True


async def test_search_catalogue_through_registry(world: World, db_session, fee):
    outcome = await default_registry().execute(
        db_session, VISITOR, "search_catalogue", json.dumps({"query": "informatique"})
    )
    assert outcome.status == "succeeded"
    assert outcome.payload["ok"] is True
    assert "results" in outcome.payload["data"]
