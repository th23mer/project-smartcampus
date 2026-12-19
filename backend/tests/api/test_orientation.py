"""SA-65 / SA-66 : recommandation d'orientation et tarifs publiés (PostgreSQL réel, sans LLM).

Le catalogue et les profils sont des données de test fictives créées dans la transaction du test.
"""

from __future__ import annotations

import json
from datetime import UTC, datetime
from decimal import Decimal
from typing import Any

import httpx
import pytest
from sqlalchemy import select, update
from sqlalchemy.ext.asyncio import AsyncSession

from app.agents.tools_registry import MAX_RESULT_CHARS, execute_tool
from app.core.security import CurrentUser, Role
from app.models import (
    AcademicRecord,
    AdmissionCondition,
    CandidateProfile,
    Curriculum,
    Prerequisite,
    Programme,
)
from tests.agents.test_agent_graph import FakeLLM, make_ctx, text_msg, tool_msg, turn
from tests.api.conftest import World
from tests.api.test_preregistrations import put_profile

pytestmark = pytest.mark.db

YEAR = "2026-2027"
URL = "/orientation/recommendations"


async def ask(api: httpx.AsyncClient, world: World, year: str | None = YEAR) -> dict[str, Any]:
    params = {"academic_year": year} if year else {}
    r = await api.get(URL, params=params, headers=world.h_candidate())
    assert r.status_code == 200, r.text
    return r.json()


def candidate(world: World) -> CurrentUser:
    return CurrentUser(id=world.candidate, roles=frozenset({Role.CANDIDATE}))


async def higher_condition(
    world: World, level: int, *, diploma: str = "baccalaureate", years: int = 0, average: str = "10"
) -> AdmissionCondition:
    """Condition publiée pour un candidat en transfert."""
    row = AdmissionCondition(
        programme_id=world.programme,
        entry_level=level,
        applicant_category="transfer_student",
        required_diploma=diploma,
        min_validated_years=years,
        min_average=Decimal(average),
        average_basis="last_year_average",
        academic_year=YEAR,
        summary_fr="Admission en transfert (fictif).",
        **world.publication("published"),
    )
    world.session.add(row)
    await world.session.flush()
    return row


@pytest.fixture
async def ready(world: World, api: httpx.AsyncClient) -> World:
    """Condition et tarif publiés ; dossier complet d'un bachelier intéressé par l'informatique."""
    await world.condition(YEAR)
    await world.fee(YEAR)
    await world.commit()
    await put_profile(
        api, world.h_candidate(), interests=["informatique"], goals="Devenir développeuse"
    )
    return world


# --- Informations manquantes ---------------------------------------------------------------------


async def test_sans_profil_des_questions_et_aucune_recommandation(
    api: httpx.AsyncClient, world: World
) -> None:
    await world.condition(YEAR)
    await world.commit()
    body = await ask(api, world, year=None)
    assert body["status"] == "incomplete" and body["recommendations"] == []
    assert [m["field"] for m in body["missing"]] == [
        "diploma",
        "education_level",
        "domain",
        "goal",
        "academic_year",
    ]
    assert body["next_question"] == body["missing"][0]["question"]
    assert body["missing"][-1]["choices"] == [YEAR] and YEAR in body["missing"][-1]["question"]


@pytest.mark.parametrize(
    ("change", "field"),
    [
        ({"bac": None}, "diploma"),
        ({"bac": {"section": "mathematiques", "year": 2026}}, "bac_average"),
        ({"candidate_type": "transfer"}, "education_level"),
        ({"interests": []}, "domain"),
        ({"interests": [" ", "??"]}, "domain"),
        ({"goals": None}, "goal"),
    ],
)
async def test_chaque_information_manquante_bloque(
    api: httpx.AsyncClient, ready: World, change: dict[str, Any], field: str
) -> None:
    base = {"interests": ["informatique"], "goals": "Devenir développeuse"}
    await put_profile(api, ready.h_candidate(), **(base | change))
    body = await ask(api, ready)
    assert body["status"] == "incomplete" and body["recommendations"] == []
    assert [m["field"] for m in body["missing"]] == [field]


async def test_annee_non_publiee_redemandee(api: httpx.AsyncClient, ready: World) -> None:
    body = await ask(api, ready, year="2031-2032")
    assert [m["field"] for m in body["missing"]] == ["academic_year"]


