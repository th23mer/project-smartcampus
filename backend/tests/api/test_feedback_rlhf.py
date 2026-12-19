"""Retours 👍/👎, consentement `model_improvement` et export RLHF (ADR-07 §6).

Les réponses de l'agent sont insérées directement en base (aucun LLM, aucun agent requis).
"""

from __future__ import annotations

import json
import uuid
from datetime import UTC, datetime

import httpx
import pytest

from app.models import Conversation
from app.services import conversations as conv_svc
from scripts.export_rlhf_dataset import (
    PROMPTS_FILE,
    REWARD_FILE,
    anonymize,
    export_from_db,
    write_result,
)
from tests.api.conftest import headers, make_client
from tests.api.e3_helpers import bearer, register

pytestmark = pytest.mark.db


async def _conversation(browser: httpx.AsyncClient, h: dict[str, str] | None = None) -> str:
    if h is None:
        r = await browser.post("/visitor-sessions", json={"locale": "fr"})
        assert r.status_code in (200, 201), r.text
    r = await browser.post("/conversations", json={"channel": "web"}, headers=h)
    assert r.status_code == 201, r.text
    return r.json()["id"]


async def _exchange(db_session, conversation_id: str, question: str, answer: str):
    """Ajoute une question et la réponse de l'agent ; renvoie (id question, id réponse)."""
    conv = await db_session.get(Conversation, uuid.UUID(conversation_id))
    now = datetime.now(UTC)
    q = await conv_svc.append_message(db_session, conv, role="user", content=question, now=now)
    a = await conv_svc.append_message(db_session, conv, role="assistant", content=answer, now=now)
    await db_session.commit()
    return str(q.id), str(a.id)


def _url(cid: str, mid: str) -> str:
    return f"/conversations/{cid}/messages/{mid}/feedback"


# --- Retours ------------------------------------------------------------------------------------


async def test_visiteur_note_puis_remplace(api, db_session):
    cid = await _conversation(api)
    _, a = await _exchange(db_session, cid, "Quelles formations ?", "Licence, prépa, ingénieur.")

    r = await api.post(_url(cid, a), json={"rating": "up"})
    assert r.status_code == 201, r.text
    first = r.json()
    assert first["rating"] == "up" and first["reason"] is None

    r = await api.post(
        _url(cid, a), json={"rating": "down", "reason": "incomplete", "comment": "  Trop court "}
    )
    assert r.status_code == 200, r.text
    body = r.json()
    assert body["id"] == first["id"]  # remplacé, pas de doublon
    assert (body["rating"], body["reason"], body["comment"]) == ("down", "incomplete", "Trop court")


async def test_message_utilisateur_refuse(api, db_session):
    cid = await _conversation(api)
    q, _ = await _exchange(db_session, cid, "Bonjour", "Bonjour !")
    r = await api.post(_url(cid, q), json={"rating": "up"})
    assert r.status_code == 422
    assert r.json()["error"]["code"] == "VALIDATION_ERROR"


async def test_validation_du_corps(api, db_session):
    cid = await _conversation(api)
    _, a = await _exchange(db_session, cid, "Bonjour", "Bonjour !")
    assert (await api.post(_url(cid, a), json={"rating": "bof"})).status_code == 422
    assert (await api.post(_url(cid, a), json={"rating": "down", "reason": "x"})).status_code == 422
    long = {"rating": "down", "comment": "a" * 1001}
    assert (await api.post(_url(cid, a), json=long)).status_code == 422


async def test_autre_conversation_404(api, db_conn, db_session):
    cid = await _conversation(api)
    _, a = await _exchange(db_session, cid, "Bonjour", "Bonjour !")
    async with make_client(db_conn) as other:
        await _conversation(other)  # autre visiteur, sa propre session
        r = await other.post(_url(cid, a), json={"rating": "up"})
    assert r.status_code == 404
    # Message d'une autre conversation de l'appelant : 404 aussi.
    cid2 = await _conversation(api)
    assert (await api.post(_url(cid2, a), json={"rating": "up"})).status_code == 404


