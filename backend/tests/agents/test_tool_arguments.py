"""SA-62 : normalisation des arguments proposés par le LLM (mesure Qwen3-14B du 19/12)."""

from __future__ import annotations

import pytest
from pydantic import ValidationError
from sqlalchemy import select
from sqlalchemy.ext.asyncio import AsyncSession

from app.agents.arguments import (
    normalize_arguments,
    normalize_bac_section,
    normalize_code,
    normalize_subject,
    resolve_programme_code,
)
from app.agents.tools_registry import execute_tool
from app.models import Institution, Programme
from app.models.enums import BAC_SECTION, BAC_SUBJECT_KEY
from app.tools.catalogue_tools import CheckEligibilityInput
from tests.agents.test_agent_graph import make_ctx
from tests.api.conftest import World

# --- Fonctions pures -----------------------------------------------------------------------------


@pytest.mark.parametrize(
    ("raw", "expected"),
    [
        ("sciences expérimentales", "sciences_experimentales"),  # mesure E2
        ("Sciences Expérimentales", "sciences_experimentales"),
        ("technique", "sciences_techniques"),  # mesure E3
        ("Bac Technique", "sciences_techniques"),
        ("maths", "mathematiques"),
        ("Mathématiques", "mathematiques"),
        ("informatique", "sciences_informatique"),
        ("éco-gestion", "economie_gestion"),
        ("Lettres", "lettres"),
    ],
)
def test_bac_section_spellings(raw: str, expected: str) -> None:
    assert normalize_bac_section(raw) == expected


def test_every_official_section_is_kept() -> None:
    for section in BAC_SECTION:
        assert normalize_bac_section(section) == section
    for subject in BAC_SUBJECT_KEY:
        assert normalize_subject(subject) == subject


def test_unknown_values_are_left_for_validation() -> None:
    assert normalize_bac_section("bac martien") == "bac martien"
    assert normalize_subject("astrologie") == "astrologie"
    assert normalize_bac_section(None) is None


@pytest.mark.parametrize(
    ("raw", "expected"),
    [("lic-info", "LIC-INFO"), (" lic info ", "LIC-INFO"), ("ing_civil", "ING-CIVIL")],
)
def test_code_spellings(raw: str, expected: str) -> None:
    assert normalize_code(raw) == expected


def test_profile_is_normalized_and_validates() -> None:
    raw = {
        "programme_code": "prepa",
        "academic_year": "2026-2027",
        "profile": {
            "applicant_category": "new_bachelor",
            "entry_level": 1,
            "bac_section": "sciences expérimentales",
            "bac_average": "12,5",
            "subject_grades": {"Maths": "15", "physique": 12, "SVT": "13,75"},
        },
    }
    with pytest.raises(ValidationError):  # avant SA-62 : appel rejeté (INVALID_ARGUMENTS)
        CheckEligibilityInput.model_validate(raw)
    fixed = normalize_arguments(raw)
    params = CheckEligibilityInput.model_validate(fixed)
    assert params.programme_code == "PREPA"
    assert params.profile.bac_section == "sciences_experimentales"
    assert str(params.profile.bac_average) == "12.5"
    assert set(params.profile.subject_grades) == {"mathematiques", "physique", "sciences_vie_terre"}
    assert raw["profile"]["bac_section"] == "sciences expérimentales"  # l'entrée n'est pas modifiée


def test_same_subject_written_twice_is_rejected() -> None:
    raw = {
        "programme_code": "prepa",
        "academic_year": "2026-2027",
        "profile": {
            "applicant_category": "new_bachelor",
            "entry_level": 1,
            "subject_grades": {"Maths": "8", "mathematiques": "15"},
        },
    }
    fixed = normalize_arguments(raw)
    assert fixed["profile"]["subject_grades"] == {"Maths": "8", "mathematiques": "15"}
    with pytest.raises(ValidationError, match="Maths"):
        CheckEligibilityInput.model_validate(fixed)


# --- Préfixe d'établissement (base réelle) -----------------------------------------------------


@pytest.mark.db
async def test_institution_prefix_is_removed_when_unambiguous(
    db_session: AsyncSession, world: World
) -> None:
    # Mesure F4 / P2 : « IIT-PREPA » au lieu de « PREPA ».
    args = {"programme_code": f"T{world.tag}-{world.programme_code}"}
    resolved = await resolve_programme_code(db_session, args)
    assert resolved["programme_code"] == world.programme_code


@pytest.mark.db
async def test_prefix_of_another_institution_is_kept(
    db_session: AsyncSession, world: World
) -> None:
    # « ISB-PREPA » ne doit pas donner la PREPA de l'IIT.
    owner = await db_session.scalar(
        select(Institution.code)
        .join(Programme, Programme.institution_id == Institution.id)
        .where(Programme.code == world.programme_code)
    )
    other = await db_session.scalar(select(Institution.code).where(Institution.code != owner))
    assert other is not None
    args = {"programme_code": f"{other}-{world.programme_code}"}
    assert await resolve_programme_code(db_session, args) == args


@pytest.mark.db
async def test_real_codes_and_unknown_prefixes_are_kept(
    db_session: AsyncSession, world: World
) -> None:
    # `ISB-<tag>` est un vrai code de formation : il ne doit pas être raccourci.
    real = {"programme_code": f"ISB-{world.tag}"}
    assert await resolve_programme_code(db_session, real) == real
    # Préfixe qui n'est pas un établissement : rien n'est deviné.
    unknown = {"programme_code": f"XYZ-{world.programme_code}"}
    assert await resolve_programme_code(db_session, unknown) == unknown
    assert await resolve_programme_code(db_session, {"programme_code": "NOPE-NOPE"}) == {
        "programme_code": "NOPE-NOPE"
    }


@pytest.mark.db
async def test_execute_tool_accepts_the_model_spellings(
    db_session: AsyncSession, world: World
) -> None:
    ctx = make_ctx(session=db_session)
    outcome = await execute_tool(
        "check_eligibility",
        {
            "programme_code": f"t{world.tag}-{world.programme_code.lower()}",
            "academic_year": "2026-2027",
            "profile": {
                "applicant_category": "new_bachelor",
                "entry_level": 1,
                "bac_section": "technique",
                "bac_average": "13",
            },
        },
        ctx.caller,
    )
    assert outcome.error_code != "INVALID_ARGUMENTS", outcome.result
    assert outcome.arguments["programme_code"] == world.programme_code
    assert outcome.arguments["profile"]["bac_section"] == "sciences_techniques"
