"""Scénario de bout en bout sur le catalogue officiel importé (SA-22).

`scripts/import_official.py` est chargé dans `db-test` le temps du module (fixture
`official_catalogue`), puis chaque test, dans sa transaction annulée :

1. lit le catalogue public : exactement les fiches publiées par l'école ;
2. confirme et publie une grille de frais importée en brouillon, puis la lit par l'API publique et
   par l'outil `get_fees` de l'agent ; la trace de publication est complète ;
3. publie une condition d'admission et vérifie les verdicts de `check_eligibility`.

Frais et conditions sont importés en brouillon : c'est le test qui les publie, par l'API, comme le
ferait un responsable.
"""

from __future__ import annotations

import uuid
from pathlib import Path
from typing import Any

import httpx
import pytest
from tests.conftest import dev_headers
import yaml
from sqlalchemy import select, text
from sqlalchemy.ext.asyncio import AsyncSession

from app.models import Programme
from app.tools.catalogue_tools import (
    CheckEligibilityInput,
    EligibilityProfile,
    GetFeesInput,
    check_eligibility,
    get_fees,
)

pytestmark = [pytest.mark.db, pytest.mark.usefixtures("official_catalogue")]

DATA_DIR = Path(__file__).resolve().parents[2] / "scripts" / "official_data"
CATALOGUE = yaml.safe_load((DATA_DIR / "catalogue.yaml").read_text(encoding="utf-8"))

D = "2026-12-18"  # date du relevé : début de validité des fiches importées
YEAR, NEXT_YEAR = "2026-2027", "2027-2028"
FEES, CONDITIONS = "fee-schedules", "admission-conditions"


def _dev_uuid(n: int) -> str:
    """Identifiants fixes des comptes et des établissements (`scripts/dev_accounts.py`)."""
    return f"5eed0000-0000-4000-8000-{n:012d}"


LEAD_IIT = _dev_uuid(1)


def h(user: int, role: str, institution: int | None = None) -> dict[str, str]:
    return dev_headers(role, user_id=uuid.UUID(_dev_uuid(user)),
                       institution_id=uuid.UUID(_dev_uuid(institution)) if institution else None)


H_IIT = h(1, "iit_academic_lead", 1001)
H_ISB = h(3, "isb_academic_lead", 1002)
H_ADMIN = h(6, "platform_admin")


async def programme_id(session: AsyncSession, code: str) -> uuid.UUID:
    pid = await session.scalar(select(Programme.id).where(Programme.code == code))
    assert pid is not None, code
    return pid


async def imported_draft(
    api: httpx.AsyncClient, entity: str, programme: uuid.UUID, headers: dict[str, str], **match: Any
) -> dict[str, Any]:
    """Seul brouillon importé de la formation qui correspond à `match`."""
    r = await api.get(
        f"/staff/catalogue/{entity}", params={"programme_id": str(programme)}, headers=headers
    )
    assert r.status_code == 200, r.text
    [row] = [i for i in r.json()["items"] if all(i[k] == v for k, v in match.items())]
    assert row["publication_status"] == "draft"
    return row


async def publish(
    api: httpx.AsyncClient, entity: str, row_id: str, headers: dict[str, str]
) -> httpx.Response:
    url = f"/staff/catalogue/{entity}/{row_id}"
    etag = (await api.get(url, headers=H_ADMIN)).headers["ETag"]  # l'admin lit tout
    return await api.post(f"{url}/publish", headers=headers | {"If-Match": etag})


# --- 1 : catalogue public ------------------------------------------------------------------------


async def test_visiteur_voit_exactement_les_fiches_officielles(api):
    params = {"page_size": 100, "date": D}
    r = await api.get("/catalogue/programmes", params=params)
    assert r.status_code == 200, r.text
    items = {i["code"]: i for i in r.json()["items"]}
    expected = {p["code"]: p for p in CATALOGUE["programmes"]}
    assert set(items) == set(expected)
    for code, item in items.items():
        assert item["name"] == expected[code]["name_fr"]
        assert item["institution"] == expected[code]["institution"]
        assert item["source"]["valid_from"] == D
    # Rien n'est officiel avant la date du relevé.
    r = await api.get("/catalogue/programmes", params=params | {"date": "2026-12-17"})
    assert r.json()["items"] == []


