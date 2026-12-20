"""SA-76 : rendez-vous guidé dans le chat, de la demande à la réservation confirmée.

Aucun LLM configuré : tout le parcours doit fonctionner par le code (boutons et textes simples).
"""

from __future__ import annotations

from datetime import UTC, datetime
from typing import Any

import httpx
import pytest
from sqlalchemy import text

from app.agents.scenarios.appointment import SCENARIO, parse_slot
from app.agents.scenarios.base import Choice
from app.agents.tools_registry import Confirmation, execute_tool, values_hash
from app.core.security import CurrentUser, Role
from tests.api.conftest import World
from tests.api.e3_helpers import send, visitor_with_messages
from tests.api.test_agent_chat import assistant, button, click
from tests.api.test_agent_config import make_ctx, switch
from tests.api.test_appointments import _second_candidate, dossier, slot
from tests.api.test_preregistrations import YEAR

pytestmark = pytest.mark.db

ASK = "Je veux prendre rendez-vous"


@pytest.fixture
async def campaign(world: World) -> World:
    await world.condition(YEAR)
    await world.commit()
    return world


async def start(api: httpx.AsyncClient, h: dict[str, str]) -> tuple[str, dict[str, Any]]:
    conv = (await api.post("/conversations", json={}, headers=h)).json()["id"]
    return conv, assistant(await send(api, conv, ASK, headers=h))


async def to_confirm(
    api: httpx.AsyncClient, h: dict[str, str], pid: str, reason: str, slot_id: str
) -> tuple[str, dict[str, Any]]:
    """Déroule le scénario jusqu'au récapitulatif."""
    conv, msg = await start(api, h)
    msg = assistant(await click(api, conv, button(msg, value=pid), h))
    msg = assistant(await click(api, conv, button(msg, value=reason), h))
    msg = assistant(await click(api, conv, button(msg, value=slot_id), h))
    return conv, msg


async def booked(api: httpx.AsyncClient, h: dict[str, str]) -> list[dict[str, Any]]:
    return (await api.get("/appointments", headers=h)).json()["items"]


def values(msg: dict[str, Any]) -> list[str]:
    return [a["payload"]["value"] for a in msg["suggested_actions"] if a["type"] == "choose"]


async def test_conseiller_des_le_brouillon_de_bout_en_bout(
    campaign: World, api: httpx.AsyncClient, db_conn
) -> None:
    w, h = campaign, campaign.h_candidate()
    s = await slot(api, w.h_lead_a(), type="advisory", location="Salle B12 (test)")
    pid = await dossier(api, w, h, submit=False)

    conv, msg = await to_confirm(api, h, pid, "advisory", s["id"])
    # Récapitulatif complet, confirmation explicite, et rien d'écrit avant le « oui ».
    for part in (YEAR, "Parler à un conseiller", "Salle B12 (test)", "heure de Tunis"):
        assert part in msg["text"]
    yes = next(a for a in msg["suggested_actions"] if a["payload"].get("value") == "yes")
    assert yes["requires_confirmation"] is True
    assert await booked(api, h) == []

    msg = assistant(await send(api, conv, "oui", headers=h))
    assert "C'est réservé" in msg["text"]
    [appt] = await booked(api, h)
    assert (appt["type"], appt["status"], appt["booked_via"]) == (
        "advisory",
        "scheduled",
        "agent_tool",
    )
    assert appt["slot"]["id"] == s["id"] and appt["preregistration_id"] == pid
    logged = await db_conn.execute(
        text(
            "SELECT status FROM agent_action_log"
            " WHERE conversation_id = :c AND tool_name = 'book_appointment'"
        ),
        {"c": conv},
    )
    assert logged.scalars().all() == ["succeeded"]


@pytest.mark.parametrize("answer", ["non", "annuler"])
async def test_sans_confirmation_rien_n_est_reserve(
    campaign: World, api: httpx.AsyncClient, answer: str
) -> None:
    w, h = campaign, campaign.h_candidate()
    s = await slot(api, w.h_lead_a(), type="advisory")
    pid = await dossier(api, w, h, submit=False)
    conv, _ = await to_confirm(api, h, pid, "advisory", s["id"])
    assistant(await send(api, conv, answer, headers=h))
    assert await booked(api, h) == []


