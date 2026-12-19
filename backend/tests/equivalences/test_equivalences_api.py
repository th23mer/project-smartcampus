"""Équivalences de bout en bout (SA-70 à SA-72) : API, worker, PostgreSQL et stockage réels.

Seuls le LLM et l'embedder sont des doublures (`helpers.ScriptedLlm`, `tests/rag/fakes.py`).
"""

from __future__ import annotations

import json
import uuid

import httpx
import pytest

from app.core.storage import LocalFileStorage, get_storage
from app.services.equivalences import documents as docs
from tests.api.conftest import headers
from tests.equivalences.helpers import (
    ALGO,
    ALGO_LINE,
    TRANSCRIPT,
    Scene,
    ScriptedLlm,
    app_of,
    make_pdf,
    subject,
)

pytestmark = pytest.mark.db

LINE = "Algorithmique 1 42h 5 crédits 13,50/20"


def error(r: httpx.Response, status: int, code: str) -> dict:
    assert r.status_code == status, r.text
    assert r.json()["error"]["code"] == code
    return r.json()["error"]


def files(storage: LocalFileStorage) -> list:
    return list(storage.root.rglob("*.pdf"))


# --- Création et droits --------------------------------------------------------------------------


async def test_creation_et_doublon(scene: Scene) -> None:
    body = await scene.request()
    assert body["status"] == "draft" and body["target_level"] == 2
    assert [m["field"] for m in body["missing"]] == ["transcript_document_ids", "subjects"]
    r = await scene.api.post(
        "/equivalence-requests",
        json={
            "target_programme_id": str(scene.world.programme),
            "target_level": 3,
            "origin": {"institution_name": "x", "programme_name": "y"},
        },
        headers=scene.h,
    )
    err = error(r, 409, "CONFLICT")
    assert err["details"]["existing_request_id"] == body["id"]


async def test_creation_sans_programme_publie_ni_niveau(scene: Scene) -> None:
    origin = {"institution_name": "x", "programme_name": "y"}
    body = {"target_programme_id": str(scene.world.isb_programme), "target_level": 2}
    r = await scene.api.post(
        "/equivalence-requests", json={**body, "origin": origin}, headers=scene.h
    )
    assert error(r, 404, "NOT_FOUND")["details"]["reason"] == "no_published_curriculum"
    body = {"target_programme_id": str(scene.world.programme), "origin": origin}
    r = await scene.api.post("/equivalence-requests", json=body, headers=scene.h)
    assert error(r, 422, "VALIDATION_ERROR")["details"][0]["field"] == "target_level"


async def test_droits(scene: Scene) -> None:
    w = scene.world
    rid = (await scene.request())["id"]
    other = headers("candidate", user=await w.user("autre", "candidate"))
    await w.commit()
    assert (await scene.get(rid, headers=other)).status_code == 404
    assert (await scene.get(rid, headers=scene.lead)).status_code == 404  # brouillon privé
    for h in (w.h_direction(), w.h_admin(), headers("interview_lead", user=uuid.uuid4())):
        error(await scene.get(rid, headers=h), 403, "FORBIDDEN")
        error(await scene.api.get("/equivalence-requests", headers=h), 403, "FORBIDDEN")
    error(await scene.upload(rid, headers=scene.lead), 403, "FORBIDDEN")

    rid = await _submit_existing(scene, rid)
    assert (await scene.get(rid, headers=scene.lead)).status_code == 200
    assert (await scene.get(rid, headers=w.h_isb())).status_code == 404  # autre établissement
    listed = (await scene.api.get("/equivalence-requests", headers=w.h_isb())).json()
    assert listed["items"] == []
    error(await scene.move(rid, "approved", scene.h), 403, "FORBIDDEN")
    error(await scene.move(rid, "withdrawn", scene.lead), 403, "FORBIDDEN")
    r = await scene.api.post(f"/equivalence-requests/{rid}/analysis", headers=scene.h)
    error(r, 403, "FORBIDDEN")


async def _submit_existing(scene: Scene, rid: str) -> str:
    assert (await scene.upload(rid)).status_code == 201
    assert (await scene.put_subjects(rid, ALGO_LINE)).status_code == 200
    assert (await scene.move(rid, "submitted", scene.h)).status_code == 200
    return rid


