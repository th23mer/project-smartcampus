"""Tests SA-74 : profil candidat et pré-inscriptions (création, brouillon, soumission,
contrôle de complétude, décisions staff, retrait, périmètres, idempotence).

Base `db-test` réelle, transaction annulée à la fin de chaque test (voir `conftest.py`).
"""

from __future__ import annotations

import json
import uuid
from collections.abc import AsyncIterator
from pathlib import Path
from typing import Any

import httpx
import pytest
from sqlalchemy.ext.asyncio import AsyncSession

from app.core.storage import LocalFileStorage, get_storage
from app.services import candidate_profile as profiles
from app.services.preregistrations import bac_profile
from tests.api.conftest import World, headers

pytestmark = pytest.mark.db

YEAR = "2026-2027"

FULL_PROFILE: dict[str, Any] = {
    "candidate_type": "new_bachelor",
    "birth_date": "2008-04-12",
    "city": "Sfax",
    "interests": ["intelligence artificielle"],
    "bac": {
        "section": "mathematiques",
        "year": 2026,
        "average": "14.50",
        "subject_grades": {"mathematiques": "15.5"},
    },
}


def create_body(world: World, **over: Any) -> dict[str, Any]:
    body: dict[str, Any] = {
        "programme_id": str(world.programme),
        "academic_year": YEAR,
        "consents": {"data_processing": True, "contact_by_email": True},
    }
    body.update(over)
    return body


async def put_profile(api: httpx.AsyncClient, h: dict[str, str], **over: Any) -> dict:
    r = await api.put("/candidates/me/profile", json={**FULL_PROFILE, **over}, headers=h)
    assert r.status_code == 200, r.text
    return r.json()


async def new_prereg(api: httpx.AsyncClient, world: World, **over: Any) -> dict:
    r = await api.post(
        "/preregistrations", json=create_body(world, **over), headers=world.h_candidate()
    )
    assert r.status_code == 201, r.text
    return r.json()


async def move(
    api: httpx.AsyncClient, pid: str, target: str, h: dict[str, str], reason: str | None = None
) -> httpx.Response:
    return await api.post(
        f"/preregistrations/{pid}/transitions",
        json={"target_status": target, "reason": reason},
        headers=h,
    )


@pytest.fixture
async def ready(world: World, api: httpx.AsyncClient) -> World:
    """Campagne ouverte (condition publiée pour 2026-2027) + profil complet du candidat."""
    await world.condition(YEAR)
    await world.commit()
    await put_profile(api, world.h_candidate())
    await world.documents()
    return world


# --- Profil -------------------------------------------------------------------------------------


async def test_profil_cree_puis_remplace(world: World, api: httpx.AsyncClient) -> None:
    h = world.h_candidate()
    r = await api.get("/candidates/me/profile", headers=h)
    assert r.status_code == 404
    body = await put_profile(api, h)
    assert body["profile_status"] == "confirmed"
    assert [r["record_type"] for r in body["academic_records"]] == ["bac"]
    assert body["academic_records"][0]["subject_grades"] == {"mathematiques": "15.5"}

    body = await put_profile(
        api,
        h,
        candidate_type="transfer",
        university_years=[{"year": 2025, "institution_name": "Faculté de test", "average": "11"}],
    )
    types = [r["record_type"] for r in body["academic_records"]]
    assert types == ["bac", "university_year"]  # remplacement, pas de doublon
    r = await api.get("/candidates/me/profile", headers=h)
    assert r.json()["candidate_type"] == "transfer"


async def test_profil_diplome_du_superieur(world: World, api: httpx.AsyncClient) -> None:
    h = world.h_candidate()
    assert (await put_profile(api, h))["higher_diploma"] is None
    for kind in ("licence", "preparatory_cycle", "other_higher_education"):
        diploma = {"diploma": kind, "label": "Licence de test", "year": 2025}
        body = await put_profile(api, h, higher_diploma=diploma)
        assert body["higher_diploma"] == diploma
        types = [r["record_type"] for r in body["academic_records"]]
        assert types.count("other_diploma") == 1  # remplacé, pas ajouté
    # « aucun » est une réponse : elle est gardée, sans relevé inventé.
    body = await put_profile(api, h, higher_diploma={"diploma": "none"})
    assert body["higher_diploma"] == {"diploma": "none", "label": None, "year": None}
    assert [r["record_type"] for r in body["academic_records"]] == ["bac"]
    r = await api.get("/candidates/me/profile", headers=h)
    assert r.json()["higher_diploma"]["diploma"] == "none"
    for bad in ({"diploma": "licence"}, {"diploma": "none", "year": 2025}, {"diploma": "bts"}):
        r = await api.put(
            "/candidates/me/profile", json={**FULL_PROFILE, "higher_diploma": bad}, headers=h
        )
        assert r.status_code == 422, bad