async def test_entretien_apres_la_preinscription_et_le_qcm(
    campaign: World, api: httpx.AsyncClient
) -> None:
    w, h = campaign, campaign.h_candidate()
    await slot(api, w.h_lead_a())

    # Brouillon : l'entretien vient après la préinscription.
    pid = await dossier(api, w, h, submit=False)
    conv, msg = await start(api, h)
    msg = assistant(await click(api, conv, button(msg, value=pid), h))
    assert values(msg) == ["advisory", "interview_not_ready"]
    msg = assistant(await send(api, conv, "entretien", headers=h))
    assert "soumis et vérifié" in msg["text"]

    # Dossier vérifié, QCM pas fait : le test d'abord.
    r = await api.post(
        f"/preregistrations/{pid}/transitions", json={"target_status": "submitted"}, headers=h
    )
    assert r.json()["status"] == "under_review"
    conv, msg = await start(api, h)
    msg = assistant(await click(api, conv, button(msg, value=pid), h))
    assert values(msg) == ["advisory", "interview_mcq_required"]
    msg = assistant(await send(api, conv, "entretien", headers=h))
    assert "après le test" in msg["text"]
    assert [a["type"] for a in msg["suggested_actions"]] == ["start_interview_mcq"]
    assert await booked(api, h) == []


async def test_entretien_reserve_une_fois_le_qcm_termine(
    campaign: World, api: httpx.AsyncClient
) -> None:
    w, h = campaign, campaign.h_candidate()
    s = await slot(api, w.h_lead_a())
    pid = await dossier(api, w, h)  # vérifié + QCM terminé
    conv, _ = await to_confirm(api, h, pid, "interview", s["id"])
    assistant(await send(api, conv, "oui", headers=h))
    assert [a["type"] for a in await booked(api, h)] == ["interview"]


async def test_creneaux_filtres_par_type_et_etablissement(
    campaign: World, api: httpx.AsyncClient
) -> None:
    w, h = campaign, campaign.h_candidate()
    good = await slot(api, w.h_lead_a(), 3, type="advisory")
    await slot(api, w.h_lead_a(), 4)  # entretien
    await slot(api, w.h_isb(), 3, type="advisory")  # autre établissement
    pid = await dossier(api, w, h, submit=False)
    conv, msg = await start(api, h)
    msg = assistant(await click(api, conv, button(msg, value=pid), h))
    msg = assistant(await click(api, conv, button(msg, value="advisory"), h))
    assert values(msg) == [good["id"]]


async def test_creneau_pris_entre_temps(campaign: World, api: httpx.AsyncClient) -> None:
    """Pris avant le clic : liste à jour. Pris avant le « oui » : refus et bouton pour reprendre."""
    w, h = campaign, campaign.h_candidate()
    first = await slot(api, w.h_lead_a(), 3, type="advisory")
    second = await slot(api, w.h_lead_a(), 4, type="advisory")
    pid = await dossier(api, w, h, submit=False)
    h2 = await _second_candidate(w)
    pid2 = await dossier(api, w, h2, submit=False)

    async def taken_by_other(slot_id: str) -> None:
        r = await api.post(
            "/appointments", json={"preregistration_id": pid2, "slot_id": slot_id}, headers=h2
        )
        assert r.status_code == 201, r.text

    conv, msg = await start(api, h)
    msg = assistant(await click(api, conv, button(msg, value=pid), h))
    msg = assistant(await click(api, conv, button(msg, value="advisory"), h))
    stale = button(msg, value=first["id"])
    await taken_by_other(first["id"])
    msg = assistant(await click(api, conv, stale, h))
    assert "n'est plus disponible" in msg["text"] and values(msg) == [second["id"]]

    msg = assistant(await click(api, conv, button(msg, value=second["id"]), h))
    [other] = await booked(api, h2)
    r = await api.post(
        f"/appointments/{other['id']}/transitions", json={"target_status": "cancelled"}, headers=h2
    )
    assert r.status_code == 200
    await taken_by_other(second["id"])
    msg = assistant(await send(api, conv, "oui", headers=h))
    assert "Rien n'a été réservé" in msg["text"]
    assert [a["type"] for a in msg["suggested_actions"]] == ["book_appointment"]
    assert await booked(api, h) == []


async def test_aucun_creneau_puis_rendez_vous_deja_en_cours(
    campaign: World, api: httpx.AsyncClient
) -> None:
    w, h = campaign, campaign.h_candidate()
    pid = await dossier(api, w, h, submit=False)
    conv, msg = await start(api, h)
    msg = assistant(await click(api, conv, button(msg, value=pid), h))
    msg = assistant(await click(api, conv, button(msg, value="advisory"), h))
    assert "Aucun créneau" in msg["text"]

    s = await slot(api, w.h_lead_a(), type="advisory")
    await api.post("/appointments", json={"preregistration_id": pid, "slot_id": s["id"]}, headers=h)
    conv, msg = await start(api, h)
    msg = assistant(await click(api, conv, button(msg, value=pid), h))
    assert "déjà un en cours" in msg["text"] and values(msg) == []