async def test_aucune_donnee_officielle(api: httpx.AsyncClient, world: World) -> None:
    await put_profile(api, world.h_candidate(), goals="Un métier")
    body = await ask(api, world)
    assert body["status"] == "no_official_data" and body["recommendations"] == []


async def test_acces(api: httpx.AsyncClient, world: World) -> None:
    assert (await api.get(URL)).status_code == 401
    assert (await api.get(URL, headers=world.h_lead_a())).status_code == 403


# --- Comparaison ---------------------------------------------------------------------------------


async def test_bachelier_recommande_avec_raisons_criteres_et_tarif(
    api: httpx.AsyncClient, ready: World
) -> None:
    body = await ask(api, ready)
    assert body["status"] == "ready" and body["indicative"] is True
    assert "responsable" in body["disclaimer"]
    [item] = body["recommendations"]
    assert item["programme"]["id"] == str(ready.programme)
    assert item["entry_level"] == 1 and item["compatibility_level"] == "high"
    criteria = {c["criterion"]: c for c in item["criteria"]}
    assert set(criteria) == {
        "domain",
        "required_diploma",
        "bac_section",
        "min_average",
        "subject_grade:mathematiques",
    }
    assert criteria["min_average"]["expected"] == "12.00"
    assert criteria["min_average"]["actual"] == "14.50"
    assert all(c["assessment"] == "met" and c["source"]["entity_id"] for c in criteria.values())
    assert criteria["min_average"]["source"]["entity_type"] == "admission_condition"
    [fee] = item["fees"]["schedules"]
    assert fee["annual_total"] == {"amount": "6800.000", "currency": "TND"}
    assert fee["source"]["entity_type"] == "fee_schedule"
    assert any("informatique" in r for r in item["reasons"])
    # Le texte officiel de la condition accompagne les critères calculés.
    assert any("Bac scientifique avec 12 de moyenne (fictif)." in r for r in item["reasons"])


async def test_note_absente_a_verifier(api: httpx.AsyncClient, ready: World) -> None:
    await put_profile(
        api,
        ready.h_candidate(),
        interests=["informatique"],
        goals="Un métier",
        bac={"section": "mathematiques", "year": 2026, "average": "14"},
    )
    [item] = (await ask(api, ready))["recommendations"]
    assert item["compatibility_level"] == "medium"
    assert item["missing_information"] == ["subject_grades.mathematiques"]


async def test_critere_ko_ecarte_avec_la_raison(api: httpx.AsyncClient, ready: World) -> None:
    await put_profile(
        api,
        ready.h_candidate(),
        interests=["informatique"],
        goals="Un métier",
        bac={"section": "lettres", "year": 2026, "average": "14"},
    )
    body = await ask(api, ready)
    assert body["status"] == "no_recommendation" and body["recommendations"] == []
    [aside] = body["set_aside"]
    assert aside["reason_code"] == "criteria_not_met" and "lettres" in aside["reasons"][0]


async def test_tarif_non_publie_est_dit(api: httpx.AsyncClient, world: World) -> None:
    await world.condition(YEAR)
    await world.fee(YEAR, "draft")  # un brouillon n'est jamais montré
    await world.commit()
    await put_profile(api, world.h_candidate(), interests=["informatique"], goals="Un métier")
    [item] = (await ask(api, world))["recommendations"]
    assert item["fees"]["published"] is False and item["fees"]["schedules"] == []
    assert "Aucun tarif officiel" in item["fees"]["notice"]


async def test_domaine_sans_formation(api: httpx.AsyncClient, ready: World) -> None:
    await put_profile(
        api, ready.h_candidate(), interests=["océanographie"], goals="Devenir informatique"
    )
    body = await ask(api, ready)
    # L'objectif n'est jamais découpé en mots-clés : « informatique » ne compte pas ici.
    assert body["status"] == "no_match" and "océanographie" in body["next_question"]


async def test_condition_non_publiee_pour_la_situation(
    api: httpx.AsyncClient, ready: World
) -> None:
    await put_profile(api, ready.h_candidate(), interests=["gestion"], goals="Un métier")
    body = await ask(api, ready)
    assert body["status"] == "no_recommendation"
    assert body["set_aside"][0]["programme"]["id"] == str(ready.isb_programme)
    assert body["set_aside"][0]["reason_code"] == "conditions_not_published"


