"""Deux connexions réelles en même temps : verrous des demandes et des lignes.

Les données sont validées en base (pas de transaction annulée) : le schéma est remis à zéro à la
fin du module.
"""

from __future__ import annotations

import asyncio
import uuid
from collections.abc import AsyncIterator, Iterator

import pytest
from sqlalchemy.ext.asyncio import (
    AsyncConnection,
    AsyncSession,
    async_sessionmaker,
    create_async_engine,
)
from sqlalchemy.pool import NullPool

from app.core.errors import AppError, ErrorCode
from app.core.security import CurrentUser, Role
from app.schemas.equivalences import EquivalenceCreate, LineDecisionIn
from app.services.equivalences import requests as svc
from tests.conftest import make_settings, reset_schema
from tests.equivalences.helpers import Scene, ScriptedLlm

pytestmark = pytest.mark.db


@pytest.fixture(scope="module", autouse=True)
def _clean(test_db_schema: str) -> Iterator[None]:
    yield
    reset_schema()


@pytest.fixture
async def db_conn(api_migrated: str) -> AsyncIterator[AsyncConnection]:
    """Comme la fixture commune, mais le test valide lui-même la transaction."""
    engine = create_async_engine(api_migrated, poolclass=NullPool)
    async with engine.connect() as conn:
        await conn.begin()
        yield conn
    await engine.dispose()


@pytest.fixture
async def sessions(api_migrated: str) -> AsyncIterator[async_sessionmaker[AsyncSession]]:
    engine = create_async_engine(api_migrated, poolclass=NullPool)
    yield async_sessionmaker(engine, expire_on_commit=False)
    await engine.dispose()


async def together(sessions, *calls) -> list:
    async def run(call):
        async with sessions() as session:
            return await call(session)

    return await asyncio.gather(*(run(c) for c in calls), return_exceptions=True)


async def test_une_seule_decision_et_une_seule_demande(scene: Scene, sessions) -> None:
    rid = await scene.submitted()
    await scene.worker(ScriptedLlm())
    await scene.move(rid, "under_review", scene.lead)
    [line] = (await scene.get(rid, "/lines", scene.lead)).json()["items"]
    await scene.conn.commit()

    w = scene.world
    lead = CurrentUser(id=w.lead_a, roles=frozenset({Role.IIT_ACADEMIC_LEAD}), institution_id=w.iit)
    decision = LineDecisionIn(decision="accepted")

    def decide(session: AsyncSession):
        return svc.decide_line(session, lead, uuid.UUID(rid), uuid.UUID(line["id"]), decision)

    results = await together(sessions, decide, decide)
    errors = [r for r in results if isinstance(r, AppError)]
    assert len(errors) == 1 and errors[0].code == ErrorCode.INVALID_STATUS_TRANSITION, results

    candidate = CurrentUser(id=w.candidate, roles=frozenset({Role.CANDIDATE}))
    settings = make_settings()
    async with sessions() as session:
        await svc.transition(session, settings, lead, uuid.UUID(rid), "approved", None)
    data = EquivalenceCreate.model_validate(
        {
            "target_programme_id": str(w.programme),
            "target_level": 2,
            "origin": {"institution_name": "x", "programme_name": "y"},
        }
    )

    def create(session: AsyncSession):
        return svc.create(session, settings, candidate, data)

    results = await together(sessions, create, create)
    errors = [r for r in results if isinstance(r, AppError)]
    assert len(errors) == 1 and errors[0].details["reason"] == "active_request_exists", results
