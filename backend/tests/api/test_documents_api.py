"""SA-41 : API de gestion des documents (`/staff/documents`), droits et cycle de vie.

Base réelle db-test (transaction annulée à la fin de chaque test), stockage local dans un
dossier temporaire (dépendance `get_storage` surchargée). Fichiers fabriqués par le test.
"""

from __future__ import annotations

import json
import uuid
from collections.abc import Iterator
from datetime import timedelta
from typing import Any

import httpx
import pytest
from sqlalchemy import func, select, update
from sqlalchemy.ext.asyncio import AsyncSession

from app.api.v1 import documents as documents_api
from app.core.storage import LocalFileStorage, get_storage
from app.models import Document, DocumentVersion, StatusHistory
from app.models.jobs import SyncJob
from app.services.catalogue.publication import today_tunis
from tests.api.conftest import World, headers
from tests.services.test_document_changes import ensure_active_model

pytestmark = pytest.mark.db

BASE = "/staff/documents"


def pdf(text: str = "guide") -> bytes:
    return f"%PDF-1.7\n% document de test : {text}\n%%EOF\n".encode()


def _app_of(client: httpx.AsyncClient) -> Any:
    """Application derrière le client (sans repasser par `shared_app()`, qui remettrait à zéro
    les surcharges, dont la session liée à la transaction du test)."""
    return client._transport.app  # type: ignore[attr-defined]


@pytest.fixture
def storage(tmp_path, api: httpx.AsyncClient) -> Iterator[LocalFileStorage]:
    store = LocalFileStorage(tmp_path / "stockage")
    app = _app_of(api)
    app.dependency_overrides[get_storage] = lambda: store
    yield store
    app.dependency_overrides.pop(get_storage, None)


@pytest.fixture
async def ready(world: World, db_session: AsyncSession, storage: LocalFileStorage) -> World:
    await ensure_active_model(db_session)
    await db_session.commit()
    return world


def h_entr() -> dict[str, str]:
    return headers("interview_lead", user=uuid.uuid4())


async def upload(
    api: httpx.AsyncClient,
    h: dict[str, str],
    metadata: dict[str, Any] | None,
    data: bytes | None = None,
    *,
    url: str = BASE,
    filename: str = "guide.pdf",
) -> httpx.Response:
    files = {
        "file": (filename, data if data is not None else pdf(uuid.uuid4().hex), "application/pdf")
    }
    form = {"metadata": json.dumps(metadata)} if metadata is not None else {}
    return await api.post(url, files=files, data=form, headers=h)


def meta(w: World, **kw: Any) -> dict[str, Any]:
    return (
        {"title": "Guide des admissions (test)", "doc_type": "official_guide"}
        | {"programme_ids": [str(w.programme)]}
        | kw
    )


async def create(api: httpx.AsyncClient, w: World, **kw: Any) -> dict[str, Any]:
    r = await upload(api, w.h_lead_a(), meta(w, **kw))
    assert r.status_code == 201, r.text
    return r.json()


async def mark_indexed(session: AsyncSession, version_id: str) -> None:
    """Pose en base l'état `indexed`, sans lancer le worker (testé dans `tests/jobs`)."""
    await session.execute(
        update(DocumentVersion)
        .where(DocumentVersion.id == uuid.UUID(version_id))
        .values(index_status="indexed")
    )
    await session.commit()


async def add_version(
    api: httpx.AsyncClient, h: dict[str, str], doc_id: str, **metadata: Any
) -> httpx.Response:
    return await upload(api, h, metadata or None, url=f"{BASE}/{doc_id}/versions")


# --- Ajouter, consulter, lister ---------------------------------------------------------------