async def test_condition_reservee_a_un_autre_profil(api: httpx.AsyncClient, world: World) -> None:
    """Une condition existe, mais pour un candidat en transfert : elle est citée au bachelier."""
    condition = await higher_condition(world, 2, years=1)
    await world.commit()
    await put_profile(api, world.h_candidate(), interests=["informatique"], goals="Un métier")
    body = await ask(api, world)
    assert body["recommendations"] == []
    [aside] = body["set_aside"]
    assert aside["reason_code"] == "other_applicants_only"
    assert "Admission en transfert" in aside["reasons"][0]
    assert aside["source"]["entity_id"] == str(condition.id)


async def test_pertinence_avant_le_code(
    api: httpx.AsyncClient, ready: World, db_session: AsyncSession
) -> None:
    """Le domaine dans le nom passe avant le domaine cité dans la description."""
    other = Programme(
        institution_id=ready.iit,
        code=f"AAA-{ready.tag}",
        name_fr="Arts appliqués (fictive)",
        description_fr="Contient un cours d'informatique.",
        programme_type="licence",
        duration_years=3,
        **ready.publication("published"),
    )
    db_session.add(other)
    await db_session.flush()
    await ready.condition(YEAR, programme=other.id)
    await ready.commit()
    codes = [r["programme"]["code"] for r in (await ask(api, ready))["recommendations"]]
    assert codes == [ready.programme_code, other.code]


async def test_prerequis_publies_a_verifier(api: httpx.AsyncClient, ready: World) -> None:
    curriculum = Curriculum(
        programme_id=ready.programme,
        version_label="v1",
        academic_year=YEAR,
        created_by=ready.lead_a,
    )
    ready.session.add(curriculum)
    await ready.session.flush()
    ready.session.add(
        Prerequisite(curriculum_id=curriculum.id, required_knowledge_fr="Bases d'algorithmique")
    )
    await ready.session.flush()
    for key, value in ready.publication("published").items():
        setattr(curriculum, key, value)
    await ready.commit()
    [item] = (await ask(api, ready))["recommendations"]
    prerequisite = next(c for c in item["criteria"] if c["criterion"] == "prerequisite")
    assert prerequisite["assessment"] == "unknown"
    assert prerequisite["expected"] == "Bases d'algorithmique"
    assert prerequisite["source"]["entity_type"] == "curriculum"


async def test_condition_propre_a_une_specialite(api: httpx.AsyncClient, world: World) -> None:
    await world.condition(YEAR, speciality=world.speciality)
    await world.fee(YEAR, speciality=world.speciality, tuition="7000")
    await world.commit()
    await put_profile(api, world.h_candidate(), interests=["informatique"], goals="Un métier")
    [item] = (await ask(api, world))["recommendations"]
    assert item["speciality"]["code"] == "GL"
    assert item["fees"]["schedules"][0]["annual_total"]["amount"] == "7300.000"


# --- Niveau d'entrée déduit du dossier -----------------------------------------------------------


LICENCE = {"diploma": "licence", "label": "Licence fictive", "year": 2025}


def transfer_profile(
    years: int, average: str = "13", diploma: dict[str, Any] | None = None
) -> dict[str, Any]:
    return {
        "candidate_type": "transfer",
        "higher_diploma": diploma or {"diploma": "none"},
        "interests": ["informatique"],
        "goals": "Un métier",
        "university_years": [
            {"year": 2024 + i, "institution_name": "Faculté fictive", "average": average}
            for i in range(years)
        ],
    }


@pytest.mark.parametrize(("years", "level"), [(1, 2), (2, 3)])
async def test_niveau_d_entree_selon_les_annees(
    api: httpx.AsyncClient, ready: World, years: int, level: int
) -> None:
    await higher_condition(ready, 2, years=1)
    await higher_condition(ready, 3, years=2)
    await ready.commit()
    await put_profile(api, ready.h_candidate(), **transfer_profile(years))
    body = await ask(api, ready)
    assert body["situation"]["higher_education_years"] == years
    [item] = body["recommendations"]
    assert item["entry_level"] == level and item["applicant_category"] == "transfer_student"


