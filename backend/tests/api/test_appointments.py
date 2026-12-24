"""Tests SA-75 : créneaux, rendez-vous (réservation directe, proposition par le staff,
blocage du créneau, confirmation, annulation, constat), export .ics et notifications.

Base `db-test` réelle, transaction annulée à la fin de chaque test (voir `conftest.py`).
"""

from __future__ import annotations

import uuid
from datetime import UTC, datetime, timedelta
from typing import Any

import httpx
import pytest
from sqlalchemy import text
from sqlalchemy.ext.asyncio import AsyncSession

from tests.api.conftest import World, headers
from tests.conftest import make_settings
from app.core.tokens import decode_access_token
from tests.api.test_preregistrations import FULL_PROFILE, YEAR

pytestmark = pytest.mark.db


def at(days: int, hour: int = 9) -> str:
    base = datetime.now(UTC).replace(minute=0, second=0, microsecond=0) + timedelta(days=days)
    return base.replace(hour=hour).isoformat()


async def slot(
    api: httpx.AsyncClient, h: dict[str, str], days: int = 3, hour: int = 9, **over: Any
) -> dict:
    body = {"type": "interview", "starts_at": at(days, hour), "ends_at": at(days, hour + 1)}
    body.update(over)
    r = await api.post("/appointment-slots", json=body, headers=h)
    assert r.status_code == 201, r.text
    return r.json()


async def qcm(world: World, pid: str, status: str = "graded", *, validated: bool = True) -> None:
    """Passation de QCM du dossier, écrite en base ; par défaut, rapport validé (SA-80)."""
    await world.session.execute(
        text(
            "INSERT INTO mcq_attempt"
            " (preregistration_id, status, question_count, expires_at, reviewed_by, reviewed_at)"
            " VALUES (:pid, :status, 12, now() + interval '7 days', CAST(:by AS uuid),"
            " CASE WHEN CAST(:by AS uuid) IS NULL THEN NULL ELSE now() END)"
        ),
        {
            "pid": pid,
            "status": status,
            "by": world.lead_a if status == "graded" and validated else None,
        },
    )
    await world.commit()


async def dossier(
    api: httpx.AsyncClient,
    world: World,
    h: dict[str, str],
    *,
    submit: bool = True,
    mcq_done: bool = True,
) -> str:
    """Profil complet + pré-inscription (soumise → under_review + QCM terminé, sinon brouillon)."""
    r = await api.put("/candidates/me/profile", json=FULL_PROFILE, headers=h)
    assert r.status_code == 200, r.text
    await world.documents(decode_access_token(make_settings(), h["Authorization"].split()[1]).user_id)
    r = await api.post(
        "/preregistrations",
        json={
            "programme_id": str(world.programme),
            "academic_year": YEAR,
            "consents": {"data_processing": True},
        },
        headers=h,
    )
    assert r.status_code == 201, r.text
    pid = r.json()["id"]
    if submit:
        r = await api.post(
            f"/preregistrations/{pid}/transitions",
            json={"target_status": "submitted"},
            headers=h,
        )
        assert r.json()["status"] == "under_review", r.text
        if mcq_done:
            await qcm(world, pid)
    return pid


async def move(
    api: httpx.AsyncClient, aid: str, target: str, h: dict[str, str], reason: str | None = None
) -> httpx.Response:
    return await api.post(
        f"/appointments/{aid}/transitions",
        json={"target_status": target, "reason": reason},
        headers=h,
    )


@pytest.fixture
async def campaign(world: World) -> World:
    await world.condition(YEAR)
    await world.commit()
    return world


async def _second_candidate(world: World) -> dict[str, str]:
    other = await world.user("candidat-2", "candidate")
    await world.commit()
    return headers("candidate", user=other)


# --- Créneaux ------------------------------------------------------------------------------------