async def test_ajouter_puis_consulter_un_document(
    api: httpx.AsyncClient, ready: World, storage: LocalFileStorage
):
    w = ready
    r = await upload(api, w.h_lead_a(), meta(w), pdf("v1"), filename="Guide 2027.pdf")
    assert r.status_code == 201, r.text
    body = r.json()
    doc, ver = body["document"], body["version"]
    assert r.headers["Location"].endswith(f"{BASE}/{doc['id']}")
    assert doc["institution_id"] == str(w.iit) and doc["programme_ids"] == [str(w.programme)]
    assert doc["publication_status"] == "draft" and ver["version"] == 1
    assert ver["file_name"] == "Guide 2027.pdf" and ver["storage_key"].startswith("documents/")
    assert await storage.get(ver["storage_key"]) == pdf("v1")
    assert body["sync_job_id"]

    r = await api.get(f"{BASE}/{doc['id']}", headers=w.h_direction())
    assert r.status_code == 200 and r.headers["ETag"].startswith('W/"')
    assert r.json()["latest_version"]["id"] == ver["id"]

    r = await api.get(f"{BASE}/{doc['id']}/versions", headers=w.h_admin())
    assert [v["version"] for v in r.json()["items"]] == [1]
    assert r.json()["meta"]["total_items"] == 1

    # Hors périmètre : le document n'existe pas pour le responsable ISB.
    r = await api.get(f"{BASE}/{doc['id']}", headers=w.h_isb())
    assert r.status_code == 404


async def test_lister_filtres_et_perimetre(api: httpx.AsyncClient, ready: World):
    w = ready
    iit = await create(api, w, title="Règlement des examens (test)", doc_type="regulation")
    isb = await upload(api, w.h_isb(), {"title": "Brochure ISB (test)", "doc_type": "brochure"})
    assert isb.status_code == 201, isb.text
    common = await create(api, w, title="FAQ commune (test)", institution_id=None, programme_ids=[])

    async def ids(h: dict[str, str], **params: Any) -> set[str]:
        r = await api.get(BASE, headers=h, params={"page_size": 100} | params)
        assert r.status_code == 200, r.text
        return {d["id"] for d in r.json()["items"]}

    mine = {iit["document"]["id"], common["document"]["id"]}
    assert mine <= await ids(w.h_lead_a())
    assert isb.json()["document"]["id"] not in await ids(w.h_lead_a())
    assert common["document"]["id"] in await ids(w.h_isb())  # communs visibles des deux
    assert isb.json()["document"]["id"] in await ids(w.h_direction())
    assert await ids(w.h_lead_a(), doc_type="regulation") >= {iit["document"]["id"]}
    assert iit["document"]["id"] not in await ids(w.h_lead_a(), doc_type="faq")
    assert await ids(w.h_lead_a(), common="true") == await ids(w.h_admin(), common="true")
    assert iit["document"]["id"] in await ids(w.h_lead_a(), q="examens")
    assert iit["document"]["id"] in await ids(w.h_lead_a(), programme_id=str(w.programme))
    assert iit["document"]["id"] in await ids(w.h_lead_a(), status="draft")
    assert iit["document"]["id"] not in await ids(w.h_lead_a(), status="published")


# --- Décision 3 : documents communs créés par un responsable -----------------------------------


async def test_responsable_cree_un_document_commun(api: httpx.AsyncClient, ready: World):
    w = ready
    body = await create(api, w, institution_id=None, programme_ids=[], code=f"FAQ-{w.tag}")
    doc_id = body["document"]["id"]
    assert body["document"]["institution_id"] is None
    # L'autre responsable le lit et peut y déposer une version.
    assert (await api.get(f"{BASE}/{doc_id}", headers=w.h_isb())).status_code == 200
    r = await add_version(api, w.h_isb(), doc_id)
    assert r.status_code == 201, r.text
    assert r.json()["version"]["version"] == 2
    # Sans `institution_id` : l'institution du responsable (pas un document commun).
    own = await create(api, w)
    assert own["document"]["institution_id"] == str(w.iit)


# --- Contrôles de l'envoi ------------------------------------------------------------------------


