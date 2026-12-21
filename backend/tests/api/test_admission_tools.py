"""Outils d'agent déterministes (SA-21) : get_fees, get_admission_conditions, check_eligibility.

Appelés directement (comme l'orchestrateur E4), sans HTTP ni LLM.
"""

from __future__ import annotations

from datetime import date

import pytest
from pydantic import ValidationError

from app.schemas.admission import BacProfile
from app.services.catalogue.admission import evaluate_condition
from app.tools import catalogue_tools as tools
from tests.api.conftest import World
from tests.api.test_programmes import add_programme

pytestmark = pytest.mark.db

D = date(2026, 11, 17)


@pytest.fixture
async def published(world: World):
    """Condition 2026-2027 : séries maths/techniques/informatique, moyenne ≥ 12,
    mathématiques ≥ 11, physique ≥ 10 ; test exigé."""
    cond = await world.condition(
        "2026-2027", "published", grades={"mathematiques": "11", "physique": "10"}
    )
    fee = await world.fee("2026-2027", "published")
    await world.commit()
    return cond, fee


async def eligibility(session, w: World, **profile):
    params = tools.CheckEligibilityInput(
        programme_code=w.programme_code,
        academic_year="2026-2027",
        as_of=D,
        profile={"applicant_category": "new_bachelor", "entry_level": 1, **profile},
    )
    return await tools.check_eligibility(session, params)


async def test_profil_eligible(world: World, db_session, published):
    cond, _ = published
    res = await eligibility(
        db_session,
        world,
        bac_section="mathematiques",
        bac_average="14.5",
        subject_grades={"mathematiques": "15", "physique": "12.25"},
    )
    assert res.ok is True
    data = res.data
    assert data.status == "met"
    [verdict] = data.verdicts
    assert verdict.source.entity_id == cond.id
    assert verdict.source.version == 1
    assert verdict.source.valid_from == date(2026, 3, 1)
    assert "Test (QCM) de positionnement." in verdict.next_steps
    assert {c.criterion for c in data.criteria} == {
        "required_diploma",
        "bac_section",
        "min_average",
        "subject_grade:mathematiques",
        "subject_grade:physique",
    }
    assert data.missing_information == []


async def test_profil_mauvaise_serie(world: World, db_session, published):
    res = await eligibility(
        db_session,
        world,
        bac_section="lettres",
        bac_average="16",
        subject_grades={"mathematiques": "12", "physique": "12"},
    )
    assert res.data.status == "not_met"
    section = next(c for c in res.data.criteria if c.criterion == "bac_section")
    assert section.status == "not_met"
    assert "lettres" in section.explanation


async def test_profil_moyenne_et_note_insuffisantes(world: World, db_session, published):
    res = await eligibility(
        db_session,
        world,
        bac_section="sciences_techniques",
        bac_average="11.50",
        subject_grades={"mathematiques": "9", "physique": "13"},
    )
    assert res.data.status == "not_met"
    by = {c.criterion: c for c in res.data.criteria}
    assert by["min_average"].status == "not_met"
    assert by["min_average"].expected == "12.00" and by["min_average"].actual == "11.50"
    assert by["subject_grade:mathematiques"].status == "not_met"
    assert by["subject_grade:physique"].status == "met"


async def test_profil_incomplet(world: World, db_session, published):
    res = await eligibility(
        db_session, world, bac_section="mathematiques", subject_grades={"mathematiques": "14"}
    )
    assert res.data.status == "unknown"
    assert res.data.missing_information == ["bac_average", "subject_grades.physique"]
    unknown = [c for c in res.data.criteria if c.status == "unknown"]
    assert all(c.met is None for c in unknown)


async def test_aucune_condition_publiee(world: World, db_session, published):
    params = tools.CheckEligibilityInput(
        programme_code=world.programme_code,
        academic_year="2026-2027",
        as_of=D,
        profile={"applicant_category": "transfer_student", "entry_level": 2},
    )
    res = await tools.check_eligibility(db_session, params)
    assert res.data.status == "no_official_condition"
    assert res.published is False and "Aucune condition" in res.notice