async def test_creneaux_publication_et_lecture(campaign: World, api: httpx.AsyncClient) -> None:
    w = campaign
    s = await slot(api, w.h_lead_a(), location="Salle B12 (test)")
    assert s["status"] == "open" and s["booked"] == 0 and s["capacity"] == 1
    assert s["institution_id"] == str(w.iit)

    # Chevauchement pour le même responsable → 409 ; créneau passé → 422.
    r = await api.post(
        "/appointment-slots",
        json={"type": "interview", "starts_at": at(3, 9), "ends_at": at(3, 10)},
        headers=w.h_lead_a(),
    )
    assert r.status_code == 409 and r.json()["error"]["details"]["reason"] == "staff_overlap"
    r = await api.post(
        "/appointment-slots",
        json={"type": "interview", "starts_at": at(-1), "ends_at": at(-1, 10)},
        headers=w.h_lead_a(),
    )
    assert r.status_code == 422

    # Candidat : voit le créneau libre, ne peut pas en créer.
    r = await api.get("/appointment-slots", headers=w.h_candidate())
    assert [x["id"] for x in r.json()["items"]] == [s["id"]]
    r = await api.post(
        "/appointment-slots",
        json={"type": "interview", "starts_at": at(5), "ends_at": at(5, 10)},
        headers=w.h_candidate(),
    )
    assert r.status_code == 403
    # Responsable ISB : hors périmètre.
    assert (await api.get("/appointment-slots", headers=w.h_isb())).json()["items"] == []
    r = await api.patch(
        f"/appointment-slots/{s['id']}", json={"status": "closed"}, headers=w.h_isb()
    )
    assert r.status_code == 404


# --- Réservation directe et blocage --------------------------------------------------------------


async def test_reservation_bloque_le_creneau(campaign: World, api: httpx.AsyncClient) -> None:
    w = campaign
    s = await slot(api, w.h_lead_a())
    pid = await dossier(api, w, w.h_candidate())
    r = await api.post(
        "/appointments",
        json={"preregistration_id": pid, "slot_id": s["id"]},
        headers=w.h_candidate(),
    )
    assert r.status_code == 201, r.text
    appt = r.json()
    assert appt["status"] == "scheduled" and appt["booked_via"] == "candidate_ui"
    assert appt["slot"]["status"] == "closed" and appt["slot"]["booked"] == 1

    # Le créneau n'est plus proposé aux candidats ; un autre candidat ne peut pas le prendre.
    assert (await api.get("/appointment-slots", headers=w.h_candidate())).json()["items"] == []
    h2 = await _second_candidate(w)
    pid2 = await dossier(api, w, h2)
    r = await api.post(
        "/appointments", json={"preregistration_id": pid2, "slot_id": s["id"]}, headers=h2
    )
    assert r.status_code == 409
    assert r.json()["error"]["code"] == "SLOT_UNAVAILABLE"
    assert r.json()["error"]["details"]["reason"] == "already_booked"

    # Notification enregistrée pour le candidat.
    notes = (await api.get("/notifications", headers=w.h_candidate())).json()["items"]
    assert [n["type"] for n in notes] == ["appointment_confirmed"]
    r = await api.post(f"/notifications/{notes[0]['id']}/read", headers=w.h_candidate())
    assert r.status_code == 204
    unread = await api.get("/notifications", headers=w.h_candidate(), params={"unread": True})
    assert unread.json()["items"] == []
    # Le candidat 2 ne voit pas le rendez-vous du candidat 1.
    assert (await api.get(f"/appointments/{appt['id']}", headers=h2)).status_code == 404


async def test_regles_de_reservation(campaign: World, api: httpx.AsyncClient) -> None:
    w = campaign
    interview = await slot(api, w.h_lead_a(), 3)
    advisory = await slot(api, w.h_lead_a(), 4, type="advisory")
    isb_slot = await slot(api, w.h_isb(), 3)
    draft = await dossier(api, w, w.h_candidate(), submit=False)
    hc = w.h_candidate()

    # Brouillon : pas d'entretien, mais un rendez-vous conseiller est possible.
    r = await api.post(
        "/appointments", json={"preregistration_id": draft, "slot_id": interview["id"]}, headers=hc
    )
    assert r.status_code == 409 and r.json()["error"]["code"] == "INVALID_STATUS_TRANSITION"
    assert r.json()["error"]["details"]["allowed_preregistration_statuses"] == [
        "interview_stage",
        "under_review",
    ]
    r = await api.post(
        "/appointments", json={"preregistration_id": draft, "slot_id": advisory["id"]}, headers=hc
    )
    assert r.status_code == 201 and r.json()["type"] == "advisory"

    # Dossier soumis, QCM terminé : créneau d'un autre établissement refusé ; un seul entretien.
    await api.post(
        f"/preregistrations/{draft}/transitions", json={"target_status": "submitted"}, headers=hc
    )
    await qcm(w, draft)
    r = await api.post(
        "/appointments", json={"preregistration_id": draft, "slot_id": isb_slot["id"]}, headers=hc
    )
    assert r.status_code == 409
    assert r.json()["error"]["details"]["reason"] == "other_institution"
    r = await api.post(
        "/appointments", json={"preregistration_id": draft, "slot_id": interview["id"]}, headers=hc
    )
    assert r.status_code == 201
    second = await slot(api, w.h_lead_a(), 6)
    r = await api.post(
        "/appointments", json={"preregistration_id": draft, "slot_id": second["id"]}, headers=hc
    )
    assert r.status_code == 409 and r.json()["error"]["details"]["reason"] == "appointment_exists"