async def test_cle_d_idempotence(scene: Scene, api_raw: httpx.AsyncClient) -> None:
    body = {
        "target_programme_id": str(scene.world.programme),
        "target_level": 2,
        "origin": {"institution_name": "x", "programme_name": "y"},
    }
    r = await api_raw.post("/equivalence-requests", json=body, headers=scene.h)
    assert error(r, 422, "VALIDATION_ERROR")["details"][0]["field"] == "Idempotency-Key"
    h = {**scene.h, "Idempotency-Key": str(uuid.uuid4())}
    first = await api_raw.post("/equivalence-requests", json=body, headers=h)
    again = await api_raw.post("/equivalence-requests", json=body, headers=h)
    assert first.status_code == again.status_code == 201
    assert again.headers["Idempotent-Replayed"] == "true"
    assert first.json()["id"] == again.json()["id"]


# --- Pièces (stockage) ---------------------------------------------------------------------------


async def test_depot_lecture_et_retrait(scene: Scene) -> None:
    rid = (await scene.request())["id"]
    r = await scene.upload(rid)
    assert r.status_code == 201, r.text
    doc = r.json()
    [path] = files(scene.storage)
    assert path.read_bytes() == TRANSCRIPT
    url = f"/equivalence-requests/{rid}/documents/{doc['id']}"
    r = await scene.api.get(f"{url}/content", headers=scene.h)
    assert r.content == TRANSCRIPT and r.headers["X-Content-Type-Options"] == "nosniff"

    err = error(await scene.upload(rid), 409, "CONFLICT")
    assert err["details"]["existing_document_id"] == doc["id"]
    assert len(files(scene.storage)) == 1

    assert (await scene.api.delete(url, headers=scene.h)).status_code == 204
    assert files(scene.storage) == []
    assert (await scene.job(f"equivalence_extraction:{doc['id']}")).status == "cancelled"
    assert (await scene.upload(rid)).status_code == 201  # le même fichier peut revenir


async def test_type_et_taille_refuses(scene: Scene) -> None:
    rid = (await scene.request())["id"]
    error(await scene.upload(rid, b"pas un pdf"), 415, "UNSUPPORTED_MEDIA_TYPE")
    too_big = b"%PDF-1.4" + b"0" * docs.MAX_DOCUMENT_BYTES
    error(await scene.upload(rid, too_big), 413, "PAYLOAD_TOO_LARGE")
    r = await scene.upload(rid, doc_type="photo")
    error(r, 422, "VALIDATION_ERROR")
    assert files(scene.storage) == []


async def test_fichier_retire_si_le_stockage_echoue_apres_ecriture(scene: Scene) -> None:
    """Le fichier est écrit puis l'opération échoue : ni ligne en base ni fichier orphelin."""

    class BrokenStorage(LocalFileStorage):
        async def put(self, key: str, data: bytes, content_type: str) -> None:
            await super().put(key, data, content_type)
            raise OSError("disque plein (test)")

    overrides = app_of(scene.api).dependency_overrides
    rid = (await scene.request())["id"]
    broken = BrokenStorage(scene.storage.root)
    overrides[get_storage] = lambda: broken
    assert (await scene.upload(rid)).status_code == 500
    overrides[get_storage] = lambda: scene.storage
    assert files(scene.storage) == []
    assert (await scene.get(rid, "/documents")).json() == []


async def test_pdf_scanne_message_clair_et_saisie_manuelle(scene: Scene) -> None:
    rid = (await scene.request())["id"]
    doc = (await scene.upload(rid, make_pdf([]))).json()
    assert doc["extraction"]["error_code"] == "pdf_without_text"
    assert "image scannée" in doc["extraction"]["error"]
    assert doc["extraction"]["job"] is None and doc["extraction"]["subjects"] == []
    assert (await scene.put_subjects(rid, ALGO_LINE)).status_code == 200


# --- Lecture par le LLM --------------------------------------------------------------------------