async def test_annee_verifiee_et_declaree_comptee_une_fois(
    api: httpx.AsyncClient, ready: World, db_session: AsyncSession
) -> None:
    await put_profile(api, ready.h_candidate(), **transfer_profile(1))
    profile_id = await db_session.scalar(
        select(CandidateProfile.id).where(CandidateProfile.user_id == ready.candidate)
    )
    db_session.add(
        AcademicRecord(
            candidate_profile_id=profile_id,
            record_type="university_year",
            year=2024,
            source="staff_verified",
            verified_by=ready.lead_a,
            verified_at=datetime.now(UTC),
        )
    )
    await db_session.commit()
    assert (await ask(api, ready))["situation"]["higher_education_years"] == 1


async def test_diplome_du_superieur_inconnu_est_demande(
    api: httpx.AsyncClient, ready: World
) -> None:
    """Après trois années d'études, le bac seul ne prouve pas l'absence de licence."""
    await higher_condition(ready, 1, diploma="licence")
    await ready.commit()
    profile = transfer_profile(3) | {"higher_diploma": None}
    await put_profile(api, ready.h_candidate(), **profile)
    body = await ask(api, ready)
    assert body["status"] == "incomplete" and body["recommendations"] == []
    assert [(m["field"], m["provide_via"]) for m in body["missing"]] == [
        ("higher_diploma", "profile")
    ]
    assert "aucun" in body["next_question"]
    assert body["situation"]["highest_diploma"] is None


@pytest.mark.parametrize(
    ("diploma", "highest", "assessment"),
    [(LICENCE, "licence", "met"), (None, "baccalaureate", "not_met")],
)
async def test_diplome_du_superieur_declare_compare(
    api: httpx.AsyncClient,
    ready: World,
    diploma: dict[str, Any] | None,
    highest: str,
    assessment: str,
) -> None:
    await higher_condition(ready, 1, diploma="licence")
    await ready.commit()
    await put_profile(api, ready.h_candidate(), **transfer_profile(3, diploma=diploma))
    body = await ask(api, ready)
    assert body["situation"]["highest_diploma"] == highest
    if assessment == "met":
        [item] = body["recommendations"]
        criterion = next(c for c in item["criteria"] if c["criterion"] == "required_diploma")
        assert criterion["assessment"] == "met"
    else:
        assert body["recommendations"] == []
        assert "ne satisfait pas" in body["set_aside"][0]["reasons"][0]


# --- Outil de l'agent ----------------------------------------------------------------------------


async def test_outil_mots_cles_de_la_conversation(
    api: httpx.AsyncClient, ready: World, db_session: AsyncSession
) -> None:
    await put_profile(api, ready.h_candidate(), interests=[], goals=None)
    ctx = make_ctx(session=db_session, user=candidate(ready)).caller
    missing = await execute_tool("recommend_orientation", {}, ctx)
    assert missing.ok and missing.summary == "3 information(s) à demander"
    args = {"domain_keywords": ["informatique"], "goal": "développeuse", "academic_year": YEAR}
    out = await execute_tool("recommend_orientation", args, ctx)
    data = out.result["data"]
    assert out.ok and data["status"] == "ready"
    assert data["recommendations"][0]["programme_code"] == ready.programme_code
    assert data["recommendations"][0]["fees"][0]["annual_total"] == "6800.000 TND"
    assert any("Bac scientifique" in r for r in data["recommendations"][0]["reasons"])
    # Le dossier ne vient jamais du LLM : une note dans les arguments est refusée.
    forged = await execute_tool("recommend_orientation", args | {"bac_average": "19"}, ctx)
    assert forged.error_code == "INVALID_ARGUMENTS"