async def test_taille_limitee_avant_lecture(
    api: httpx.AsyncClient, ready: World, monkeypatch: pytest.MonkeyPatch
):
    w = ready
    monkeypatch.setattr(documents_api, "max_request_bytes", lambda: 256)
    # 1) Content-Length annoncé trop grand : refus sans lire le corps.
    r = await upload(api, w.h_lead_a(), meta(w), pdf("x" * 1024))
    assert r.status_code == 413, r.text
    assert r.json()["error"]["code"] == "PAYLOAD_TOO_LARGE"

    # 2) Corps envoyé par morceaux sans Content-Length : lecture interrompue à la limite.
    async def chunks():
        yield b'--b\r\nContent-Disposition: form-data; name="file"; filename="g.pdf"\r\n\r\n'
        for _ in range(64):
            yield b"%PDF-" + b"x" * 64

    r = await api.post(
        BASE,
        content=chunks(),
        headers=w.h_lead_a() | {"Content-Type": "multipart/form-data; boundary=b"},
    )
    assert r.status_code == 413, r.text


@pytest.mark.parametrize(
    ("kind", "status", "code"),
    [
        ("json", 415, "UNSUPPORTED_MEDIA_TYPE"),
        ("png", 415, "UNSUPPORTED_MEDIA_TYPE"),
        ("no_file", 422, "VALIDATION_ERROR"),
        ("no_metadata", 422, "VALIDATION_ERROR"),
        ("bad_json", 422, "VALIDATION_ERROR"),
        ("bad_metadata", 422, "VALIDATION_ERROR"),
    ],
)
async def test_envoi_refuse(
    api: httpx.AsyncClient,
    ready: World,
    storage: LocalFileStorage,
    kind: str,
    status: int,
    code: str,
):
    w = ready
    h = w.h_lead_a()
    if kind == "json":
        r = await api.post(BASE, json=meta(w), headers=h)
    elif kind == "png":
        r = await upload(api, h, meta(w), b"\x89PNG\r\n\x1a\n image")
    elif kind == "no_file":
        r = await api.post(BASE, data={"metadata": json.dumps(meta(w))}, files={}, headers=h)
        if r.status_code == 415:  # httpx envoie du form-urlencoded sans fichier
            r = await api.post(
                BASE,
                files={"metadata": (None, json.dumps(meta(w)), "application/json")},
                headers=h,
            )
    elif kind == "no_metadata":
        r = await upload(api, h, None)
    elif kind == "bad_json":
        r = await api.post(
            BASE,
            files={"file": ("g.pdf", pdf(), "application/pdf")},
            data={"metadata": "{"},
            headers=h,
        )
    else:
        r = await upload(api, h, {"title": "x", "doc_type": "inconnu"})
    assert r.status_code == status, r.text
    err = r.json()["error"]
    assert err["code"] == code
    if kind == "bad_metadata":
        assert {d["field"] for d in err["details"]} >= {"metadata.title", "metadata.doc_type"}
    assert list(storage.root.rglob("*.pdf")) == []


@pytest.mark.parametrize("kind", ["truncated", "unknown_part", "duplicate_part"])
async def test_multipart_mal_forme_422(
    api: httpx.AsyncClient, ready: World, storage: LocalFileStorage, kind: str
):
    """Analyse par python-multipart : corps tronqué, partie inconnue ou en double → 422."""
    w = ready
    h = w.h_lead_a()
    file_part = ("g.pdf", pdf(), "application/pdf")
    if kind == "truncated":
        body = b'--b\r\nContent-Disposition: form-data; name="file"; filename="g.pdf"\r\n'
        r = await api.post(
            BASE, content=body, headers=h | {"Content-Type": "multipart/form-data; boundary=b"}
        )
    elif kind == "unknown_part":
        r = await api.post(
            BASE,
            files={"file": file_part},
            data={"metadata": json.dumps(meta(w)), "autre": "x"},
            headers=h,
        )
    else:
        r = await api.post(
            BASE,
            files=[("file", file_part), ("file", file_part)],
            data={"metadata": json.dumps(meta(w))},
            headers=h,
        )
    assert r.status_code == 422, r.text
    err = r.json()["error"]
    assert err["code"] == "VALIDATION_ERROR"
    if kind != "truncated":
        assert err["details"][0]["issue"] == kind
    assert list(storage.root.rglob("*.pdf")) == []


