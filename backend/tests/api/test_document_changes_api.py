"""SA-48 : route d'historique des changements (`GET /staff/sync-jobs`), rôles et périmètre."""

from __future__ import annotations

import uuid

import httpx
import pytest
from sqlalchemy.ext.asyncio import AsyncSession

from app.services.documents.changes import DocumentChange, record_change
from tests.api.conftest import World, headers
from tests.services.test_document_changes import Docs, ensure_active_model

pytestmark = pytest.mark.db


@pytest.fixture
async def seeded(world: World, db_session: AsyncSession) -> dict:
    """3 changements sur un document IIT (2 versions + retrait de v1), 1 sur un document ISB."""
    await ensure_active_model(db_session)
    docs = Docs(world=world, session=db_session)
    iit_doc, isb_doc = await docs.document(world.iit), await docs.document(world.isb)
    v1, v2 = await docs.version(iit_doc, 1), await docs.version(iit_doc, 2)
    for v, change in (
        (v1, DocumentChange.VERSION_ADDED),
        (v2, DocumentChange.VERSION_ADDED),
        (v1, DocumentChange.VERSION_ARCHIVED),
    ):
        await record_change(
            db_session, document_version=v, change=change, requested_by=world.lead_a
        )
    v_isb = await docs.version(isb_doc)
    isb_job = await record_change(
        db_session, document_version=v_isb, change=DocumentChange.VERSION_ADDED, requested_by=None
    )
    out = {"iit_doc": iit_doc.id, "isb_doc": isb_doc.id, "v1": v1.id, "isb_job": isb_job.id}
    await db_session.commit()
    return out


async def test_historique_pagine_responsable(api: httpx.AsyncClient, world: World, seeded: dict):
    r = await api.get(
        "/staff/sync-jobs",
        params={"document_id": str(seeded["iit_doc"]), "page_size": 2},
        headers=world.h_lead_a(),
    )
    assert r.status_code == 200, r.text
    body = r.json()
    assert body["meta"] == {"page": 1, "page_size": 2, "total_items": 3, "total_pages": 2}
    first = body["items"][0]
    assert first["type"] == "vector_sync"
    assert first["status"] == "queued"
    assert set(first) >= {
        "id",
        "document_id",
        "document_version_id",
        "operation",
        "trigger",
        "attempts",
        "last_error",
        "created_at",
        "finished_at",
        "requested_by",
        "chunker_version",
    }
    r2 = await api.get(
        "/staff/sync-jobs",
        params={"document_id": str(seeded["iit_doc"]), "page_size": 2, "page": 2},
        headers=world.h_lead_a(),
    )
    assert len(r2.json()["items"]) == 1
    ids = {i["id"] for i in body["items"]} | {i["id"] for i in r2.json()["items"]}
    assert len(ids) == 3


async def test_filtres_operation_et_version(api: httpx.AsyncClient, world: World, seeded: dict):
    r = await api.get(
        "/staff/sync-jobs",
        params={"document_version_id": str(seeded["v1"]), "operation": "delete"},
        headers=world.h_lead_a(),
    )
    items = r.json()["items"]
    assert [(i["operation"], i["trigger"]) for i in items] == [("delete", "archived")]
    r = await api.get("/staff/sync-jobs", params={"status": ["succeeded"]}, headers=world.h_admin())
    assert r.status_code == 200
    assert all(i["status"] == "succeeded" for i in r.json()["items"])


async def test_perimetre_institution(api: httpx.AsyncClient, world: World, seeded: dict):
    # Le responsable IIT ne voit pas le document ISB (liste vide, détail 404).
    r = await api.get(
        "/staff/sync-jobs", params={"document_id": str(seeded["isb_doc"])}, headers=world.h_lead_a()
    )
    assert r.json()["meta"]["total_items"] == 0
    r = await api.get(f"/staff/sync-jobs/{seeded['isb_job']}", headers=world.h_lead_a())
    assert r.status_code == 404
    assert r.json()["error"]["code"] == "NOT_FOUND"
    # Le responsable ISB et l'admin le voient.
    for h in (world.h_isb(), world.h_admin()):
        r = await api.get(f"/staff/sync-jobs/{seeded['isb_job']}", headers=h)
        assert r.status_code == 200, r.text
        assert r.json()["document_id"] == str(seeded["isb_doc"])


@pytest.mark.parametrize("role", ["direction", "interview_lead", "candidate"])
async def test_roles_non_autorises(api: httpx.AsyncClient, seeded: dict, role: str):
    h = headers(role, user=uuid.uuid4())
    for path in ("/staff/sync-jobs", f"/staff/sync-jobs/{seeded['isb_job']}"):
        r = await api.get(path, headers=h)
        assert r.status_code == 403, (role, r.text)
        assert r.json()["error"]["code"] == "FORBIDDEN"


async def test_anonyme_et_inconnu(api: httpx.AsyncClient, world: World):
    r = await api.get("/staff/sync-jobs")
    assert r.status_code == 401
    r = await api.get(f"/staff/sync-jobs/{uuid.uuid4()}", headers=world.h_admin())
    assert r.status_code == 404
    r = await api.get("/staff/sync-jobs", params={"page_size": 500}, headers=world.h_admin())
    assert r.status_code == 422


async def test_documents_communs_visibles_des_responsables(
    api: httpx.AsyncClient, world: World, db_session: AsyncSession
):
    """Document commun (`institution_id` NULL) : historique visible des responsables IIT et ISB,
    comme la lecture des documents (décision 3 du brief B)."""
    await ensure_active_model(db_session)
    docs = Docs(world=world, session=db_session)
    common = await docs.document()
    common.institution_id = None
    job = await record_change(
        db_session,
        document_version=await docs.version(common),
        change=DocumentChange.VERSION_ADDED,
        requested_by=None,
    )
    common_id, job_id = common.id, job.id
    await db_session.commit()
    for h in (world.h_lead_a(), world.h_isb(), world.h_admin()):
        r = await api.get("/staff/sync-jobs", params={"document_id": str(common_id)}, headers=h)
        assert r.json()["meta"]["total_items"] == 1, r.text
        r = await api.get(f"/staff/sync-jobs/{job_id}", headers=h)
        assert r.status_code == 200, r.text
        assert r.json()["document_id"] == str(common_id)