async def test_eligibilite_sans_aucune_annee_publiee(world: World, db_session):
    """Comme les frais et les conditions : l'année n'est pas demandée si rien n'est publié."""
    params = tools.CheckEligibilityInput(
        programme_code=world.programme_code,
        as_of=D,
        profile={"applicant_category": "new_bachelor", "entry_level": 1},
    )
    res = await tools.check_eligibility(db_session, params)
    assert res.ok is False and res.code == "NOT_FOUND"
    assert res.details == {"reason": "not_published"}


@pytest.mark.parametrize("given", [{}, {"entry_level": 1}, {"applicant_category": "new_bachelor"}])
def test_categorie_et_annee_d_entree_obligatoires_pour_le_llm(given):
    with pytest.raises(ValidationError) as err:
        tools.CheckEligibilityInput(programme_code="X", profile={"bac_section": "lettres", **given})
    missing = {e["loc"][-1] for e in err.value.errors() if e["type"] == "missing"}
    assert missing == {"applicant_category", "entry_level"} - set(given)
    assert BacProfile(bac_section="lettres").entry_level == 1  # API publique inchangée


async def test_codes_insensibles_a_la_casse(world: World, db_session, published):
    res = await tools.get_fees(
        db_session,
        tools.GetFeesInput(
            programme_code=f" {world.programme_code.lower()}",
            speciality_code="gl",
            academic_year="2026-2027",
            as_of=D,
        ),
    )
    assert res.ok is True and res.data.speciality_id == world.speciality


async def test_donnees_propres_a_une_specialite_signalees(world: World, db_session, published):
    """La grille générale est rendue, avec les codes des spécialités qui ont la leur."""
    target = {"programme_code": world.programme_code, "academic_year": "2026-2027", "as_of": D}

    async def notices(**extra) -> list[str | None]:
        fees = await tools.get_fees(db_session, tools.GetFeesInput(**target, **extra))
        conditions = await tools.get_admission_conditions(
            db_session, tools.GetAdmissionConditionsInput(**target, **extra)
        )
        assert fees.published and conditions.published
        return [fees.notice, conditions.notice]

    assert await notices() == [None, None]
    await world.fee("2026-2027", speciality=world.speciality, tuition="7000")
    await world.condition("2026-2027", speciality=world.speciality)
    await world.commit()
    assert all("(GL)" in n for n in await notices())
    assert await notices(speciality_code="GL") == [None, None]


async def test_annee_manquante_erreur_structuree(world: World, db_session, published):
    res = await tools.get_fees(
        db_session, tools.GetFeesInput(programme_code=world.programme_code, as_of=D)
    )
    assert res.ok is False
    assert res.code == "ACADEMIC_YEAR_REQUIRED"
    assert res.details == {"available_academic_years": ["2026-2027"]}

    res = await tools.get_admission_conditions(
        db_session, tools.GetAdmissionConditionsInput(programme_id=world.programme, as_of=D)
    )
    assert res.ok is False and res.code == "ACADEMIC_YEAR_REQUIRED"

    res = await eligibility(db_session, world, bac_section="mathematiques")
    assert res.ok is True  # l'année est fournie dans `eligibility`


async def test_get_fees_par_code(world: World, db_session, published):
    _, fee = published
    res = await tools.get_fees(
        db_session,
        tools.GetFeesInput(
            programme_code=world.programme_code,
            speciality_code="GL",
            academic_year="2026-2027",
            as_of=D,
        ),
    )
    assert res.ok is True
    [f] = res.data.fee_schedules
    assert f.id == fee.id
    assert f.annual_total.amount == "6800.000"  # colonne générée, pas de calcul côté outil
    assert f.source.entity_type == "fee_schedule"

    res = await tools.get_fees(
        db_session,
        tools.GetFeesInput(programme_code="INCONNU", academic_year="2026-2027", as_of=D),
    )
    assert res.ok is False and res.code == "NOT_FOUND"


async def test_code_approchant_suggere(world: World, db_session, published):
    """Cas réel : le LLM a inventé « ING-INF » pour « ING-INFO » et conclu à une absence."""
    res = await tools.get_admission_conditions(
        db_session,
        tools.GetAdmissionConditionsInput(
            programme_code=world.programme_code[:-1], academic_year="2026-2027", as_of=D
        ),
    )
    assert res.ok is False and res.code == "NOT_FOUND"
    assert "search_catalogue" in res.message
    assert world.programme_code in [s["code"] for s in res.details["suggestions"]]
    res = await tools.get_fees(
        db_session,
        tools.GetFeesInput(
            programme_code=world.programme_code,
            speciality_code="XX",
            academic_year="2026-2027",
            as_of=D,
        ),
    )
    assert res.ok is False and res.details["official_codes"] == ["GL"]