async def test_lecture_est_une_proposition_a_confirmer(scene: Scene) -> None:
    rid = (await scene.request())["id"]
    doc = (await scene.upload(rid)).json()
    llm = ScriptedLlm(
        subjects=[
            subject("Algorithmique 1", LINE, hours="42", credits="5", grade="13,50"),
            subject("Réseaux", "Réseaux 30h", hours="30", credits="4"),  # 4 : inventé
            subject("Chimie", "Chimie 20h"),  # absente du PDF
        ]
    )
    report = await scene.worker(llm, embedder=False)  # l'embedder n'est pas nécessaire ici
    assert [o.status for o in report.outcomes] == ["succeeded"]
    assert "Algorithmique 1 42h" in llm.requests[0]["messages"][1]["content"]

    out = (await scene.get(rid, f"/documents/{doc['id']}")).json()["extraction"]
    assert [s["name"] for s in out["subjects"]] == ["Algorithmique 1", "Réseaux"]
    assert out["subjects"][1]["credits"] is None
    assert {(r["subject"], r["field"]) for r in out["rejected"]} == {
        ("Réseaux", "credits"),
        ("Chimie", "name"),
    }
    assert out["model"] == "doublure-llm" and out["prompt_version"] == "equivalence_extraction_v1"
    # Rien n'est recopié sans confirmation.
    assert (await scene.get(rid, "/subjects")).json() == {"confirmed_at": None, "subjects": []}

    line = {"name": "Algorithmique 1", "hours": 42, "credits": "5", "grade": "13.5"}
    r = await scene.api.put(
        f"/equivalence-requests/{rid}/subjects",
        json={"subjects": [line]},
        headers=scene.h,
    )
    error(r, 422, "VALIDATION_ERROR")
    r = await scene.put_subjects(
        rid,
        {**line, "source_document_id": doc["id"]},
        {"name": "Réseaux", "hours": 28, "source_document_id": doc["id"]},  # corrigée
    )
    assert [s["source"] for s in r.json()["subjects"]] == ["extracted_from_document", "declared"]


async def test_reponse_invalide_du_llm_consomme_un_essai(scene: Scene) -> None:
    rid = (await scene.request())["id"]
    doc = (await scene.upload(rid)).json()
    report = await scene.worker(ScriptedLlm(raw="Voici les matières"))
    assert [o.status for o in report.outcomes] == ["retry_wait"]
    job = await scene.job(f"equivalence_extraction:{doc['id']}")
    assert job.attempts == 1 and "LlmOutputError" in job.last_error


# --- Attente sans modèle -------------------------------------------------------------------------


@pytest.mark.parametrize(
    ("llm", "embedder", "code"),
    [
        (None, True, "llm_not_configured"),
        (ScriptedLlm(error=httpx.ConnectError("refusé")), True, "llm_unreachable"),
        (ScriptedLlm(status=502), True, "llm_unreachable"),
        (ScriptedLlm(), False, "embedder_missing"),
    ],
)
async def test_attente_du_modele(
    scene: Scene, llm: ScriptedLlm | None, embedder: bool, code: str
) -> None:
    rid = await scene.submitted()
    report = await scene.worker(llm, embedder=embedder)
    assert "queued" in [o.status for o in report.outcomes]
    job = await scene.job(f"equivalence_comparison:{rid}")
    assert (job.status, job.attempts, job.last_error_code) == ("queued", 0, code)
    body = (await scene.get(rid)).json()
    assert body["status"] == "analysis_in_progress"
    assert body["analysis"]["state"] == "waiting_for_model" and body["analysis"]["reason"]
    assert error(await scene.get(rid, "/report"), 404, "NOT_FOUND")


async def test_attente_visible_avant_le_worker(scene: Scene) -> None:
    """L'API de test n'a ni LLM ni embedder : l'attente est visible tout de suite."""
    rid = await scene.submitted()
    analysis = (await scene.get(rid)).json()["analysis"]
    assert analysis["state"] == "waiting_for_model"
    assert analysis["reason_code"] == "embedder_missing"


# --- Analyse, rapport, décision ------------------------------------------------------------------


async def analysed(scene: Scene, *subjects: dict) -> str:
    rid = await scene.submitted(*subjects)
    await scene.worker(ScriptedLlm())
    assert (await scene.get(rid)).json()["status"] == "analysis_ready"
    return rid


async def test_rapport_enregistre_et_vue_candidat(scene: Scene) -> None:
    rid = await analysed(scene)
    report = (await scene.get(rid, "/report")).json()
    assert report["review_state"] == "to_review" and report["indicative"] is True
    assert report["indicative_rate"] == "55.56"  # 5 crédits sur 9
    assert [s["name"] for s in report["missing_subjects"]] == ["Réseaux informatiques"]
    assert report["details"] is None
    err = error(await scene.get(rid, "/lines"), 403, "FORBIDDEN")  # D24
    assert err["details"]["reason"] == "decision_pending"

    staff = (await scene.get(rid, "/report", scene.lead)).json()["details"]
    assert staff["llm_model"] == "doublure-llm"
    assert staff["embedding_model"] == "fake-hash-embedder@v1"
    assert staff["prompt_version"] == "equivalence_rationale_v1"
    [line] = (await scene.get(rid, "/lines", scene.lead)).json()["items"]
    proposal = line["proposal"]
    assert proposal["verdict"] == "equivalent" and proposal["missing_criteria"] == []
    assert proposal["target_subject_id"] == str(scene.algo)
    assert proposal["rationale"] == "Les contenus se recoupent largement."
    assert line["decision"] == "proposed" and line["verdict"] is None


