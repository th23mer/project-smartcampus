"""ADR-07 branché sur le chat : boutons vérifiés, routes, journal, préinscription guidée de bout
en bout, checkpointer Postgres (reprise d'un scénario au message suivant).

Aucun LLM configuré : ces chemins doivent fonctionner sans `LLM_BASE_URL` (code d'abord).
"""

from __future__ import annotations

import json
import os
import uuid
from typing import Any

import httpx
import psycopg
import pytest
from sqlalchemy import text

from app.services import chat
from tests.api.conftest import World
from tests.api.e3_helpers import send, visitor_with_messages
from tests.api.test_preregistrations import YEAR, put_profile
from tests.conftest import make_settings, plain_url

pytestmark = pytest.mark.db


async def click(
    api: httpx.AsyncClient, conv: str, action_id: str, headers: dict[str, str] | None = None
) -> httpx.Response:
    return await api.post(
        f"/conversations/{conv}/messages",
        json={
            "client_message_id": str(uuid.uuid4()),
            "content": {"type": "action", "action_id": action_id, "payload": {}},
        },
        headers=headers,
    )


def assistant(r: httpx.Response) -> dict[str, Any]:
    assert r.status_code == 200, r.text
    return r.json()["assistant_message"]


def button(msg: dict[str, Any], **match: Any) -> str:
    for a in msg["suggested_actions"]:
        if all(a.get(k) == v or a["payload"].get(k) == v for k, v in match.items()):
            return a["id"]
    raise AssertionError(f"bouton {match} absent : {msg['suggested_actions']}")


async def test_bouton_forge_refuse(api: httpx.AsyncClient) -> None:
    _, conv = await visitor_with_messages(api, ())
    r = await click(api, conv, "start_preregistration")
    assert r.status_code == 409, r.text
    assert r.json()["error"]["details"]["reason"] == "action_not_offered"
    # Rien n'est enregistré, le quota n'est pas consommé.
    assert (await api.get(f"/conversations/{conv}/messages")).json()["items"] == []
    assert (await api.get("/visitor-sessions/current")).json()["quota"]["messages_used"] == 0


async def test_intention_puis_bouton_sans_llm(api: httpx.AsyncClient, db_conn) -> None:
    _, conv = await visitor_with_messages(api, ())
    msg = assistant(await send(api, conv, "je veux une demande d'equivalence"))
    assert msg["route"] == "intent" and "bientôt disponible" in msg["text"]
    action = msg["suggested_actions"][0]
    assert action == {
        "id": "contact_human",
        "type": "contact_human",
        "label": action["label"],
        "payload": {},
        "requires_confirmation": True,
    }
    r = await click(api, conv, "contact_human")
    msg = assistant(r)
    assert msg["route"] == "action"
    assert r.json()["user_message"]["text"] == action["label"]
    # Le même bouton n'est plus proposé par le dernier message : nouveau clic refusé.
    assert (await click(api, conv, "contact_human")).status_code == 409

    items = (await api.get(f"/conversations/{conv}/messages")).json()["items"]
    assert [m["route"] for m in items] == [None, "intent", None, "action"]
    rows = (
        await db_conn.execute(
            text(
                "SELECT agent, step_type, status FROM agent_action_log"
                " WHERE conversation_id = :c ORDER BY occurred_at"
            ),
            {"c": conv},
        )
    ).all()
    assert ("router", "guardrail", "succeeded") in rows
    assert ("router", "tool_call", "succeeded") in rows


async def test_texte_libre_sans_llm_503_et_journal(api: httpx.AsyncClient, db_conn) -> None:
    _, conv = await visitor_with_messages(api, ())
    r = await send(api, conv, "Quelle est la meilleure formation pour moi ?")
    assert r.status_code == 503 and r.json()["error"]["code"] == "LLM_UNAVAILABLE"
    steps = (
        await db_conn.execute(
            text(
                "SELECT step_type, status, error_code FROM agent_action_log"
                " WHERE conversation_id = :c AND step_type = 'llm_call'"
            ),
            {"c": conv},
        )
    ).all()
    assert steps == [("llm_call", "failed", "LLM_UNAVAILABLE")]


async def test_carte_source_enregistree_et_relue(
    api: httpx.AsyncClient, world: World, monkeypatch
) -> None:
    """La carte source arrive dans la réponse, puis dans l'historique relu en base."""
    messages = [
        {
            "content": None,
            "tool_calls": [
                {
                    "id": "c1",
                    "function": {
                        "name": "search_catalogue",
                        "arguments": json.dumps({"query": world.programme_code}),
                    },
                }
            ],
        },
        {"content": "<think>raisonnement</think>Voici la formation."},
    ]

    def provider(request: httpx.Request) -> httpx.Response:
        return httpx.Response(200, json={"choices": [{"message": messages.pop(0)}]})

    monkeypatch.setattr(
        chat, "AsyncClient", lambda: httpx.AsyncClient(transport=httpx.MockTransport(provider))
    )
    settings = make_settings(llm_base_url="https://llm.test/v1", llm_model="doublure-llm")
    chat.set_chat_responder(chat.GraphResponder(settings))
    try:
        _, conv = await visitor_with_messages(api, ())
        msg = assistant(await send(api, conv, "Quelle formation me conseilles-tu ?"))
    finally:
        chat.set_chat_responder(None)
    assert msg["text"] == "Voici la formation."
    [card] = msg["citations"]
    assert card["id"] == "S1" and card["source"]["entity_type"] == "programme"
    items = (await api.get(f"/conversations/{conv}/messages")).json()["items"]
    assert items[-1]["citations"] == msg["citations"]