def test_code_manquant_renvoie_vers_le_nom():
    with pytest.raises(ValidationError, match="programme_name"):
        tools.GetFeesInput(academic_year="2026-2027")
    with pytest.raises(ValidationError, match="exactement un"):
        tools.GetFeesInput(programme_code="X", programme_name="licence", academic_year="2026-2027")


async def test_formation_trouvee_par_son_nom(world: World, db_session, published):
    """Cas réel : sans code, le LLM demandait le code au candidat au lieu de chercher."""
    _, fee = published
    res = await tools.get_fees(
        db_session,
        tools.GetFeesInput(
            programme_name="licence informatique (test)",
            speciality_code="GL",
            academic_year="2026-2027",
            as_of=D,
        ),
    )
    assert res.ok is True and [f.id for f in res.data.fee_schedules] == [fee.id]
    res = await tools.get_admission_conditions(
        db_session,
        tools.GetAdmissionConditionsInput(
            programme_name="licence (test)", academic_year="2026-2027", as_of=D
        ),
    )
    assert res.ok is False and res.code == "NOT_FOUND"
    codes = {c["code"] for c in res.details["candidates"]}
    assert world.programme_code in codes and len(codes) >= 2  # informatique et gestion
    # Niveau et établissement filtrent ; « mécatronique » ne répond pas à « informatique ».
    await add_programme(
        world,
        f"MECA-{world.tag}",
        "Licence mécatronique (test)",
        description_fr="Informatique embarquée.",
    )
    await add_programme(
        world, f"INGI-{world.tag}", "Génie informatique (test)", ptype="engineering"
    )
    await world.commit()
    res = await tools.get_admission_conditions(
        db_session,
        tools.GetAdmissionConditionsInput(
            programme_name="licence informatique", academic_year="2026-2027", as_of=D
        ),
    )
    assert res.ok is True and res.data.programme_id == world.programme
    res = await tools.get_admission_conditions(
        db_session,
        tools.GetAdmissionConditionsInput(
            programme_name=f"cycle ingénieur génie informatique T{world.tag}",
            academic_year="2026-2027",
            as_of=D,
        ),
    )
    # Formation trouvée (aucune condition publiée pour elle) : pas de liste de candidates.
    assert "candidates" not in (res.details or {}) if not res.ok else True
    if res.ok:
        assert res.data.conditions == []
    res = await tools.get_fees(
        db_session,
        tools.GetFeesInput(
            programme_name="astronomie spatiale", academic_year="2026-2027", as_of=D
        ),
    )
    assert res.ok is False and res.details["candidates"] == []


async def test_get_admission_conditions(world: World, db_session, published):
    cond, _ = published
    res = await tools.get_admission_conditions(
        db_session,
        tools.GetAdmissionConditionsInput(
            programme_code=world.programme_code, academic_year="2026-2027", as_of=D
        ),
    )
    assert res.ok is True
    [c] = res.data.conditions
    assert c.id == cond.id
    assert [r.subject_key for r in c.subject_requirements] == ["mathematiques", "physique"]


def test_specs_pour_e4():
    names = [s["name"] for s in tools.TOOL_SPECS]
    assert names == ["get_fees", "get_admission_conditions", "check_eligibility"]
    for spec in tools.TOOL_SPECS:
        assert spec["kind"] == "deterministic"
        assert spec["input_schema"]["type"] == "object"


async def test_evaluation_pure_diplome_superieur(world: World, db_session, published):
    """Un titulaire d'une licence satisfait l'exigence « baccalauréat » (rang supérieur)."""
    cond, _ = published
    status, criteria, _, _ = evaluate_condition(
        cond,
        [],
        BacProfile(highest_diploma="licence", bac_section="mathematiques", bac_average="13"),
    )
    assert status == "met"
    assert criteria[0].criterion == "required_diploma" and criteria[0].status == "met"