async def test_contenus_enregistres_et_envoyes_au_llm(scene: Scene) -> None:
    llm = ScriptedLlm(rationale="Proximité de 73 %.")  # nombre absent des faits
    rid = await scene.submitted()
    await scene.worker(llm)
    assert any(ALGO in r["messages"][1]["content"] for r in llm.requests)
    [line] = (await scene.get(rid, "/lines", scene.lead)).json()["items"]
    assert line["origin_subject"]["content"] == ALGO
    assert line["proposal"]["rationale"] is None  # écartée, sans texte de repli


async def test_intitule_identique_seul_n_est_pas_evalue(scene: Scene) -> None:
    rid = await analysed(scene, {"name": "Algorithmique"})
    [line] = (await scene.get(rid, "/lines", scene.lead)).json()["items"]
    assert line["proposal"]["verdict"] is None
    assert {m["criterion"] for m in line["proposal"]["missing_criteria"]} == {
        "content",
        "competencies",
        "credits",
        "hours",
    }
    report = (await scene.get(rid, "/report")).json()
    assert report["indicative_rate"] is None
    assert [s["name"] for s in report["unassessed_subjects"]] == ["Algorithmique"]


async def decide(scene: Scene, rid: str, line_id: str, **body) -> httpx.Response:
    return await scene.api.patch(
        f"/equivalence-requests/{rid}/lines/{line_id}", json=body, headers=scene.lead
    )


async def test_decision_humaine_complete(scene: Scene) -> None:
    network = {"name": "Introduction aux réseaux", "credits": "3", "hours": 30}
    rid = await analysed(scene, ALGO_LINE, network)
    ids = [i["id"] for i in (await scene.get(rid, "/lines", scene.lead)).json()["items"]]
    r = await decide(scene, rid, ids[0], decision="accepted")
    error(r, 409, "INVALID_STATUS_TRANSITION")  # pas encore pris en charge
    assert (await scene.move(rid, "under_review", scene.lead)).status_code == 200

    r = await decide(scene, rid, ids[0], decision="accepted")
    assert r.status_code == 200, r.text
    assert r.json()["decided_credits"] == "5.0" and r.json()["verdict"] == "equivalent"
    assert r.json()["decided_by"] == str(scene.world.lead_a)
    err = error(await scene.move(rid, "approved", scene.lead), 409, "INVALID_STATUS_TRANSITION")
    assert err["details"]["failed_guards"] == ["lines_pending"]

    later = str(scene.later)  # matière de 2e année : hors du périmètre comparé
    body = {"decision": "modified", "decided_credits": "3"}
    error(await decide(scene, rid, ids[1], **body), 422, "VALIDATION_ERROR")
    r = await decide(scene, rid, ids[1], **body, target_subject_id=later)
    error(r, 422, "VALIDATION_ERROR")
    r = await decide(scene, rid, ids[1], **body, target_subject_id=str(scene.algo))
    assert error(r, 409, "CONFLICT")["details"]["reason"] == "target_already_granted"
    r = await decide(scene, rid, ids[1], **body, target_subject_id=str(scene.network))
    assert r.json()["verdict"] == "partial"
    error(await decide(scene, rid, ids[1], **body), 409, "INVALID_STATUS_TRANSITION")

    r = await scene.move(rid, "partially_approved", scene.lead)
    assert r.json()["decision_summary"] == {
        "accepted": 1,
        "modified": 1,
        "rejected": 0,
        "credits_granted": "8.0",
    }
    report = (await scene.get(rid, "/report")).json()
    assert report["review_state"] == "validated"
    assert len((await scene.get(rid, "/lines")).json()["items"]) == 2  # visible après décision
    assert await scene.history(rid) == [
        ("draft", "candidate", False),
        ("submitted", "candidate", False),
        ("analysis_in_progress", "system", False),
        ("analysis_ready", "ai_agent", False),
        ("under_review", "staff", False),
        ("partially_approved", "staff", True),
    ]
    assert await scene.history(ids[0]) == [("accepted", "staff", True)]
    error(await scene.move(rid, "withdrawn", scene.h), 409, "INVALID_STATUS_TRANSITION")