async def test_outil_tient_dans_le_message_du_llm(
    api: httpx.AsyncClient, ready: World, db_session: AsyncSession
) -> None:
    """Trois formations aux débouchés longs : le résultat reste un JSON entier."""
    for i in range(3):
        extra = Programme(
            institution_id=ready.iit,
            code=f"INFO{i}-{ready.tag}",
            name_fr=f"Formation informatique {i} (fictive)",
            programme_type="licence",
            duration_years=3,
            career_outcomes_fr="Débouché fictif. " * 150,
            **ready.publication("published"),
        )
        db_session.add(extra)
        await db_session.flush()
        await ready.condition(YEAR, programme=extra.id)
    await ready.commit()
    ctx = make_ctx(session=db_session, user=candidate(ready)).caller
    out = await execute_tool("recommend_orientation", {"academic_year": YEAR}, ctx)
    sent = out.for_llm()
    assert len(sent) <= MAX_RESULT_CHARS
    data = json.loads(sent)["data"]
    assert len(data["recommendations"]) + data["not_shown_count"] == 4


async def test_une_seule_formation_trop_longue_reste_presentee(
    api: httpx.AsyncClient, ready: World, db_session: AsyncSession
) -> None:
    """Ses débouchés sont retirés en entier, le reste (raisons, tarif) est gardé."""
    await db_session.execute(
        update(Programme)
        .where(Programme.id == ready.programme)
        .values(career_outcomes_fr="Débouché fictif. " * 400)
    )
    await ready.commit()
    ctx = make_ctx(session=db_session, user=candidate(ready)).caller
    out = await execute_tool("recommend_orientation", {"academic_year": YEAR}, ctx)
    sent = out.for_llm()
    [item] = json.loads(sent)["data"]["recommendations"]
    assert len(sent) <= MAX_RESULT_CHARS
    assert item["career_outcomes"] is None and item["career_outcomes_not_shown"] is True
    assert item["reasons"] and item["fees"]


async def test_boutons_proposes_par_le_code(
    api: httpx.AsyncClient, world: World, db_session: AsyncSession
) -> None:
    """Visiteur : créer un compte ; candidat sans dossier : compléter son profil."""
    await world.condition(YEAR)
    await world.commit()
    for user, expected in ((None, "create_account"), (candidate(world), "complete_profile")):
        llm = FakeLLM(tool_msg("recommend_orientation", {}), text_msg("Voici la suite."))
        ctx = make_ctx(llm, session=db_session, user=user)
        result = await turn(ctx, "Quelle formation me conseillez-vous ?")
        assert [a["type"] for a in result.reply["suggested_actions"]] == [expected]


# --- SA-65 : rien de publié, rien d'estimé -------------------------------------------------------


async def test_outils_frais_et_conditions_non_publies(
    world: World, db_session: AsyncSession
) -> None:
    ctx = make_ctx(session=db_session).caller
    target = {"programme_code": world.programme_code}
    profile = {"profile": {"applicant_category": "new_bachelor", "entry_level": 1}}
    for tool, extra in (
        ("get_fees", {}),
        ("get_admission_conditions", {}),
        ("check_eligibility", profile),
    ):
        # Aucune année publiée : demander l'année n'aurait pas de sens.
        out = await execute_tool(tool, target | extra, ctx)
        assert out.error_code == "NOT_FOUND"
        assert out.result["details"]["reason"] == "not_published"
    await world.fee("2025-2026")
    await world.commit()
    out = await execute_tool("get_fees", target | {"academic_year": YEAR}, ctx)
    assert out.ok and out.result["published"] is False
    assert "Aucun tarif officiel" in out.result["notice"]
    assert out.summary == "Aucune donnée officielle publiée"
    out = await execute_tool("check_eligibility", target | profile | {"academic_year": YEAR}, ctx)
    assert out.ok and out.summary == "Aucune condition officielle publiée"


async def test_frais_publies_par_specialite(world: World, db_session: AsyncSession) -> None:
    await world.fee(YEAR, speciality=world.speciality)
    await world.commit()
    ctx = make_ctx(session=db_session).caller
    target = {"programme_code": world.programme_code, "academic_year": YEAR}
    out = await execute_tool("get_fees", target, ctx)
    assert out.result["published"] is False and "GL" in out.result["notice"]
    out = await execute_tool("get_fees", target | {"speciality_code": "GL"}, ctx)
    assert out.result["published"] is True


async def test_formation_non_publiee_invisible(
    api: httpx.AsyncClient, ready: World, db_session: AsyncSession
) -> None:
    await db_session.execute(
        update(Programme)
        .where(Programme.id == ready.programme)
        .values(publication_status="archived")
    )
    await db_session.commit()
    body = await ask(api, ready)
    assert body["recommendations"] == []
