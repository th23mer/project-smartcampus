"""Tests SA-90 : types de rendez-vous réservables pour un dossier (`GET /appointments/options`)."""

from __future__ import annotations

import httpx
import pytest

from tests.api.conftest import World
from tests.api.test_appointments import _second_candidate, dossier, qcm, slot
from tests.api.test_preregistrations import YEAR

pytestmark = pytest.mark.db


@pytest.fixture
async def campaign(world: World) -> World:
    await world.condition(YEAR)
    await world.commit()
    return world


async def options(api: httpx.AsyncClient, h: dict[str, str], pid: str) -> dict[str, str | None]:
    r = await api.get("/appointments/options", params={"preregistration_id": pid}, headers=h)
    assert r.status_code == 200, r.text
    return {o["type"]: o["blocked_reason"] for o in r.json()}


async def test_raisons_de_blocage(campaign: World, api: httpx.AsyncClient) -> None:
    w, hc = campaign, campaign.h_candidate()
    pid = await dossier(api, w, hc, mcq_done=False)
    assert await options(api, hc, pid) == {
        "interview": "mcq_required",
        "enrolment": "status",
        "advisory": None,
    }
    await qcm(w, pid, validated=False)
    assert (await options(api, hc, pid))["interview"] == "mcq_report_pending"


async def test_reservable_puis_deja_pris(campaign: World, api: httpx.AsyncClient) -> None:
    w, hc = campaign, campaign.h_candidate()
    s = await slot(api, w.h_lead_a())
    pid = await dossier(api, w, hc)
    assert (await options(api, hc, pid))["interview"] is None
    body = {"preregistration_id": pid, "slot_id": s["id"]}
    assert (await api.post("/appointments", json=body, headers=hc)).status_code == 201
    assert (await options(api, hc, pid))["interview"] == "appointment_exists"


async def test_dossier_d_un_autre(campaign: World, api: httpx.AsyncClient) -> None:
    pid = await dossier(api, campaign, campaign.h_candidate())
    other = await _second_candidate(campaign)
    r = await api.get("/appointments/options", params={"preregistration_id": pid}, headers=other)
    assert r.status_code == 404