async def test_diplome_du_superieur_dans_le_calcul_d_eligibilite(
    world: World, api: httpx.AsyncClient, db_session: AsyncSession
) -> None:
    await put_profile(
        api,
        world.h_candidate(),
        higher_diploma={"diploma": "licence", "label": "Licence de test", "year": 2025},
    )
    profile = await profiles.load(db_session, world.candidate)
    assert bac_profile(profile, 1).highest_diploma == "licence"


async def test_profil_refuse_au_staff_et_valide_les_cles(
    world: World, api: httpx.AsyncClient
) -> None:
    r = await api.put("/candidates/me/profile", json=FULL_PROFILE, headers=world.h_lead_a())
    assert r.status_code == 403
    bad = {**FULL_PROFILE, "bac": {**FULL_PROFILE["bac"], "section": "inconnue"}}
    r = await api.put("/candidates/me/profile", json=bad, headers=world.h_candidate())
    assert r.status_code == 422


# --- Création -----------------------------------------------------------------------------------


async def test_creation_exige_un_profil(world: World, api: httpx.AsyncClient) -> None:
    await world.condition(YEAR)
    await world.commit()
    r = await api.post("/preregistrations", json=create_body(world), headers=world.h_candidate())
    assert r.status_code == 409
    assert r.json()["error"]["details"]["reason"] == "profile_required"


async def test_creation_erreurs_metier(ready: World, api: httpx.AsyncClient) -> None:
    h = ready.h_candidate()
    r = await api.post(
        "/preregistrations",
        json=create_body(ready, consents={"data_processing": False}),
        headers=h,
    )
    assert r.status_code == 422 and r.json()["error"]["code"] == "CONSENT_REQUIRED"

    r = await api.post("/preregistrations", json=create_body(ready, academic_year=None), headers=h)
    assert r.status_code == 422
    err = r.json()["error"]
    assert err["code"] == "ACADEMIC_YEAR_REQUIRED"
    assert err["details"]["available_academic_years"] == [YEAR]

    r = await api.post(
        "/preregistrations", json=create_body(ready, academic_year="2030-2031"), headers=h
    )
    assert r.status_code == 409 and r.json()["error"]["code"] == "CAMPAIGN_CLOSED"

    r = await api.post(
        "/preregistrations", json=create_body(ready, programme_id=str(uuid.uuid4())), headers=h
    )
    assert r.status_code == 404


async def test_creation_brouillon_avec_eligibilite(ready: World, api: httpx.AsyncClient) -> None:
    body = await new_prereg(api, ready)
    assert body["status"] == "draft"
    assert body["programme"]["code"] == ready.programme_code
    assert body["consents"] == {"data_processing": True, "contact_by_email": True}
    assert body["eligibility"]["status"] == "met"  # bac maths 14,5 ≥ 12
    assert body["completeness"] == {"complete": True, "missing": []}
    assert body["last_transition"]["to_status"] == "draft"
    assert body["last_transition"]["actor_type"] == "system"

    r = await api.post("/preregistrations", json=create_body(ready), headers=ready.h_candidate())
    assert r.status_code == 409
    err = r.json()["error"]
    assert err["code"] == "DUPLICATE_PREREGISTRATION"
    assert err["details"]["existing_preregistration_id"] == body["id"]


async def test_idempotency_key_obligatoire(ready: World, api_raw: httpx.AsyncClient) -> None:
    h = ready.h_candidate()
    r = await api_raw.post("/preregistrations", json=create_body(ready), headers=h)
    assert r.status_code == 422
    key = {"Idempotency-Key": str(uuid.uuid4())}
    first = await api_raw.post("/preregistrations", json=create_body(ready), headers={**h, **key})
    again = await api_raw.post("/preregistrations", json=create_body(ready), headers={**h, **key})
    assert first.status_code == again.status_code == 201
    assert again.headers.get("Idempotent-Replayed") == "true"
    assert again.json()["id"] == first.json()["id"]