async def test_reserve_au_candidat_avec_un_dossier(campaign: World, api: httpx.AsyncClient) -> None:
    _, conv = await visitor_with_messages(api, ())
    msg = assistant(await send(api, conv, ASK))
    assert [a["type"] for a in msg["suggested_actions"]] == ["create_account"]

    _, msg = await start(api, campaign.h_candidate())  # compte, mais aucune préinscription
    assert [a["type"] for a in msg["suggested_actions"]] == ["start_preregistration"]


async def test_dossier_d_un_autre_candidat_refuse(
    campaign: World, api: httpx.AsyncClient, db_session
) -> None:
    """Même appelé directement, l'outil agit avec les droits du candidat connecté."""
    w = campaign
    s = await slot(api, w.h_lead_a(), type="advisory")
    h2 = await _second_candidate(w)
    other = await dossier(api, w, h2, submit=False)
    user = CurrentUser(id=w.candidate, roles=frozenset({Role.CANDIDATE}))
    caller = make_ctx(session=db_session, user=user).caller
    args = {"preregistration_id": other, "slot_id": s["id"]}
    refused = await execute_tool("book_appointment", args, caller)
    assert refused.error_code == "WRITE_REQUIRES_SCENARIO"
    # Une confirmation donnée pour une autre démarche, ou un autre créneau, ne vaut rien (SA-63).
    shown = {"preregistration": other, "slot": s["id"]}
    for scenario, confirmed in (
        ("preregistration", shown),
        ("appointment", {**shown, "slot": "autre"}),
    ):
        proof = Confirmation(scenario, values_hash(confirmed), datetime.now(UTC))
        outcome = await execute_tool(
            "book_appointment", args, caller, confirmation=proof, confirmed_values=shown
        )
        assert outcome.error_code == "CONFIRMATION_REQUIRED"
    proof = Confirmation("appointment", values_hash(shown), datetime.now(UTC))
    outcome = await execute_tool(
        "book_appointment", args, caller, confirmation=proof, confirmed_values=shown
    )
    assert outcome.error_code == "NOT_FOUND"
    assert await booked(api, h2) == []


async def test_outil_desactive_par_l_admin(campaign: World, api: httpx.AsyncClient) -> None:
    r = await switch(api, campaign, "book_appointment", False)
    assert r.status_code == 200, r.text
    _, msg = await start(api, campaign.h_candidate())
    assert "désactivée" in msg["text"]


async def test_responsable_annule_puis_nouveau_choix_dans_le_chat(
    campaign: World, api: httpx.AsyncClient
) -> None:
    """Le responsable retire un créneau déjà accepté : le candidat est prévenu et en choisit un
    autre dans le chat ; le créneau retiré n'est plus proposé."""
    w, h = campaign, campaign.h_candidate()
    first = await slot(api, w.h_lead_a(), 3, type="advisory")
    pid = await dossier(api, w, h, submit=False)
    conv, _ = await to_confirm(api, h, pid, "advisory", first["id"])
    assistant(await send(api, conv, "oui", headers=h))

    r = await api.patch(
        f"/appointment-slots/{first['id']}",
        json={"status": "cancelled", "reason": "Réunion imprévue"},
        headers=w.h_lead_a(),
    )
    assert r.status_code == 200, r.text
    notes = (await api.get("/notifications", headers=h)).json()["items"]
    cancelled = [n["body"] for n in notes if n["type"] == "appointment_cancelled"]
    assert len(cancelled) == 1 and "Réunion imprévue" in cancelled[0]

    second = await slot(api, w.h_lead_a(), 4, type="advisory")
    conv, msg = await start(api, h)
    # L'annulation est dite d'abord, avec son motif, puis la première question est posée.
    assert "annulé par l'établissement" in msg["text"] and "Réunion imprévue" in msg["text"]
    assert values(msg) == [pid]
    msg = assistant(await click(api, conv, button(msg, value=pid), h))
    assert "annulé" not in msg["text"]
    msg = assistant(await click(api, conv, button(msg, value="advisory"), h))
    assert values(msg) == [second["id"]]
    assistant(await click(api, conv, button(msg, value=second["id"]), h))
    assistant(await send(api, conv, "oui", headers=h))
    assert sorted(a["status"] for a in await booked(api, h)) == ["cancelled", "scheduled"]