@pytest.mark.parametrize(
    ("status", "reason"),
    [
        *((s, "mcq_required") for s in (None, "assigned", "in_progress", "expired", "cancelled")),
        *((s, "mcq_report_pending") for s in ("submitted", "graded")),
    ],
)
async def test_entretien_refuse_sans_rapport_valide(
    campaign: World, api: httpx.AsyncClient, status: str | None, reason: str
) -> None:
    """QCM non terminé ou rapport non validé : ni réservation, ni proposition du staff."""
    w = campaign
    s = await slot(api, w.h_lead_a())
    pid = await dossier(api, w, w.h_candidate(), mcq_done=False)
    if status:
        await qcm(w, pid, status, validated=False)
    booking = {"preregistration_id": pid, "slot_id": s["id"]}
    proposal = {"preregistration_id": pid, "type": "interview", "proposed_slot_ids": [s["id"]]}
    for body, h in ((booking, w.h_candidate()), (proposal, w.h_lead_a())):
        r = await api.post("/appointments", json=body, headers=h)
        assert r.status_code == 409, r.text
        assert r.json()["error"]["details"]["reason"] == reason


# --- Proposition par le staff --------------------------------------------------------------------


async def test_proposition_puis_choix(campaign: World, api: httpx.AsyncClient) -> None:
    w = campaign
    a = await slot(api, w.h_lead_a(), 3)
    b = await slot(api, w.h_lead_a(), 4)
    c = await slot(api, w.h_lead_a(), 5)
    pid = await dossier(api, w, w.h_candidate())

    r = await api.post(
        "/appointments",
        json={"preregistration_id": pid, "slot_id": a["id"], "type": "interview"},
        headers=w.h_lead_a(),
    )
    assert r.status_code == 422  # le staff propose (proposed_slot_ids), il ne réserve pas
    r = await api.post(
        "/appointments",
        json={
            "preregistration_id": pid,
            "type": "interview",
            "proposed_slot_ids": [a["id"], b["id"]],
        },
        headers=w.h_lead_a(),
    )
    assert r.status_code == 201, r.text
    appt = r.json()
    assert appt["status"] == "proposed" and appt["slot"] is None
    assert appt["proposed_slot_ids"] == [a["id"], b["id"]]

    hc = w.h_candidate()
    r = await api.post(f"/appointments/{appt['id']}/book", json={"slot_id": c["id"]}, headers=hc)
    assert r.status_code == 409 and r.json()["error"]["details"]["reason"] == "not_proposed"
    r = await api.post(f"/appointments/{appt['id']}/book", json={"slot_id": b["id"]}, headers=hc)
    assert r.status_code == 200 and r.json()["status"] == "scheduled"
    assert r.json()["slot"]["id"] == b["id"]
    # Le créneau non choisi reste libre.
    free = {x["id"] for x in (await api.get("/appointment-slots", headers=hc)).json()["items"]}
    assert free == {a["id"], c["id"]}
    r = await api.post(f"/appointments/{appt['id']}/book", json={"slot_id": a["id"]}, headers=hc)
    assert r.status_code == 409 and r.json()["error"]["code"] == "INVALID_STATUS_TRANSITION"


# --- Confirmation, annulation, constat -----------------------------------------------------------