# --- Brouillon et soumission ----------------------------------------------------------------------


async def test_soumission_dossier_complet(ready: World, api: httpx.AsyncClient) -> None:
    h = ready.h_candidate()
    pid = (await new_prereg(api, ready))["id"]
    r = await api.patch(
        f"/preregistrations/{pid}",
        json={"entry_level": 1, "consents": {"contact_by_email": False}},
        headers=h,
    )
    assert r.status_code == 200 and r.json()["consents"]["contact_by_email"] is False

    r = await move(api, pid, "submitted", h)
    assert r.status_code == 200, r.text
    body = r.json()
    assert body["status"] == "under_review"
    assert body["submitted_at"] is not None
    assert body["completeness"] is None

    hist = (await api.get(f"/preregistrations/{pid}/history", headers=h)).json()["items"]
    assert [(x["from_status"], x["to_status"], x["actor_type"]) for x in hist] == [
        (None, "draft", "system"),
        ("draft", "submitted", "candidate"),
        ("submitted", "under_review", "system"),
    ]
    r = await api.patch(f"/preregistrations/{pid}", json={"entry_level": 2}, headers=h)
    assert r.status_code == 409 and r.json()["error"]["code"] == "INVALID_STATUS_TRANSITION"
    r = await move(api, pid, "submitted", h)
    assert r.status_code == 409
    assert r.json()["error"]["details"]["allowed"] == ["withdrawn"]


async def test_soumission_incomplete_puis_resoumission(
    ready: World, api: httpx.AsyncClient
) -> None:
    h = ready.h_candidate()
    await put_profile(api, h, birth_date=None, bac={**FULL_PROFILE["bac"], "average": None})
    pid = (await new_prereg(api, ready))["id"]
    draft = (await api.get(f"/preregistrations/{pid}", headers=h)).json()
    assert draft["completeness"]["complete"] is False

    body = (await move(api, pid, "submitted", h)).json()
    assert body["status"] == "incomplete"
    missing = {m["field"] for m in body["last_transition"]["metadata"]["missing"]}
    assert missing == {"profile.birth_date", "profile.bac.average"}
    assert "Date de naissance" in body["last_transition"]["reason"]

    # Le candidat complète son profil puis resoumet.
    await put_profile(api, h)
    r = await api.patch(f"/preregistrations/{pid}", json={"entry_level": 1}, headers=h)
    assert r.status_code == 200
    body = (await move(api, pid, "submitted", h)).json()
    assert body["status"] == "under_review"


async def test_transfert_exige_une_annee_d_etudes(ready: World, api: httpx.AsyncClient) -> None:
    h = ready.h_candidate()
    await put_profile(api, h, candidate_type="transfer")
    pid = (await new_prereg(api, ready))["id"]
    body = (await move(api, pid, "submitted", h)).json()
    assert body["status"] == "incomplete"
    assert [m["field"] for m in body["last_transition"]["metadata"]["missing"]] == [
        "profile.university_years",
        "documents.grade_transcript",
    ]


# --- Pièces : relevé de notes et diplôme ---------------------------------------------------------


async def upload(
    api: httpx.AsyncClient, pid: str, kind: str, h: dict[str, str], content: bytes | None = None
) -> httpx.Response:
    data = b"%PDF-1.4 " + kind.encode() if content is None else content
    return await api.post(
        f"/preregistrations/{pid}/documents",
        files={"file": (f"{kind}.pdf", data, "application/pdf")},
        data={"metadata": json.dumps({"doc_type": kind})},
        headers=h,
    )


@pytest.fixture
async def open_draft(world: World, api: httpx.AsyncClient, tmp_path: Path) -> AsyncIterator[str]:
    """Brouillon au profil complet, sans aucune pièce ; fichiers dans un dossier temporaire."""
    overrides = api._transport.app.dependency_overrides  # type: ignore[attr-defined]
    store = LocalFileStorage(tmp_path / "storage")
    overrides[get_storage] = lambda: store
    await world.condition(YEAR)
    await world.commit()
    await put_profile(api, world.h_candidate())
    yield (await new_prereg(api, world))["id"]
    overrides.pop(get_storage, None)