async def test_fichier_trop_grand_lecture_bornee(
    api: httpx.AsyncClient, ready: World, monkeypatch: pytest.MonkeyPatch
):
    """Corps sous la limite mais fichier au-delà de `MAX_FILE_BYTES` : 413 (lecture bornée)."""
    w = ready
    monkeypatch.setattr(documents_api, "MAX_FILE_BYTES", 512)
    r = await upload(api, w.h_lead_a(), meta(w), pdf("x" * 2048))
    assert r.status_code == 413, r.text
    assert r.json()["error"]["details"]["max_bytes"] == 512


async def test_meme_contenu_refuse(api: httpx.AsyncClient, ready: World):
    w = ready
    r = await upload(api, w.h_lead_a(), meta(w), pdf("same"))
    doc_id = r.json()["document"]["id"]
    r = await upload(api, w.h_lead_a(), None, pdf("same"), url=f"{BASE}/{doc_id}/versions")
    assert r.status_code == 409
    assert r.json()["error"]["details"]["reason"] == "duplicate_content"


async def test_envoi_idempotent(
    ready: World, api_raw: httpx.AsyncClient, storage: LocalFileStorage
):
    """Même clé + même corps : réponse rejouée, un seul document créé."""
    w = ready
    _app_of(api_raw).dependency_overrides[get_storage] = lambda: storage
    req = httpx.Request(
        "POST",
        "http://test/api/v1" + BASE,
        files={"file": ("g.pdf", pdf("idem"), "application/pdf")},
        data={"metadata": json.dumps(meta(w))},
    )
    body = req.read()
    h = w.h_lead_a() | {
        "Content-Type": req.headers["Content-Type"],
        "Idempotency-Key": str(uuid.uuid4()),
    }
    first = await api_raw.post(BASE, content=body, headers=h)
    second = await api_raw.post(BASE, content=body, headers=h)
    assert first.status_code == second.status_code == 201, second.text
    assert second.headers.get("Idempotent-Replayed") == "true"
    assert first.json()["document"]["id"] == second.json()["document"]["id"]


# --- Modifier les informations -------------------------------------------------------------------


async def test_modifier_les_informations(api: httpx.AsyncClient, ready: World):
    w = ready
    doc_id = (await create(api, w))["document"]["id"]
    url = f"{BASE}/{doc_id}"
    patch = {"title": "Guide des admissions 2027 (test)", "doc_type": "faq", "programme_ids": []}

    r = await api.patch(url, json=patch, headers=w.h_lead_a())
    assert r.status_code == 428
    r = await api.patch(url, json=patch, headers=w.h_lead_a() | {"If-Match": 'W/"perime"'})
    assert r.status_code == 412

    etag = (await api.get(url, headers=w.h_lead_a())).headers["ETag"]
    r = await api.patch(url, json=patch, headers=w.h_lead_a() | {"If-Match": etag})
    assert r.status_code == 200, r.text
    out = r.json()
    assert (out["title"], out["doc_type"], out["programme_ids"]) == (patch["title"], "faq", [])
    assert r.headers["ETag"] != etag
    # L'ancien ETag est périmé.
    r = await api.patch(
        url, json={"title": "Autre titre"}, headers=w.h_lead_a() | {"If-Match": etag}
    )
    assert r.status_code == 412

    # Formation d'une autre institution refusée ; corps vide refusé.
    new_etag = (await api.get(url, headers=w.h_lead_a())).headers["ETag"]
    r = await api.patch(
        url,
        json={"programme_ids": [str(w.isb_programme)]},
        headers=w.h_lead_a() | {"If-Match": new_etag},
    )
    assert r.status_code == 422
    r = await api.patch(url, json={}, headers=w.h_lead_a() | {"If-Match": new_etag})
    assert r.status_code == 422


# --- Publier une version ---------------------------------------------------------------------