SLOTS = [
    Choice("a", "jeudi 24/12/2026 à 09:00, sur place, Salle B12"),
    Choice("b", "jeudi 24/12/2026 à 14:30, en ligne"),
    Choice("c", "vendredi 25/12/2026 à 10:00, sur place, Salle B12"),
    Choice("d", "lundi 04/01/2027 à 10:00, sur place, Salle B12"),
]


@pytest.mark.parametrize(
    ("answer", "expected"),
    [
        ("jeudi matin", "a"),
        ("Jeudi après-midi svp", "b"),
        ("vendredi", "c"),
        ("le 25/12", "c"),
        ("le 4 janvier", "d"),
        ("le 25", "c"),
        ("14h30", "b"),
        ("à 9 heures", "a"),
        ("lundi à 10h", "d"),
        ("le premier", "a"),
        ("le plus tôt possible", "a"),
        ("le dernier", "d"),
        ("jeudi, le deuxième", "b"),
        ("jom3a", "c"),
        ("khmis sbe7", "a"),
        ("en ligne", "b"),
        ("vendredi 25/12/2026 à 10:00, sur place, Salle B12", "c"),
        # Plusieurs créneaux possibles, aucun, ou négation : le code ne devine pas.
        ("jeudi", None),
        ("10h", None),
        ("le matin", None),
        ("mardi", None),
        ("pas jeudi", None),
        ("jeudi, le troisième", None),
        ("comme vous voulez", None),
    ],
)
def test_creneau_ecrit_en_clair(answer: str, expected: str | None) -> None:
    parsed = parse_slot(answer, SLOTS)
    assert parsed.value == expected
    assert parsed.status == ("ok" if expected else "ambiguous")


async def test_confirmation_floue_jamais_confiee_au_llm(
    campaign: World, api: httpx.AsyncClient
) -> None:
    """« hmm pourquoi pas » n'est pas un oui : la question est reposée, rien n'est réservé."""
    assert SCENARIO.steps[-1].confirm  # étape de confirmation explicite (SA-63)
    w, h = campaign, campaign.h_candidate()
    s = await slot(api, w.h_lead_a(), type="advisory")
    pid = await dossier(api, w, h, submit=False)
    conv, _ = await to_confirm(api, h, pid, "advisory", s["id"])
    msg = assistant(await send(api, conv, "hmm pourquoi pas", headers=h))
    assert "pas bien compris" in msg["text"] and values(msg) == ["yes", "no"]
    assert await booked(api, h) == []
    # Remplacé : l'annulation n'est plus signalée.
    _, msg = await start(api, h)
    assert "annulé" not in msg["text"]


async def test_annulation_par_le_candidat_non_signalee(
    campaign: World, api: httpx.AsyncClient
) -> None:
    w, h = campaign, campaign.h_candidate()
    s = await slot(api, w.h_lead_a(), type="advisory")
    pid = await dossier(api, w, h, submit=False)
    r = await api.post(
        "/appointments", json={"preregistration_id": pid, "slot_id": s["id"]}, headers=h
    )
    r = await api.post(
        f"/appointments/{r.json()['id']}/transitions",
        json={"target_status": "cancelled"},
        headers=h,
    )
    assert r.status_code == 200
    _, msg = await start(api, h)
    assert "annulé" not in msg["text"]


async def test_creneaux_proposes_par_le_responsable(
    campaign: World, api: httpx.AsyncClient
) -> None:
    """Seuls les créneaux proposés sont présentés ; le « oui » accepte la proposition."""
    w, h = campaign, campaign.h_candidate()
    a, b, other = [await slot(api, w.h_lead_a(), d) for d in (3, 4, 5)]
    pid = await dossier(api, w, h)  # vérifié + QCM terminé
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
    proposal = r.json()["id"]

    conv, msg = await start(api, h)
    msg = assistant(await click(api, conv, button(msg, value=pid), h))
    msg = assistant(await click(api, conv, button(msg, value="interview"), h))
    assert "Le responsable vous propose" in msg["text"]
    assert values(msg) == [a["id"], b["id"]] and other["id"] not in values(msg)
    msg = assistant(await send(api, conv, "le deuxième", headers=h))
    assert [x["status"] for x in await booked(api, h)] == ["proposed"]
    msg = assistant(await send(api, conv, "oui", headers=h))
    assert "C'est réservé" in msg["text"]
    [appt] = await booked(api, h)
    assert (appt["id"], appt["status"], appt["booked_via"]) == (proposal, "scheduled", "agent_tool")
    assert appt["slot"]["id"] == b["id"]