async def test_candidat_sur_sa_conversation_et_staff_403(api, db_session):
    auth = await register(api)
    cid = await _conversation(api, bearer(auth))
    _, a = await _exchange(db_session, cid, "Frais ?", "Réponse sur les frais.")
    r = await api.post(_url(cid, a), json={"rating": "up"}, headers=bearer(auth))
    assert r.status_code == 201, r.text

    staff = headers("direction", user=uuid.uuid4())
    r = await api.post(_url(cid, a), json={"rating": "down"}, headers=staff)
    assert r.status_code == 403


async def test_resume_staff(api, db_session):
    staff = headers("iit_academic_lead", user=uuid.uuid4())
    before = (await api.get("/staff/feedback/summary", headers=staff)).json()

    cid = await _conversation(api)
    ids = [await _exchange(db_session, cid, f"Q{i}", f"R{i}") for i in range(3)]
    await api.post(_url(cid, ids[0][1]), json={"rating": "up"})
    await api.post(_url(cid, ids[1][1]), json={"rating": "down", "reason": "wrong_language"})
    await api.post(_url(cid, ids[2][1]), json={"rating": "down"})

    r = await api.get("/staff/feedback/summary", headers=staff)
    assert r.status_code == 200, r.text
    after = r.json()
    assert after["up"] - before["up"] == 1
    assert after["down"] - before["down"] == 2
    reasons = {x["reason"]: x["count"] for x in after["down_reasons"]}
    assert reasons.get("wrong_language", 0) >= 1 and reasons.get("unspecified", 0) >= 1
    today = datetime.now(UTC).date().isoformat()
    assert any(d["day"] == today for d in after["by_day"])
    # Aucun texte de conversation dans la lecture staff (D-F).
    assert "R1" not in r.text and "Q1" not in r.text

    # Ni candidat ni visiteur.
    cand = headers("candidate", user=uuid.uuid4())
    assert (await api.get("/staff/feedback/summary", headers=cand)).status_code == 403
    assert (await api.get("/staff/feedback/summary")).status_code == 401
    bad = await api.get("/staff/feedback/summary?from=2026-12-10&to=2026-12-01", headers=staff)
    assert bad.status_code == 422


# --- Consentement model_improvement -----------------------------------------------------------


async def test_consentement_model_improvement(api):
    auth = await register(api)
    h = bearer(auth)
    consents = {
        c["consent_type"]: c for c in (await api.get("/candidates/me/consents", headers=h)).json()
    }
    assert consents["model_improvement"]["granted"] is False  # jamais pré-coché
    assert consents["model_improvement"]["editable"] is True
    assert consents["data_processing"]["editable"] is False

    url = "/candidates/me/consents/model_improvement"
    r = await api.put(url, json={"granted": True}, headers=h)
    assert r.status_code == 200 and r.json()["granted"] is True
    r = await api.put(url, json={"granted": False}, headers=h)
    assert r.status_code == 200 and r.json()["granted"] is False
    consents = {
        c["consent_type"]: c for c in (await api.get("/candidates/me/consents", headers=h)).json()
    }
    assert consents["model_improvement"]["granted"] is False  # retrait immédiat

    assert (await api.put(url, json={"granted": "true"}, headers=h)).status_code == 422
    r = await api.put("/candidates/me/consents/data_processing", json={"granted": False}, headers=h)
    assert r.status_code == 422
    staff = headers("direction", user=uuid.uuid4())
    assert (await api.put(url, json={"granted": True}, headers=staff)).status_code == 403


# --- Export RLHF --------------------------------------------------------------------------------