async def test_publier_refuse_tant_que_non_indexee(api: httpx.AsyncClient, ready: World):
    w = ready
    body = await create(api, w)
    url = f"{BASE}/{body['document']['id']}/versions/{body['version']['id']}/publish"
    r = await api.post(url, headers=w.h_lead_a())
    assert r.status_code == 409
    error = r.json()["error"]
    assert error["code"] == "NOT_INDEXED_YET"
    # Aucun modèle livré : le refus et l'historique disent ce qui est attendu.
    assert "En attente du modèle" in error["message"]
    r = await api.get(f"/staff/sync-jobs/{body['sync_job_id']}", headers=w.h_lead_a())
    assert (r.json()["status"], r.json()["waiting_reason"]) == (
        "queued",
        error["details"]["waiting_reason"],
    )


async def test_publier_une_nouvelle_version_archive_la_precedente(
    api: httpx.AsyncClient, ready: World, db_session: AsyncSession
):
    w = ready
    body = await create(api, w)
    doc_id, v1 = body["document"]["id"], body["version"]["id"]
    await mark_indexed(db_session, v1)
    r = await api.post(f"{BASE}/{doc_id}/versions/{v1}/publish", headers=w.h_lead_a())
    assert r.status_code == 200, r.text
    first = r.json()
    assert first["version"]["publication_status"] == "published"
    assert first["version"]["published_by"] == str(w.lead_a)  # l'auteur publie lui-même
    assert first["version"]["valid_from"] == today_tunis().isoformat()
    assert first["previous_version"] is None and first["sync_jobs"] == []

    # Publier deux fois : transition invalide.
    r = await api.post(f"{BASE}/{doc_id}/versions/{v1}/publish", headers=w.h_lead_a())
    assert r.json()["error"]["code"] == "INVALID_STATUS_TRANSITION"

    v2 = (await add_version(api, w.h_lead_a(), doc_id)).json()["version"]["id"]
    await mark_indexed(db_session, v2)
    r = await api.post(f"{BASE}/{doc_id}/versions/{v2}/publish", headers=w.h_direction())
    assert r.status_code == 200, r.text
    second = r.json()
    assert second["version"]["published_by"] == str(w.direction)
    assert second["previous_version"]["id"] == v1
    assert second["previous_version"]["publication_status"] == "archived"
    [job] = second["sync_jobs"]
    assert (job["operation"], job["document_version_id"]) == ("delete", v1)
    sync = await db_session.get(SyncJob, uuid.UUID(job["id"]))
    assert sync is not None and sync.trigger == "archived"

    doc = (await api.get(f"{BASE}/{doc_id}", headers=w.h_lead_a())).json()
    assert doc["publication_status"] == "published"
    assert doc["current_published_version"]["id"] == v2
    transitions = await db_session.scalar(
        select(func.count())
        .select_from(StatusHistory)
        .where(StatusHistory.entity_id.in_([uuid.UUID(v1), uuid.UUID(v2)]))
    )
    assert transitions == 3  # v1 publiée, v1 archivée, v2 publiée


async def test_publication_future_garde_l_ancienne_jusqu_a_la_date(
    api: httpx.AsyncClient, ready: World, db_session: AsyncSession
):
    w = ready
    body = await create(api, w)
    doc_id, v1 = body["document"]["id"], body["version"]["id"]
    await mark_indexed(db_session, v1)
    assert (
        await api.post(f"{BASE}/{doc_id}/versions/{v1}/publish", headers=w.h_lead_a())
    ).status_code == 200
    start = today_tunis() + timedelta(days=30)
    r = await add_version(api, w.h_lead_a(), doc_id, valid_from=start.isoformat())
    v2 = r.json()["version"]["id"]
    await mark_indexed(db_session, v2)
    r = await api.post(f"{BASE}/{doc_id}/versions/{v2}/publish", headers=w.h_lead_a())
    assert r.status_code == 200, r.text
    prev = r.json()["previous_version"]
    assert prev["id"] == v1 and prev["publication_status"] == "published"
    assert prev["valid_to"] == start.isoformat()
    assert r.json()["sync_jobs"] == []  # la tâche d'expiration (SA-50) l'archivera
    doc = (await api.get(f"{BASE}/{doc_id}", headers=w.h_lead_a())).json()
    assert doc["current_published_version"]["id"] == v1