async def test_confirmation_ics_et_annulation(campaign: World, api: httpx.AsyncClient) -> None:
    w = campaign
    hc = w.h_candidate()
    s = await slot(api, w.h_lead_a(), location="Salle B12, IIT (test)")
    pid = await dossier(api, w, hc)
    aid = (
        await api.post(
            "/appointments", json={"preregistration_id": pid, "slot_id": s["id"]}, headers=hc
        )
    ).json()["id"]

    r = await move(api, aid, "confirmed", hc)
    assert r.status_code == 200 and r.json()["confirmed_at"] is not None
    r = await api.get(f"/appointments/{aid}/calendar.ics", headers=hc)
    assert r.status_code == 200 and r.headers["content-type"].startswith("text/calendar")
    assert "BEGIN:VEVENT" in r.text and "DTSTART:" in r.text and "STATUS:CONFIRMED" in r.text
    assert "Salle B12\\, IIT (test)" in r.text

    r = await move(api, aid, "completed", hc)
    assert r.status_code == 403  # constat réservé au staff
    r = await move(api, aid, "cancelled", hc)
    assert r.status_code == 200 and r.json()["status"] == "cancelled"
    # Le créneau à venir est libéré automatiquement.
    slots = (await api.get("/appointment-slots", headers=hc)).json()["items"]
    assert [x["id"] for x in slots] == [s["id"]] and slots[0]["status"] == "open"
    types = [n["type"] for n in (await api.get("/notifications", headers=hc)).json()["items"]]
    assert sorted(types) == ["appointment_cancelled", "appointment_confirmed"]
    r = await api.get(f"/appointments/{aid}/calendar.ics", headers=hc)
    assert r.status_code == 409


async def test_constat_par_le_staff(
    campaign: World, api: httpx.AsyncClient, db_session: AsyncSession
) -> None:
    w = campaign
    hc = w.h_candidate()
    s = await slot(api, w.h_lead_a())
    pid = await dossier(api, w, hc)
    aid = (
        await api.post(
            "/appointments", json={"preregistration_id": pid, "slot_id": s["id"]}, headers=hc
        )
    ).json()["id"]
    await move(api, aid, "confirmed", hc)

    r = await move(api, aid, "completed", w.h_lead_a())
    assert r.status_code == 409  # pas avant l'heure prévue
    r = await move(api, aid, "cancelled", w.h_lead_a())
    assert r.status_code == 422  # motif obligatoire pour le staff

    # Le rendez-vous est passé (on recule le créneau d'une semaine).
    await db_session.execute(
        text(
            "UPDATE appointment_slot SET starts_at = starts_at - interval '10 days', "
            "ends_at = ends_at - interval '10 days' WHERE id = :id"
        ),
        {"id": s["id"]},
    )
    await db_session.commit()
    r = await move(api, aid, "completed", w.h_lead_a())
    assert r.status_code == 200 and r.json()["status"] == "completed"
    r = await move(api, aid, "no_show", w.h_lead_a())
    assert r.status_code == 409 and r.json()["error"]["details"]["allowed"] == []

    # Le responsable entretiens voit les entretiens ; le responsable ISB non.
    h_int = headers("interview_lead", user=w.lead_a)
    assert len((await api.get("/appointments", headers=h_int)).json()["items"]) == 1
    assert (await api.get(f"/appointments/{aid}", headers=w.h_isb())).status_code == 404