async def test_export_filtre_consentement_et_anonymise(api, db_session, tmp_path):
    consenting = await register(api)
    refusing = await register(api)
    withdrawn = await register(api)
    put = "/candidates/me/consents/model_improvement"
    await api.put(put, json={"granted": True}, headers=bearer(consenting))
    await api.put(put, json={"granted": True}, headers=bearer(withdrawn))
    await api.put(put, json={"granted": False}, headers=bearer(withdrawn))

    convs: dict[str, str] = {}
    feedback_ids: dict[str, list[str]] = {}
    for label, auth in (("ok", consenting), ("non", refusing), ("retrait", withdrawn)):
        cid = await _conversation(api, bearer(auth))
        _, a = await _exchange(
            db_session,
            cid,
            "Je m'appelle Candidat Testeur, mon mail est test.candidat@example.com, "
            "tel 22 123 456, CIN 01234567. Quelles formations ?",
            "Licence, prépa et ingénieur.",
        )
        _, a2 = await _exchange(db_session, cid, "Et les frais ?", "Je n'en sais rien.")
        r1 = await api.post(_url(cid, a), json={"rating": "up"}, headers=bearer(auth))
        r2 = await api.post(
            _url(cid, a2), json={"rating": "down", "reason": "incomplete"}, headers=bearer(auth)
        )
        convs[label] = cid
        feedback_ids[label] = [r1.json()["id"], r2.json()["id"]]

    result = await export_from_db(db_session)
    prompt_convs = {p["id"].split(":")[0] for p in result.prompts}
    assert convs["ok"] in prompt_convs
    assert convs["non"] not in prompt_convs and convs["retrait"] not in prompt_convs
    reward_ids = {r["id"] for r in result.reward}
    assert not reward_ids & set(feedback_ids["non"] + feedback_ids["retrait"])

    by_id = {r["id"]: r for r in result.reward}
    ok_rows = [by_id[f] for f in feedback_ids["ok"]]
    assert [(r["label"], r["rating"], r["reason"]) for r in ok_rows] == [
        (1, "up", None),
        (0, "down", "incomplete"),
    ]
    assert ok_rows[0]["completion"] == "Licence, prépa et ingénieur."
    first = ok_rows[0]["prompt"]
    assert [m["role"] for m in first] == ["user"]
    text_ = first[0]["content"]
    for leaked in ("Candidat", "Testeur", "test.candidat@example.com", "22 123 456", "01234567"):
        assert leaked not in text_
    for marker in ("[NOM]", "[EMAIL]", "[TELEPHONE]", "[CIN]"):
        assert marker in text_
    # Le second retour garde le contexte (question 1, réponse 1, question 2).
    assert [m["role"] for m in ok_rows[1]["prompt"]] == ["user", "assistant", "user"]

    # Un prompt par question, dans l'ordre ; le dernier garde tout le contexte.
    ok_prompts = [p["prompt"] for p in result.prompts if p["id"].split(":")[0] == convs["ok"]]
    assert ok_prompts == [r["prompt"] for r in ok_rows]
    # Aucune coordonnée dans les lignes complètes (contexte et réponses compris).
    dump = json.dumps([ok_rows, ok_prompts], ensure_ascii=False)
    for leaked in ("Testeur", "test.candidat@example.com", "22 123 456", "01234567"):
        assert leaked not in dump

    # Fichiers JSONL : mêmes lignes que le résultat, compteurs exacts.
    stats = write_result(result, tmp_path)
    for key, filename, rows in (
        ("reward", REWARD_FILE, result.reward),
        ("prompts", PROMPTS_FILE, result.prompts),
    ):
        lines = (tmp_path / filename).read_text(encoding="utf-8").splitlines()
        assert [json.loads(line) for line in lines] == rows
        assert stats[key] == len(rows)
    assert stats["conversations"] == result.conversations >= 1


def test_anonymisation_unitaire():
    out = anonymize(
        "ismi Karim, noumrou +216 98.765.432, mail k.test@example.org, bataka 12345678, "
        "année 2026-2027, je suis en bac maths",
    )
    assert out == (
        "ismi [NOM], noumrou [TELEPHONE], mail [EMAIL], bataka [CIN], "
        "année 2026-2027, je suis en bac maths"
    )