# --- 2 : frais, du brouillon importé à l'agent ---------------------------------------------------


async def test_frais_du_brouillon_a_l_agent(api, db_session: AsyncSession):
    lic = await programme_id(db_session, "LIC-INFO")
    draft = await imported_draft(api, FEES, lic, H_IIT, student_category="tunisian")
    rid, url = draft["id"], f"/catalogue/programmes/{lic}/fees"

    # Avant : aucun frais officiel, l'agent le dit sans demander l'année.
    any_year = GetFeesInput(programme_code="LIC-INFO", as_of=D)  # type: ignore[arg-type]
    before = await get_fees(db_session, any_year)
    assert (before.ok, before.code) == (False, "NOT_FOUND")
    assert before.details == {"reason": "not_published"}
    r = await api.get(url, params={"academic_year": YEAR, "date": D})
    assert r.status_code == 200 and r.json()["fee_schedules"] == []

    # Ni l'admin ni le responsable de l'autre établissement ne publient.
    r = await publish(api, FEES, rid, H_ADMIN)
    assert (r.status_code, r.json()["error"]["code"]) == (403, "FORBIDDEN")
    r = await publish(api, FEES, rid, H_ISB)
    assert (r.status_code, r.json()["error"]["code"]) == (404, "NOT_FOUND")

    # Le responsable IIT confirme le brouillon, puis le publie lui-même.
    etag = (await api.get(f"/staff/catalogue/{FEES}/{rid}", headers=H_IIT)).headers["ETag"]
    r = await api.patch(
        f"/staff/catalogue/{FEES}/{rid}",
        json={"notes_fr": "Note de test."},
        headers=H_IIT | {"If-Match": etag},
    )
    assert r.status_code == 200, r.text
    r = await publish(api, FEES, rid, H_IIT)
    assert r.status_code == 200, r.text
    assert (r.json()["created_by"], r.json()["published_by"]) == (LEAD_IIT, LEAD_IIT)

    # Le visiteur voit cette grille seulement (celle des étrangers reste en brouillon).
    r = await api.get(url, params={"academic_year": YEAR, "date": D})
    [fee] = r.json()["fee_schedules"]
    assert fee["id"] == rid
    assert fee["annual_total"] == {"amount": "1467.000", "currency": "TND"}  # 800 + 667
    assert fee["source"]["entity_type"] == "fee_schedule"
    assert fee["source"]["valid_from"] == D

    # L'agent la voit par l'outil déterministe, et demande l'année si elle manque.
    out = await get_fees(
        db_session,
        GetFeesInput(programme_code="LIC-INFO", academic_year=YEAR, as_of=D),  # type: ignore[arg-type]
    )
    assert out.ok is True and out.published is True
    [tool_fee] = out.data.fee_schedules
    assert tool_fee.annual_total.amount == "1467.000"
    assert str(tool_fee.source.entity_id) == rid
    out = await get_fees(db_session, any_year)
    assert (out.ok, out.code) == (False, "ACADEMIC_YEAR_REQUIRED")
    assert out.details == {"available_academic_years": [YEAR]}

    # Traçabilité : import par le script, publication par un humain.
    hist = await db_session.execute(
        text(
            "SELECT from_status, to_status, actor_type, actor_user_id::text, requires_human"
            " FROM status_history WHERE entity_type = 'fee_schedule' AND entity_id = :id"
            " ORDER BY changed_at"
        ),
        {"id": rid},
    )
    assert [tuple(row) for row in hist] == [
        (None, "draft", "system", None, False),
        ("draft", "published", "staff", LEAD_IIT, True),
    ]
    actions = await db_session.execute(
        text(
            "SELECT action, actor_id::text FROM catalogue_audit_log"
            " WHERE table_name = 'fee_schedule' AND row_id = :id AND action = 'publish'"
        ),
        {"id": rid},
    )
    assert [tuple(a) for a in actions] == [("publish", LEAD_IIT)]


