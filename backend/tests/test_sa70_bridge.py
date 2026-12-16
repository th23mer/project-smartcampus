from types import SimpleNamespace as Obj
from unittest.mock import AsyncMock
from uuid import uuid4

import pytest
from pydantic import ValidationError

from app.api.v1 import equivalence_documents as docs
from app.api.v1 import equivalences as eq
from app.core.errors import AppError


def test_parse():
    assert docs._TRANSCRIPT_LINE.fullmatch("Réseaux - 14,5/20 - 4 ECTS")
    with pytest.raises(ValidationError):
        docs.ExtractedSubject(subject="SQL", grade_out_of_20=21)


async def test_corrections_to_report(monkeypatch):
    key = uuid4()
    att = Obj(
        id=uuid4(),
        equivalence_request_id=key,
        attachment_type="grade_transcript",
        equivalence_corrections=None,
    )
    req = Obj(id=key, target_curriculum_id=uuid4(), target_level=1, transcript_attachment_id=att.id)
    user = Obj(id=uuid4(), roles={"candidate"})
    session = Obj(
        scalar=AsyncMock(return_value=req),
        scalars=AsyncMock(return_value=Obj(all=lambda: [])),
        commit=AsyncMock(),
    )
    monkeypatch.setattr(eq.candidate_profile, "get_mine", AsyncMock(return_value=Obj(id=uuid4())))
    owner = AsyncMock(return_value=(att, "draft"))
    for mod in (docs, eq):
        monkeypatch.setattr(mod, "_owned_attachment", owner)
    with pytest.raises(AppError):
        await eq.comparison(key, user, session)
    payload = docs.AttachmentCorrections(
        subjects=[docs.ExtractedSubject(subject="SQL", credits=4, grade_out_of_20=15, hours=25)]
    )
    await docs.save_equivalence_corrections(key, att.id, payload, user, session)
    a = eq.corrected_items(att)[0]
    assert a.id == eq.corrected_items(att)[0].id and a.origin_grade == 15
    subject = Obj(id=uuid4(), name_fr="SQL", description_fr=None, learning_outcomes_fr=None)
    row = Obj(id=uuid4(), hours_total=25, ects_credits=4)
    monkeypatch.setattr(eq, "targets", AsyncMock(return_value=[(row, subject)]))
    result = await eq.comparison(key, user, session)
    assert result["rate"] == 100 and result["decision"] is None
    assert "SQL" in await eq.report(key, user, session)
    session.commit.assert_awaited_once()


async def test_closed_draft(monkeypatch):
    monkeypatch.setattr(docs, "_owned_attachment", AsyncMock(return_value=(Obj(), "submitted")))
    with pytest.raises(AppError):
        await docs.save_equivalence_corrections(
            uuid4(), uuid4(), docs.AttachmentCorrections(), Obj(id=uuid4()), None
        )
