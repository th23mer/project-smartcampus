"""Tests SA-97 : tableau de suivi des candidats (périmètres, filtres, compteurs, fiche)."""

from __future__ import annotations

import uuid

import httpx
import pytest
from sqlalchemy import text

from tests.api.conftest import World, headers
from tests.api.test_appointments import _second_candidate, dossier, slot
from tests.api.test_preregistrations import YEAR

pytestmark = pytest.mark.db

URL = "/candidate-tracking"


@pytest.fixture
async def campaign(world: World) -> World:
    await world.condition(YEAR)
    await world.commit()
    return world


async def listed(api: httpx.AsyncClient, h: dict[str, str], **params: str) -> dict:
    r = await api.get(URL, params=params, headers=h)
    assert r.status_code == 200, r.text
    return r.json()


def ids(page: dict) -> set[str]:
    return {i["preregistration_id"] for i in page["items"]}


async def test_ligne_complete_avec_rendez_vous(campaign: World, api: httpx.AsyncClient) -> None:
    w, lead = campaign, campaign.h_lead_a()
    s = await slot(api, lead, location="Salle B12 (test)")
    pid = await dossier(api, w, w.h_candidate())
    assert ids(await listed(api, lead, appointment="none")) == {pid}

    r = await api.post(
        "/appointments",
        json={"preregistration_id": pid, "slot_id": s["id"]},
        headers=w.h_candidate(),
    )
    assert r.status_code == 201, r.text
    [row] = (await listed(api, lead, appointment="upcoming"))["items"]
    assert row["full_name"].startswith("Compte de test")
    assert row["programme"]["code"] == w.programme_code
    assert row["status"] == "under_review"
    assert (row["test_status"], row["report_validated"]) == ("graded", True)
    assert row["appointment"]["status"] == "scheduled"
    assert row["appointment"]["location"] == "Salle B12 (test)"
    assert ids(await listed(api, lead, appointment="none")) == set()

    detail = (await api.get(f"{URL}/{pid}", headers=lead)).json()
    assert detail["profile"]["academic_records"][0]["record_type"] == "bac"
    assert [a["id"] for a in detail["appointments"]] == [r.json()["id"]]


async def test_creneaux_proposes(campaign: World, api: httpx.AsyncClient) -> None:
    w, lead = campaign, campaign.h_lead_a()
    s = await slot(api, lead)
    pid = await dossier(api, w, w.h_candidate())
    body = {"preregistration_id": pid, "type": "interview", "proposed_slot_ids": [s["id"]]}
    assert (await api.post("/appointments", json=body, headers=lead)).status_code == 201
    [row] = (await listed(api, lead, appointment="to_choose"))["items"]
    assert row["appointment"]["status"] == "proposed" and row["appointment"]["starts_at"] is None
    assert ids(await listed(api, lead, appointment="upcoming")) == set()


async def test_filtres_et_compteurs(campaign: World, api: httpx.AsyncClient) -> None:
    w, lead = campaign, campaign.h_lead_a()
    first = await dossier(api, w, w.h_candidate())
    second = await dossier(api, w, await _second_candidate(w))
    r = await api.post(
        f"/preregistrations/{second}/transitions",
        json={"target_status": "incomplete", "reason": "Relevé illisible"},
        headers=lead,
    )
    assert r.status_code == 200, r.text

    page = await listed(api, lead)
    assert ids(page) == {first, second}
    assert page["counts"] == {"under_review": 1, "incomplete": 1}
    page = await listed(api, lead, status="incomplete")
    assert ids(page) == {second} and page["meta"]["total_items"] == 1
    assert page["counts"] == {
        "under_review": 1,
        "incomplete": 1,
    }  # l'état ne change pas les compteurs

    assert ids(await listed(api, lead, q="CANDIDAT-2- test")) == {second}
    assert ids(await listed(api, lead, q="%")) == set()  # caractère joker pris au mot
    assert ids(await listed(api, lead, programme_id=str(w.isb_programme))) == set()
    assert ids(await listed(api, lead, academic_year="2030-2031")) == set()
    page = await listed(api, lead, page_size="1", page="2")
    assert len(page["items"]) == 1 and page["meta"]["total_pages"] == 2


async def test_perimetres(campaign: World, api: httpx.AsyncClient) -> None:
    w = campaign
    draft = await dossier(api, w, w.h_candidate(), submit=False)
    assert ids(await listed(api, w.h_lead_a())) == set()  # un brouillon reste privé
    assert (await api.get(f"{URL}/{draft}", headers=w.h_lead_a())).status_code == 404

    pid = await dossier(api, w, await _second_candidate(w))
    assert ids(await listed(api, w.h_lead_a())) == {pid}
    assert ids(await listed(api, w.h_isb())) == set()
    assert (await api.get(f"{URL}/{pid}", headers=w.h_isb())).status_code == 404
    for h in (w.h_candidate(), w.h_direction(), w.h_admin()):
        assert (await api.get(URL, headers=h)).status_code == 403
        assert (await api.get(f"{URL}/{pid}", headers=h)).status_code == 403
    assert (await api.get(f"{URL}/{uuid.uuid4()}", headers=w.h_lead_a())).status_code == 404


async def test_responsable_entretiens(campaign: World, api: httpx.AsyncClient) -> None:
    """Dossiers à l'étape d'entretien seulement, et rendez-vous d'entretien seulement."""
    w, lead = campaign, campaign.h_lead_a()
    interviewer = headers("interview_lead", user=await w.user("entretiens"))
    s = await slot(api, lead, type="advisory")
    pid = await dossier(api, w, w.h_candidate())
    r = await api.post(
        "/appointments",
        json={"preregistration_id": pid, "slot_id": s["id"]},
        headers=w.h_candidate(),
    )
    assert r.status_code == 201, r.text
    assert ids(await listed(api, interviewer)) == set()
    await w.session.execute(
        text("UPDATE preregistration SET status = 'interview_stage' WHERE id = CAST(:id AS uuid)"),
        {"id": pid},
    )
    [row] = (await listed(api, interviewer, appointment="none"))["items"]
    assert row["preregistration_id"] == pid and row["appointment"] is None
    [row] = (await listed(api, lead, appointment="upcoming"))["items"]
    assert row["appointment"]["type"] == "advisory"