async def test_refus_exige_un_motif(scene: Scene) -> None:
    rid = await analysed(scene)
    await scene.move(rid, "under_review", scene.lead)
    [line] = (await scene.get(rid, "/lines", scene.lead)).json()["items"]
    error(await decide(scene, rid, line["id"], decision="rejected"), 422, "VALIDATION_ERROR")
    r = await decide(scene, rid, line["id"], decision="rejected", comment="Contenu insuffisant")
    assert r.status_code == 200
    err = error(await scene.move(rid, "approved", scene.lead), 409, "INVALID_STATUS_TRANSITION")
    assert err["details"]["failed_guards"] == ["no_line_granted"]
    error(await scene.move(rid, "rejected", scene.lead), 422, "VALIDATION_ERROR")
    r = await scene.move(rid, "rejected", scene.lead, "Aucune matière reconnue")
    assert r.json()["status_reason"] == "Aucune matière reconnue"
    assert (await scene.get(rid, "/report")).json()["review_state"] == "rejected"


async def test_complement_garde_les_lignes_decidees(scene: Scene) -> None:
    rid = await analysed(scene, ALGO_LINE, {"name": "Réseaux", "hours": 30})
    await scene.move(rid, "under_review", scene.lead)
    lines = (await scene.get(rid, "/lines", scene.lead)).json()["items"]
    assert (await decide(scene, rid, lines[0]["id"], decision="accepted")).status_code == 200
    error(await scene.move(rid, "incomplete", scene.lead), 422, "VALIDATION_ERROR")
    r = await scene.move(rid, "incomplete", scene.lead, "Ajoutez le descriptif de Réseaux")
    assert r.json()["status"] == "incomplete"

    r = await scene.put_subjects(rid, {"name": "Réseaux", "hours": 30, "credits": "4"})
    assert [(s["name"], s["locked"]) for s in r.json()["subjects"]] == [
        ("Algorithmique 1", True),
        ("Réseaux", False),
    ]
    assert (await scene.move(rid, "submitted", scene.h)).json()["status"] == "analysis_in_progress"
    await scene.worker(ScriptedLlm())
    lines = (await scene.get(rid, "/lines", scene.lead)).json()["items"]
    assert [x["decision"] for x in lines] == ["accepted", "proposed"]


async def test_dossier_incomplet_et_retrait(scene: Scene) -> None:
    rid = (await scene.request())["id"]
    r = await scene.move(rid, "submitted", scene.h)
    assert r.json()["status"] == "incomplete" and "Relevé" in r.json()["status_reason"]
    doc = (await scene.upload(rid)).json()
    await scene.put_subjects(rid, ALGO_LINE)
    assert (await scene.move(rid, "submitted", scene.h)).json()["status"] == "analysis_in_progress"
    error(await scene.put_subjects(rid, ALGO_LINE), 409, "INVALID_STATUS_TRANSITION")
    assert (await scene.move(rid, "withdrawn", scene.h)).json()["status"] == "withdrawn"
    assert (await scene.job(f"equivalence_comparison:{rid}")).status == "cancelled"
    # La pièce d'une demande retirée peut être reprise.
    again = await scene.request(transcript_document_ids=[doc["id"]])
    assert again["transcript_document_ids"] == [doc["id"]]


async def test_echec_definitif_passe_en_revue_manuelle_puis_relance(scene: Scene) -> None:
    rid = await scene.submitted()
    async with scene.conn.begin_nested():
        await scene.conn.exec_driver_sql("UPDATE job SET max_attempts = 1")
    await scene.worker(ScriptedLlm(status=400))
    body = (await scene.get(rid)).json()
    assert body["status"] == "under_review" and body["analysis"]["state"] == "failed"
    [line] = (await scene.get(rid, "/lines", scene.lead)).json()["items"]
    assert line["proposal"] is None
    r = await scene.api.post(f"/equivalence-requests/{rid}/analysis", headers=scene.lead)
    assert r.status_code == 202 and r.json()["status"] == "analysis_in_progress"
    await scene.worker(ScriptedLlm())
    assert await scene.db_status(rid) == "analysis_ready"


async def test_metadata_illisible(scene: Scene) -> None:
    rid = (await scene.request())["id"]
    r = await scene.api.post(
        f"/equivalence-requests/{rid}/documents",
        files={"file": ("r.pdf", TRANSCRIPT, "application/pdf")},
        data={"metadata": json.dumps({"doc_type": "transcript", "x": 1})},
        headers=scene.h,
    )
    error(r, 422, "VALIDATION_ERROR")