# --- Retirer un document, supprimer un brouillon --------------------------------------------------


async def test_retirer_un_document(api: httpx.AsyncClient, ready: World, db_session: AsyncSession):
    w = ready
    body = await create(api, w)
    doc_id, v1 = body["document"]["id"], body["version"]["id"]
    await mark_indexed(db_session, v1)
    await api.post(f"{BASE}/{doc_id}/versions/{v1}/publish", headers=w.h_lead_a())
    v2 = (await add_version(api, w.h_lead_a(), doc_id)).json()["version"]["id"]

    r = await api.post(
        f"{BASE}/{doc_id}/archive", json={"reason": "Remplacé (test)"}, headers=w.h_lead_a()
    )
    assert r.status_code == 202, r.text
    out = r.json()
    assert out["document"]["publication_status"] == "archived"
    assert out["document"]["current_published_version"] is None
    assert {(j["operation"], j["document_version_id"]) for j in out["sync_jobs"]} == {
        ("delete", v1),
        ("delete", v2),
    }
    statuses = set(
        await db_session.scalars(
            select(DocumentVersion.publication_status).where(
                DocumentVersion.document_id == uuid.UUID(doc_id)
            )
        )
    )
    assert statuses == {"archived"}
    archived_at = await db_session.scalar(
        select(Document.archived_at).where(Document.id == uuid.UUID(doc_id))
    )
    assert archived_at is not None

    # Plus rien ensuite : nouveau retrait, nouvelle version, modification.
    r = await api.post(f"{BASE}/{doc_id}/archive", headers=w.h_lead_a())
    assert r.json()["error"]["code"] == "INVALID_STATUS_TRANSITION"
    r = await add_version(api, w.h_lead_a(), doc_id)
    assert r.json()["error"]["code"] == "DOCUMENT_LOCKED"
    r = await api.patch(
        f"{BASE}/{doc_id}",
        json={"title": "Nouveau titre"},
        headers=w.h_lead_a() | {"If-Match": "*"},
    )
    assert r.json()["error"]["code"] == "DOCUMENT_LOCKED"


async def test_supprimer_un_brouillon_l_archive(
    api: httpx.AsyncClient, ready: World, db_session: AsyncSession
):
    w = ready
    body = await create(api, w)
    doc_id, v1 = body["document"]["id"], body["version"]["id"]
    r = await api.delete(f"{BASE}/{doc_id}/versions/{v1}", headers=w.h_lead_a())
    assert r.status_code == 200, r.text
    assert r.json()["version"]["publication_status"] == "archived"
    assert r.json()["sync_job"]["operation"] == "delete"
    # Jamais de suppression physique : la ligne et l'historique restent.
    assert await db_session.get(DocumentVersion, uuid.UUID(v1)) is not None
    r = await api.delete(f"{BASE}/{doc_id}/versions/{v1}", headers=w.h_lead_a())
    assert r.status_code == 409


# --- Télécharger -------------------------------------------------------------------------------


async def test_telecharger_le_fichier(api: httpx.AsyncClient, ready: World):
    w = ready
    r = await upload(api, w.h_lead_a(), meta(w), pdf("dl"), filename="Règlement été.pdf")
    doc_id, ver = r.json()["document"]["id"], r.json()["version"]["id"]
    url = f"{BASE}/{doc_id}/versions/{ver}/content"
    r = await api.get(url, headers=w.h_direction())
    assert r.status_code == 200
    assert r.content == pdf("dl")
    assert r.headers["content-type"] == "application/pdf"
    assert "attachment" in r.headers["content-disposition"]
    assert "R%C3%A8glement" in r.headers["content-disposition"]
    assert (await api.get(url, headers=w.h_isb())).status_code == 404
    other = (await create(api, w))["document"]["id"]
    r = await api.get(f"{BASE}/{other}/versions/{ver}/content", headers=w.h_lead_a())
    assert r.status_code == 404