async def test_sans_piece_le_dossier_reste_incomplet(
    open_draft: str, world: World, api: httpx.AsyncClient
) -> None:
    pid, h = open_draft, world.h_candidate()
    body = (await move(api, pid, "submitted", h)).json()
    assert body["status"] == "incomplete"
    assert [m["field"] for m in body["completeness"]["missing"]] == [
        "documents.bac_transcript",
        "documents.diploma",
    ]
    assert (await upload(api, pid, "bac_transcript", h)).status_code == 201
    body = (await move(api, pid, "submitted", h)).json()
    assert [m["field"] for m in body["completeness"]["missing"]] == ["documents.diploma"]
    assert (await upload(api, pid, "diploma", h)).status_code == 201
    assert (await move(api, pid, "submitted", h)).json()["status"] == "under_review"

    # Dossier envoyé : plus de dépôt ni de retrait, le responsable lit la pièce.
    assert (await upload(api, pid, "diploma", h, b"%PDF-1.4 autre")).status_code == 409
    url = f"/preregistrations/{pid}/documents"
    out = (await api.get(url, headers=world.h_lead_a())).json()
    assert [d["deposited"] for d in out["required"]] == [True, True]
    assert [d["removable"] for d in out["items"]] == [False, False]
    bac = next(d for d in out["items"] if d["doc_type"] == "bac_transcript")
    piece = f"{url}/{bac['id']}"
    r = await api.delete(piece, headers=h)
    assert r.status_code == 409 and r.json()["error"]["code"] == "DOCUMENT_LOCKED"
    r = await api.get(f"{piece}/content", headers=world.h_lead_a())
    assert r.status_code == 200 and r.content == b"%PDF-1.4 bac_transcript"
    assert (await api.get(f"{piece}/content", headers=world.h_isb())).status_code == 404


async def test_depot_controle_le_fichier_et_le_retrait(
    open_draft: str, world: World, api: httpx.AsyncClient
) -> None:
    pid, h = open_draft, world.h_candidate()
    assert (await upload(api, pid, "diploma", h, b"pas un pdf")).status_code == 415
    assert (await upload(api, pid, "diploma", h, b"")).status_code == 422
    assert (await upload(api, pid, "photo", h)).status_code == 422
    big = b"%PDF-1.4 " + b"0" * (10 * 1024 * 1024)
    assert (await upload(api, pid, "diploma", h, big)).status_code == 413
    assert (await upload(api, pid, "diploma", world.h_lead_a())).status_code == 403

    r = await upload(api, pid, "diploma", h)
    assert r.status_code == 201 and r.json()["removable"] is True
    again = await upload(api, pid, "bac_transcript", h, b"%PDF-1.4 diploma")
    assert again.status_code == 409
    assert again.json()["error"]["details"]["reason"] == "duplicate_content"

    # Un autre candidat ne voit ni ne retire la pièce.
    other = await world.user("candidat-2", "candidate")
    await world.commit()
    piece = f"/preregistrations/{pid}/documents/{r.json()['id']}"
    h_other = headers("candidate", user=other)
    assert (await api.delete(piece, headers=h_other)).status_code == 404
    assert (await api.get(f"{piece}/content", headers=h_other)).status_code == 404

    assert (await api.delete(piece, headers=h)).status_code == 204
    out = (await api.get(f"/preregistrations/{pid}/documents", headers=h)).json()
    assert out["items"] == [] and not any(d["deposited"] for d in out["required"])


async def test_depot_exige_la_cle_d_idempotence(
    open_draft: str, world: World, api_raw: httpx.AsyncClient
) -> None:
    r = await upload(api_raw, open_draft, "diploma", world.h_candidate())
    assert r.status_code == 422
    assert r.json()["error"]["details"][0]["field"] == "Idempotency-Key"


# --- Décisions staff, périmètres ----------------------------------------------------------------


async def _under_review(api: httpx.AsyncClient, world: World) -> str:
    pid = (await new_prereg(api, world))["id"]
    r = await move(api, pid, "submitted", world.h_candidate())
    assert r.json()["status"] == "under_review"
    return pid


