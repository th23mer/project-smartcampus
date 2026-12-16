from types import SimpleNamespace as Obj
from unittest.mock import AsyncMock
from uuid import uuid4

import pytest
from pydantic import ValidationError

from app.api.v1 import equivalences as eq
from app.core.errors import AppError
from app.services.equivalence_matching import compare
from app.tools import orientation
from app.tools.orientation_config import TOOLS


def test_tools():
    assert set(TOOLS) == {
        "search_catalogue",
        "explore_paths_from",
        "check_eligibility",
        "get_fees",
        "get_admission_conditions",
    }


async def test_personalisation(monkeypatch):
    hit = Obj(programme_id=uuid4(), code="GI")
    search = AsyncMock(return_value=Obj(results=[hit]))
    monkeypatch.setattr(orientation, "TOOLS", {"search_catalogue": search})
    profile = Obj(interests=["Informatique", "Logiciel"], goals=None)
    assert await orientation.discover(None, profile) == [(hit, {"Informatique", "Logiciel"})]


def test_grade():
    with pytest.raises(ValidationError):
        eq.Origin(origin_subject_label="SQL", origin_grade=21)


async def test_private(monkeypatch):
    monkeypatch.setattr(eq.candidate_profile, "get_mine", AsyncMock(return_value=Obj(id=uuid4())))
    session = Obj(scalar=AsyncMock(return_value=None))
    with pytest.raises(AppError):
        await eq.owned(session, Obj(roles={"candidate"}), uuid4())
    session.scalar.assert_awaited_once()


def test_matching():
    res = compare(
        [dict(id=1, name="Reseaux", hours=20)],
        [dict(id=2, name="Réseaux", hours=40), dict(id=3, name="Réseaux")],
    )
    assert res["rate"] == 50
    assert res["lines"][0]["origin"] is None
    assert res["decision"] is None


def test_no_text_overlap():
    assert (
        compare([dict(id=1, name="Compta", credits=3)], [dict(id=2, name="Python", credits=3)])[
            "rate"
        ]
        == 0
    )


async def test_report(monkeypatch):
    item = Obj(id=uuid4(), origin_subject_label="SQL", origin_credits=3, origin_hours=15)
    req = Obj(target_curriculum_id=uuid4(), target_level=1)
    line = Obj(id=uuid4(), ects_credits=3, hours_total=30)
    subject = Obj(id=uuid4(), name_fr="SQL", description_fr=None, learning_outcomes_fr=None)
    monkeypatch.setattr(eq, "owned", AsyncMock(return_value=(req, [item])))
    monkeypatch.setattr(eq, "targets", AsyncMock(return_value=[(line, subject)]))
    report = await eq.report(uuid4(), None, None)
    assert "91.67 %" in report and "Avis motivé" in report