# --- Matrice des rôles ---------------------------------------------------------------------------

CALLERS = ("A", "ISB", "DIR", "ADM", "ENTR", "CAND")
#: action → appelant → statut attendu (SA-5 §4 + décisions 3 et 5 ; hors périmètre → 404).
MATRIX: dict[str, dict[str, int]] = {
    "list": {"A": 200, "ISB": 200, "DIR": 200, "ADM": 200, "ENTR": 403, "CAND": 403},
    "read": {"A": 200, "ISB": 404, "DIR": 200, "ADM": 200, "ENTR": 403, "CAND": 403},
    "create": {"A": 201, "ISB": 403, "DIR": 403, "ADM": 201, "ENTR": 403, "CAND": 403},
    "modify": {"A": 200, "ISB": 404, "DIR": 403, "ADM": 200, "ENTR": 403, "CAND": 403},
    "add_version": {"A": 201, "ISB": 404, "DIR": 403, "ADM": 201, "ENTR": 403, "CAND": 403},
    "publish": {"A": 200, "ISB": 404, "DIR": 200, "ADM": 403, "ENTR": 403, "CAND": 403},
    "withdraw": {"A": 202, "ISB": 404, "DIR": 202, "ADM": 403, "ENTR": 403, "CAND": 403},
    "discard": {"A": 200, "ISB": 404, "DIR": 403, "ADM": 200, "ENTR": 403, "CAND": 403},
    "download": {"A": 200, "ISB": 404, "DIR": 200, "ADM": 200, "ENTR": 403, "CAND": 403},
}


def caller(w: World, who: str) -> dict[str, str]:
    return {
        "A": w.h_lead_a,
        "ISB": w.h_isb,
        "DIR": w.h_direction,
        "ADM": w.h_admin,
        "ENTR": h_entr,
        "CAND": w.h_candidate,
    }[who]()


CASES = [(a, c) for a in MATRIX for c in CALLERS]


@pytest.mark.parametrize(("action", "who"), CASES, ids=[f"{a}-{c}" for a, c in CASES])
async def test_matrice_des_roles(
    api: httpx.AsyncClient, ready: World, db_session: AsyncSession, action: str, who: str
):
    w = ready
    h = caller(w, who)
    if action == "list":
        r = await api.get(BASE, headers=h)
    elif action == "create":
        # ISB qui vise l'institution IIT : création hors périmètre → 403.
        r = await upload(api, h, meta(w, institution_id=str(w.iit)))
    else:
        body = await create(api, w)
        doc_id, ver = body["document"]["id"], body["version"]["id"]
        if action == "read":
            r = await api.get(f"{BASE}/{doc_id}", headers=h)
        elif action == "modify":
            r = await api.patch(
                f"{BASE}/{doc_id}", json={"title": "Titre modifié"}, headers=h | {"If-Match": "*"}
            )
        elif action == "add_version":
            r = await add_version(api, h, doc_id)
        elif action == "publish":
            await mark_indexed(db_session, ver)
            r = await api.post(f"{BASE}/{doc_id}/versions/{ver}/publish", headers=h)
        elif action == "withdraw":
            r = await api.post(f"{BASE}/{doc_id}/archive", headers=h)
        elif action == "discard":
            r = await api.delete(f"{BASE}/{doc_id}/versions/{ver}", headers=h)
        else:
            r = await api.get(f"{BASE}/{doc_id}/versions/{ver}/content", headers=h)
    assert r.status_code == MATRIX[action][who], r.text
    if r.status_code == 403 and action == "create" and who == "ISB":
        assert r.json()["error"]["details"] == {"reason": "out_of_scope"}


def test_matrice_complete():
    for action, row in MATRIX.items():
        assert set(row) == set(CALLERS), action
    assert MATRIX["publish"]["ADM"] == 403  # D-H : l'admin ne publie jamais
    assert MATRIX["create"]["DIR"] == 403  # la direction ne dépose pas