async def test_perimetres_de_lecture(ready: World, api: httpx.AsyncClient) -> None:
    draft_id = (await new_prereg(api, ready))["id"]
    # Brouillon : privé au candidat.
    r = await api.get("/preregistrations", headers=ready.h_lead_a())
    assert r.json()["items"] == []
    r = await api.get(f"/preregistrations/{draft_id}", headers=ready.h_lead_a())
    assert r.status_code == 404

    await move(api, draft_id, "submitted", ready.h_candidate())
    r = await api.get("/preregistrations", headers=ready.h_lead_a())
    assert [x["id"] for x in r.json()["items"]] == [draft_id]
    assert r.json()["items"][0]["eligibility"] is None  # liste : pas de calcul par ligne
    r = await api.get(f"/preregistrations/{draft_id}", headers=ready.h_lead_a())
    assert r.status_code == 200 and r.json()["eligibility"]["status"] == "met"

    # Responsable ISB : hors périmètre.
    assert (await api.get("/preregistrations", headers=ready.h_isb())).json()["items"] == []
    assert (
        await api.get(f"/preregistrations/{draft_id}", headers=ready.h_isb())
    ).status_code == 404
    # Responsable entretiens : rien avant interview_stage.
    h_int = headers("interview_lead", user=ready.lead_a)
    assert (await api.get("/preregistrations", headers=h_int)).json()["items"] == []
    # Direction : liste seulement ; admin : rien.
    assert (
        len((await api.get("/preregistrations", headers=ready.h_direction())).json()["items"]) == 1
    )
    assert (
        await api.get(f"/preregistrations/{draft_id}", headers=ready.h_direction())
    ).status_code == 403
    assert (await api.get("/preregistrations", headers=ready.h_admin())).status_code == 403

    # Autre candidat : ne voit rien.
    other = await ready.user("candidat-2", "candidate")
    await ready.commit()
    h_other = headers("candidate", user=other)
    assert (await api.get(f"/preregistrations/{draft_id}", headers=h_other)).status_code == 404
    assert (await api.get("/preregistrations", headers=h_other)).json()["items"] == []


async def test_responsable_demande_un_complement(ready: World, api: httpx.AsyncClient) -> None:
    pid = await _under_review(api, ready)
    r = await move(api, pid, "incomplete", ready.h_lead_a())
    assert r.status_code == 422  # motif obligatoire
    r = await move(api, pid, "incomplete", ready.h_lead_a(), "Relevé du bac illisible.")
    assert r.status_code == 200 and r.json()["status"] == "incomplete"
    assert r.json()["last_transition"]["actor_type"] == "staff"
    # Le candidat peut de nouveau modifier puis resoumettre.
    r = await move(api, pid, "submitted", ready.h_candidate())
    assert r.json()["status"] == "under_review"


async def test_rejet_est_une_decision_humaine(ready: World, api: httpx.AsyncClient) -> None:
    pid = await _under_review(api, ready)
    r = await move(api, pid, "rejected", ready.h_candidate(), "non")
    assert r.status_code == 403  # le candidat ne décide pas
    r = await move(api, pid, "rejected", ready.h_isb(), "Hors périmètre")
    assert r.status_code == 404
    r = await move(api, pid, "rejected", ready.h_lead_a(), "Dossier non recevable (test).")
    assert r.status_code == 200
    body = r.json()
    assert body["status"] == "rejected"
    assert body["decision_note"] == "Dossier non recevable (test)."
    assert body["last_transition"]["requires_human"] is True
    # Le staff ne peut pas soumettre à la place du candidat.
    r = await move(api, pid, "submitted", ready.h_lead_a())
    assert r.status_code == 403


# --- Retrait --------------------------------------------------------------------------------------


async def test_retrait_puis_nouvelle_preinscription(ready: World, api: httpx.AsyncClient) -> None:
    h = ready.h_candidate()
    pid = await _under_review(api, ready)
    r = await move(api, pid, "withdrawn", h)
    assert r.status_code == 200 and r.json()["status"] == "withdrawn"
    r = await move(api, pid, "withdrawn", h)
    assert r.status_code == 409 and r.json()["error"]["details"]["allowed"] == []
    # Un dossier retiré ne bloque plus une nouvelle pré-inscription.
    again = await new_prereg(api, ready)
    assert again["id"] != pid
    r = await api.get("/preregistrations", headers=h, params={"status": "withdrawn"})
    assert [x["id"] for x in r.json()["items"]] == [pid]


async def test_eligibilite_et_anonyme(ready: World, api: httpx.AsyncClient) -> None:
    pid = (await new_prereg(api, ready))["id"]
    r = await api.get(f"/preregistrations/{pid}/eligibility", headers=ready.h_candidate())
    assert r.status_code == 200 and r.json()["status"] == "met"
    assert (await api.get("/preregistrations")).status_code == 401