async def test_grille_de_l_annee_suivante_avec_echeancier(api, db_session: AsyncSession):
    """Nouvelle grille rédigée par l'API : les deux années sont officielles en parallèle.

    Les montants de 2027-2028 ne viennent pas de l'école : valeurs propres à ce test, annulées.
    """
    lic = await programme_id(db_session, "LIC-INFO")
    current = await imported_draft(api, FEES, lic, H_IIT, student_category="tunisian")
    assert (await publish(api, FEES, current["id"], H_IIT)).status_code == 200

    body = {
        "programme_id": str(lic),
        "academic_year": NEXT_YEAR,
        "registration_fee": {"amount": "310.000", "currency": "TND"},
        "tuition_fee": {"amount": "6450.000", "currency": "TND"},
        "other_fees": {"amount": "150.000", "currency": "TND"},
        "other_fees_label_fr": "Assurance et carte d'étudiant",
        "valid_from": D,
    }
    r = await api.post(f"/staff/catalogue/{FEES}", json=body, headers=H_IIT)
    assert r.status_code == 201, r.text
    assert r.json()["publication_status"] == "draft"
    rid = r.json()["id"]
    plan = {
        "fee_schedule_id": rid,
        "code": "TRANCHES-2",
        "label_fr": "Deux tranches",
        "installment_count": 2,
        "is_default": True,
        "installments": [
            {"installment_no": 1, "due_label_fr": "À l'inscription", "amount": "3455.000"},
            {"installment_no": 2, "due_date": "2028-01-15", "amount": "3455.000"},
        ],
    }
    r = await api.post("/staff/catalogue/payment-plans", json=plan, headers=H_IIT)
    assert r.status_code == 201, r.text

    url, params = f"/catalogue/programmes/{lic}/fees", {"academic_year": NEXT_YEAR, "date": D}
    assert rid not in (await api.get(url, params=params)).text  # brouillon invisible
    r = await publish(api, FEES, rid, H_IIT)
    assert r.status_code == 200, r.text

    data = (await api.get(url, params=params)).json()
    [fee] = data["fee_schedules"]
    assert fee["id"] == rid
    assert fee["annual_total"] == {"amount": "6910.000", "currency": "TND"}
    [plan_out] = fee["payment_plans"]
    assert [i["amount"]["amount"] for i in plan_out["installments"]] == ["3455.000", "3455.000"]
    assert data["available_academic_years"] == [YEAR, NEXT_YEAR]

    out = await get_fees(db_session, GetFeesInput(programme_code="LIC-INFO", as_of=D))  # type: ignore[arg-type]
    assert out.ok is False
    assert out.details == {"available_academic_years": [YEAR, NEXT_YEAR]}


# --- 3 : éligibilité sur les conditions officielles ----------------------------------------------


async def eligibility(session: AsyncSession, code: str, **profile: Any) -> Any:
    out = await check_eligibility(
        session,
        CheckEligibilityInput(
            programme_code=code,
            academic_year=YEAR,
            as_of=D,  # type: ignore[arg-type]
            profile=EligibilityProfile(**profile),
        ),
    )
    assert out.ok is True, out
    assert out.data.computed_by == "code"
    return out.data


BACHELOR = {"applicant_category": "new_bachelor", "entry_level": 1}
GRADUATE = {"applicant_category": "higher_education_graduate", "entry_level": 1}

#: (responsable, formation, profil, verdict, critère non satisfait) d'après les conditions relevées
#: sur iit.tn et isb.tn (`official_data/catalogue.yaml`).
ELIGIBILITY = [
    (H_IIT, "LIC-INFO", BACHELOR | {"bac_section": "economie_gestion"}, "met", None),
    (H_IIT, "LIC-INFO", BACHELOR | {"bac_section": "lettres"}, "not_met", "bac_section"),
    (H_IIT, "PREPA", BACHELOR | {"bac_section": "sciences_techniques"}, "met", None),
    (H_IIT, "PREPA", BACHELOR | {"bac_section": "economie_gestion"}, "not_met", "bac_section"),
    (H_ISB, "LIC-BECO", BACHELOR | {"bac_section": "economie_gestion"}, "met", None),
    (
        H_ISB,
        "LIC-BECO",
        BACHELOR | {"bac_section": "sciences_techniques"},
        "not_met",
        "bac_section",
    ),
    (H_ISB, "LIC-GESTION", BACHELOR | {"bac_section": "lettres"}, "met", None),
    (H_IIT, "ING-INFO", GRADUATE | {"highest_diploma": "preparatory_cycle"}, "met", None),
    (
        H_IIT,
        "ING-INFO",
        GRADUATE | {"highest_diploma": "baccalaureate"},
        "not_met",
        "required_diploma",
    ),
    (H_ISB, "MAS-MBA", GRADUATE | {"highest_diploma": "licence"}, "met", None),
    (
        H_ISB,
        "MAS-MBA",
        GRADUATE | {"highest_diploma": "preparatory_cycle"},
        "not_met",
        "required_diploma",
    ),
]