async def test_annulation_du_creneau_et_retrait_du_dossier(
    campaign: World, api: httpx.AsyncClient
) -> None:
    w = campaign
    hc = w.h_candidate()
    s1 = await slot(api, w.h_lead_a(), 3)
    pid = await dossier(api, w, hc)
    aid = (
        await api.post(
            "/appointments", json={"preregistration_id": pid, "slot_id": s1["id"]}, headers=hc
        )
    ).json()["id"]

    # Un créneau réservé ne se déplace pas ; l'annuler annule le rendez-vous.
    r = await api.patch(
        f"/appointment-slots/{s1['id']}", json={"starts_at": at(8)}, headers=w.h_lead_a()
    )
    assert r.status_code == 409 and r.json()["error"]["details"]["reason"] == "slot_booked"
    r = await api.patch(
        f"/appointment-slots/{s1['id']}", json={"status": "cancelled"}, headers=w.h_lead_a()
    )
    assert r.status_code == 422  # motif obligatoire
    r = await api.patch(
        f"/appointment-slots/{s1['id']}",
        json={"status": "cancelled", "reason": "Jury indisponible"},
        headers=w.h_lead_a(),
    )
    assert r.status_code == 200 and r.json()["status"] == "cancelled"
    appt = (await api.get(f"/appointments/{aid}", headers=hc)).json()
    assert appt["status"] == "cancelled" and "Jury indisponible" in appt["cancel_reason"]

    # Nouveau rendez-vous, puis retrait du dossier : le créneau est libéré.
    s2 = await slot(api, w.h_lead_a(), 4)
    r = await api.post(
        "/appointments", json={"preregistration_id": pid, "slot_id": s2["id"]}, headers=hc
    )
    assert r.status_code == 201
    r = await api.post(
        f"/preregistrations/{pid}/transitions", json={"target_status": "withdrawn"}, headers=hc
    )
    assert r.json()["status"] == "withdrawn"
    free = (await api.get("/appointment-slots", headers=hc)).json()["items"]
    assert [x["id"] for x in free] == [s2["id"]]


async def test_idempotence_et_anonyme(
    campaign: World, api: httpx.AsyncClient, api_raw: httpx.AsyncClient
) -> None:
    w = campaign
    s = await slot(api, w.h_lead_a())
    pid = await dossier(api, w, w.h_candidate())
    body = {"preregistration_id": pid, "slot_id": s["id"]}
    r = await api_raw.post("/appointments", json=body, headers=w.h_candidate())
    assert r.status_code == 422  # Idempotency-Key obligatoire
    key = {"Idempotency-Key": str(uuid.uuid4())}
    first = await api_raw.post("/appointments", json=body, headers={**w.h_candidate(), **key})
    again = await api_raw.post("/appointments", json=body, headers={**w.h_candidate(), **key})
    assert first.status_code == again.status_code == 201
    assert again.headers.get("Idempotent-Replayed") == "true"
    assert (await api.get("/appointments")).status_code == 401
    assert (await api.get("/appointment-slots")).status_code == 401


async def _staff_notes(api: httpx.AsyncClient, w: World) -> list[str]:
    items = (await api.get("/notifications", headers=w.h_lead_a())).json()["items"]
    return sorted(n["type"] for n in items)


async def test_responsable_notifie(campaign: World, api: httpx.AsyncClient) -> None:
    """Réservation, annulation par le candidat et retrait du dossier préviennent le responsable ;
    son propre geste ne le notifie pas."""
    w, hc = campaign, campaign.h_candidate()
    s = await slot(api, w.h_lead_a())
    pid = await dossier(api, w, hc)
    body = {"preregistration_id": pid, "slot_id": s["id"]}

    aid = (await api.post("/appointments", json=body, headers=hc)).json()["id"]
    [note] = (await api.get("/notifications", headers=w.h_lead_a())).json()["items"]
    assert note["type"] == "appointment_confirmed" and "entretien" in note["title"]
    assert note["entity_id"] == aid and note["link"] is None and "Créneau" in note["body"]

    assert (await move(api, aid, "cancelled", hc)).status_code == 200
    assert await _staff_notes(api, w) == ["appointment_cancelled", "appointment_confirmed"]

    aid = (await api.post("/appointments", json=body, headers=hc)).json()["id"]
    r = await move(api, aid, "cancelled", w.h_lead_a(), "Jury indisponible")
    assert r.status_code == 200
    assert (await _staff_notes(api, w)).count("appointment_cancelled") == 1
    # Annulé par l'établissement : le créneau reste fermé, le responsable le rouvre s'il le veut.
    r = await api.post("/appointments", json=body, headers=hc)
    assert r.status_code == 409 and r.json()["error"]["code"] == "SLOT_UNAVAILABLE"
    r = await api.patch(
        f"/appointment-slots/{s['id']}", json={"status": "open"}, headers=w.h_lead_a()
    )
    assert r.status_code == 200 and r.json()["status"] == "open"

    await api.post("/appointments", json=body, headers=hc)
    r = await api.post(
        f"/preregistrations/{pid}/transitions", json={"target_status": "withdrawn"}, headers=hc
    )
    assert r.status_code == 200
    assert (await _staff_notes(api, w)).count("appointment_cancelled") == 2