@pytest.fixture
async def ready(world: World, api: httpx.AsyncClient) -> World:
    """Campagne ouverte (condition publiée pour l'année) + profil complet du candidat."""
    await world.condition(YEAR)
    await world.commit()
    await put_profile(api, world.h_candidate())
    return world


async def _until_confirmation(
    api: httpx.AsyncClient, world: World
) -> tuple[str, list[str], dict[str, Any]]:
    """Démarche jusqu'à la question de confirmation (récapitulatif + bouton « oui »)."""
    h = world.h_candidate()
    conv = (await api.post("/conversations", json={}, headers=h)).json()["id"]
    routes = []

    msg = assistant(await send(api, conv, "Je veux m'inscrire", headers=h))
    routes.append(msg["route"])
    assert msg["finish_reason"] == "clarification_requested"
    msg = assistant(await click(api, conv, button(msg, value=str(world.programme)), h))
    routes.append(msg["route"])
    assert YEAR in msg["text"] or "année universitaire" in msg["text"]
    msg = assistant(await send(api, conv, YEAR.replace("-", "/"), headers=h))  # texte : code
    routes.append(msg["route"])
    msg = assistant(await send(api, conv, "en 1re année", headers=h))
    routes.append(msg["route"])
    msg = assistant(await click(api, conv, button(msg, value="yes"), h))  # consentement
    routes.append(msg["route"])
    return conv, routes, msg


async def _preregistration_flow(api: httpx.AsyncClient, world: World) -> tuple[str, list[str]]:
    h = world.h_candidate()
    conv, routes, msg = await _until_confirmation(api, world)
    yes = next(a for a in msg["suggested_actions"] if a["payload"].get("value") == "yes")
    assert yes["requires_confirmation"] is True and YEAR in msg["text"]
    msg = assistant(await click(api, conv, yes["id"], h))
    routes.append(msg["route"])
    assert "brouillon de préinscription" in msg["text"]
    assert msg["suggested_actions"][0]["type"] == "view_preregistration"
    return conv, routes


async def test_preinscription_guidee_de_bout_en_bout(api: httpx.AsyncClient, ready: World) -> None:
    _, routes = await _preregistration_flow(api, ready)
    assert routes == ["intent", "action", "scenario_code", "scenario_code", "action", "action"]
    listing = (await api.get("/preregistrations", headers=ready.h_candidate())).json()
    [prereg] = listing["items"]
    assert prereg["status"] == "draft" and prereg["academic_year"] == YEAR
    assert prereg["programme"]["id"] == str(ready.programme)


async def test_confirmation_ecrite_claire_puis_journal(
    api: httpx.AsyncClient, ready: World, db_conn
) -> None:
    """SA-63 : une réponse ambiguë repose la question ; un « oui » clair écrit le brouillon."""
    h = ready.h_candidate()
    conv, _, _ = await _until_confirmation(api, ready)
    msg = assistant(await send(api, conv, "oui mais en 2e année", headers=h))
    assert msg["route"] == "scenario_code"
    assert any(a.get("requires_confirmation") for a in msg["suggested_actions"])
    assert (await api.get("/preregistrations", headers=h)).json()["items"] == []

    msg = assistant(await send(api, conv, "Oui, je confirme.", headers=h))
    assert "brouillon de préinscription" in msg["text"]
    [prereg] = (await api.get("/preregistrations", headers=h)).json()["items"]
    assert prereg["status"] == "draft"
    rows = await db_conn.execute(
        text(
            "SELECT step_type, tool_name, status FROM agent_action_log"
            " WHERE conversation_id = :c"
            " AND tool_name IN ('confirmation', 'create_preregistration')"
            " ORDER BY occurred_at"
        ),
        {"c": conv},
    )
    assert [tuple(r) for r in rows] == [
        ("guardrail", "confirmation", "succeeded"),
        ("tool_call", "create_preregistration", "succeeded"),
    ]


async def test_annulation_rien_n_est_ecrit(api: httpx.AsyncClient, ready: World) -> None:
    h = ready.h_candidate()
    conv = (await api.post("/conversations", json={}, headers=h)).json()["id"]
    assistant(await send(api, conv, "préinscription", headers=h))
    msg = assistant(await send(api, conv, "annuler", headers=h))
    assert msg["route"] == "scenario_code" and "annulée" in msg["text"]
    listing = (await api.get("/preregistrations", headers=h)).json()
    assert listing["items"] == []


async def test_checkpointer_postgres_reprise_au_message_suivant(
    api: httpx.AsyncClient, ready: World
) -> None:
    """Intégration : l'état du scénario est relu dans les tables de la migration 0008."""
    url = os.environ["TEST_DATABASE_URL"]
    chat.set_chat_responder(chat.GraphResponder(make_settings(database_url=url)))
    try:
        conv, routes = await _preregistration_flow(api, ready)
    finally:
        chat.set_chat_responder(None)
    assert routes[-1] == "action"
    with psycopg.connect(plain_url(url)) as conn:
        count = conn.execute("SELECT count(*) FROM checkpoints WHERE thread_id = %s", (conv,))
        assert count.fetchone()[0] > 0
        conn.execute("DELETE FROM checkpoint_writes WHERE thread_id = %s", (conv,))
        conn.execute("DELETE FROM checkpoint_blobs WHERE thread_id = %s", (conv,))
        conn.execute("DELETE FROM checkpoints WHERE thread_id = %s", (conv,))