@pytest.mark.parametrize(
    ("lead", "code", "profile", "expected", "failed"),
    ELIGIBILITY,
    ids=[f"{c}-{p.get('bac_section') or p['highest_diploma']}" for _, c, p, _, _ in ELIGIBILITY],
)
async def test_verdict_apres_publication_de_la_condition(
    api,
    db_session: AsyncSession,
    lead: dict[str, str],
    code: str,
    profile: dict[str, Any],
    expected: str,
    failed: str | None,
):
    # Brouillon importé : l'agent ne peut pas s'en servir.
    assert (await eligibility(db_session, code, **profile)).status == "no_official_condition"

    pid = await programme_id(db_session, code)
    draft = await imported_draft(api, CONDITIONS, pid, lead)
    r = await publish(api, CONDITIONS, draft["id"], lead)
    assert r.status_code == 200, r.text

    result = await eligibility(db_session, code, **profile)
    assert result.status == expected, [
        (c.criterion, c.status, c.expected, c.actual) for c in result.criteria
    ]
    [verdict] = result.verdicts
    assert verdict.source.entity_type == "admission_condition"
    assert str(verdict.source.entity_id) == draft["id"]
    # Un refus est expliqué, critère par critère.
    not_met = [c for c in result.criteria if c.status == "not_met"]
    assert [c.criterion for c in not_met] == ([failed] if failed else [])
    assert all(c.explanation for c in not_met)


async def test_formation_sans_condition_relevee(db_session: AsyncSession):
    """L'ISB ne publie pas de condition pour LIC-DAFF : aucun verdict n'est inventé."""
    result = await eligibility(db_session, "LIC-DAFF", **BACHELOR, bac_section="mathematiques")
    assert result.status == "no_official_condition" and result.verdicts == []


@pytest.mark.parametrize(
    ("years", "average", "expected", "failed"),
    [
        (2, "10.90", "met", None),
        (2, "9.50", "not_met", ("min_average", "10.00", "9.50")),
        (0, "10.90", "not_met", ("min_validated_years", "1", "0")),
    ],
    ids=["admissible", "moyenne", "annees"],
)
async def test_verdict_pour_un_etudiant_en_transfert(
    api,
    db_session: AsyncSession,
    years: int,
    average: str,
    expected: str,
    failed: tuple[str, str, str] | None,
):
    """Entrée en 2e année : règle propre à ce test, l'école n'en publie pas."""
    body = {
        "programme_id": str(await programme_id(db_session, "LIC-INFO")),
        "academic_year": YEAR,
        "entry_level": 2,
        "applicant_category": "transfer_student",
        "min_validated_years": 1,
        "min_average": "10.00",
        "average_basis": "last_year_average",
        "summary_fr": "Une année validée, moyenne de 10.",
        "valid_from": D,
    }
    r = await api.post(f"/staff/catalogue/{CONDITIONS}", json=body, headers=H_IIT)
    assert r.status_code == 201, r.text
    assert (await publish(api, CONDITIONS, r.json()["id"], H_IIT)).status_code == 200

    result = await eligibility(
        db_session,
        "LIC-INFO",
        applicant_category="transfer_student",
        entry_level=2,
        highest_diploma="other_higher_education",
        validated_years=years,
        last_year_average=average,
    )
    assert result.status == expected
    not_met = [
        (c.criterion, str(c.expected), str(c.actual))
        for c in result.criteria
        if c.status == "not_met"
    ]
    assert not_met == ([failed] if failed else [])
