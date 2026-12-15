"""SA-50 : routes de relance `POST /staff/sync-jobs/{job_id}/retry` et
`POST /staff/sync-jobs/documents/{document_id}/retry` (rôles, périmètre, 202 / 409)."""

from __future__ import annotations

import uuid

import httpx
import pytest
from sqlalchemy import func, select, update
from sqlalchemy.ext.asyncio import AsyncSession

from app.models.jobs import Job, SyncJob
from app.services.documents.changes import DocumentChange, record_change
from tests.api.conftest import World, headers
from tests.services.test_document_changes import Docs, ensure_active_model

pytestmark = pytest.mark.db


@pytest.fixture
async def seeded(world: World, db_session: AsyncSession) -> dict:
    """Un job `failed` sur un document IIT, un job `failed` sur un document ISB, un job actif."""
    await ensure_active_model(db_session)
    docs = Docs(world=world, session=db_session)
    iit_doc, isb_doc = await docs.document(world.iit), await docs.document(world.isb)
    v_iit, v_isb, v_ok = (
        await docs.version(iit_doc, 1),
        await docs.version(isb_doc, 1),
        await docs.version(iit_doc, 2),
    )
    out: dict = {"iit_doc": iit_doc.id, "isb_doc": isb_doc.id, "v_iit": v_iit.id}
    for key, v in (("iit_job", v_iit), ("isb_job", v_isb), ("active_job", v_ok)):
        job = await record_change(
            db_session, document_version=v, change=DocumentChange.VERSION_ADDED, requested_by=None
        )
        out[key] = job.id
    await db_session.execute(
        update(Job)
        .where(Job.id.in_([out["iit_job"], out["isb_job"]]))
        .values(status="failed", attempts=5, last_error="Chroma injoignable (fictif)")
    )
    await db_session.commit()
    return out


async def jobs_of_version(session: AsyncSession, version_id: uuid.UUID) -> int:
    return await session.scalar(
        select(func.count()).select_from(SyncJob).where(SyncJob.document_version_id == version_id)
    )


async def test_relance_202_puis_409(
    api: httpx.AsyncClient, world: World, seeded: dict, db_session: AsyncSession
):
    r = await api.post(f"/staff/sync-jobs/{seeded['iit_job']}/retry", headers=world.h_lead_a())
    assert r.status_code == 202, r.text
    body = r.json()
    assert body["id"] != str(seeded["iit_job"])
    assert (body["status"], body["operation"], body["trigger"]) == (
        "queued",
        "upsert",
        "manual_retry",
    )
    assert body["requested_by"] == str(world.lead_a)
    assert body["document_version_id"] == str(seeded["v_iit"])

    # Deuxième relance du même job : refusée, aucun job de plus.
    r = await api.post(f"/staff/sync-jobs/{seeded['iit_job']}/retry", headers=world.h_admin())
    assert r.status_code == 409, r.text
    err = r.json()["error"]
    assert err["code"] == "INVALID_STATUS_TRANSITION"
    assert err["details"] == {"reason": "already_retried", "retry_job_id": body["id"]}
    assert await jobs_of_version(db_session, seeded["v_iit"]) == 2

    # L'historique montre l'ancien job toujours en échec et le nouveau en file.
    r = await api.get(
        "/staff/sync-jobs",
        params={"document_version_id": str(seeded["v_iit"])},
        headers=world.h_lead_a(),
    )
    assert sorted(i["status"] for i in r.json()["items"]) == ["failed", "queued"]


async def test_job_actif_409(api: httpx.AsyncClient, world: World, seeded: dict):
    r = await api.post(f"/staff/sync-jobs/{seeded['active_job']}/retry", headers=world.h_admin())
    assert r.status_code == 409
    assert r.json()["error"]["details"] == {
        "reason": "not_retryable_status",
        "current_status": "queued",
    }


async def test_perimetre_404(api: httpx.AsyncClient, world: World, seeded: dict):
    r = await api.post(f"/staff/sync-jobs/{seeded['isb_job']}/retry", headers=world.h_lead_a())
    assert r.status_code == 404
    assert r.json()["error"]["code"] == "NOT_FOUND"
    r = await api.post(f"/staff/sync-jobs/{seeded['isb_job']}/retry", headers=world.h_isb())
    assert r.status_code == 202, r.text
    r = await api.post(f"/staff/sync-jobs/{uuid.uuid4()}/retry", headers=world.h_admin())
    assert r.status_code == 404


@pytest.mark.parametrize("role", ["direction", "interview_lead", "candidate"])
async def test_roles_non_autorises(api: httpx.AsyncClient, seeded: dict, role: str):
    h = headers(role, user=uuid.uuid4())
    for path in (
        f"/staff/sync-jobs/{seeded['iit_job']}/retry",
        f"/staff/sync-jobs/documents/{seeded['iit_doc']}/retry",
    ):
        r = await api.post(path, headers=h)
        assert r.status_code == 403, (role, r.text)
    r = await api.post(f"/staff/sync-jobs/{seeded['iit_job']}/retry")
    assert r.status_code == 401


async def test_relance_groupee_d_un_document(api: httpx.AsyncClient, world: World, seeded: dict):
    path = f"/staff/sync-jobs/documents/{seeded['iit_doc']}/retry"
    r = await api.post(path, headers=world.h_lead_a())
    assert r.status_code == 202, r.text
    body = r.json()
    assert body["document_id"] == str(seeded["iit_doc"])
    assert [i["document_version_id"] for i in body["retried"]] == [str(seeded["v_iit"])]
    assert body["skipped"] == []
    # Rejouée : plus rien à relancer.
    r = await api.post(path, headers=world.h_lead_a())
    assert r.json()["retried"] == []
    # Document hors périmètre : 404.
    r = await api.post(
        f"/staff/sync-jobs/documents/{seeded['isb_doc']}/retry", headers=world.h_lead_a()
    )
    assert r.status_code == 404


async def test_meme_cle_d_idempotence_rejoue_la_reponse(
    api_raw: httpx.AsyncClient, world: World, seeded: dict
):
    h = {**world.h_admin(), "Idempotency-Key": str(uuid.uuid4())}
    first = await api_raw.post(f"/staff/sync-jobs/{seeded['iit_job']}/retry", headers=h)
    again = await api_raw.post(f"/staff/sync-jobs/{seeded['iit_job']}/retry", headers=h)
    assert first.status_code == again.status_code == 202
    assert again.json()["id"] == first.json()["id"]
    assert again.headers.get("Idempotent-Replayed") == "true"


async def test_relance_d_un_document_commun_par_un_responsable(
    api: httpx.AsyncClient, world: World, db_session: AsyncSession
):
    """Document commun (`institution_id` NULL) : un responsable (IIT ou ISB) relance ses échecs,
    comme il lit le document (décision 3 du brief B)."""
    await ensure_active_model(db_session)
    docs = Docs(world=world, session=db_session)
    common = await docs.document()
    common.institution_id = None
    v1, v2 = await docs.version(common, 1), await docs.version(common, 2)
    ids = {}
    for key, v in (("j1", v1), ("j2", v2)):
        job = await record_change(
            db_session, document_version=v, change=DocumentChange.VERSION_ADDED, requested_by=None
        )
        ids[key] = job.id
    await db_session.execute(
        update(Job).where(Job.id.in_(ids.values())).values(status="failed", attempts=5)
    )
    common_id, v2_id = common.id, v2.id
    await db_session.commit()

    r = await api.post(f"/staff/sync-jobs/{ids['j1']}/retry", headers=world.h_isb())
    assert r.status_code == 202, r.text
    r = await api.post(f"/staff/sync-jobs/documents/{common_id}/retry", headers=world.h_lead_a())
    assert r.status_code == 202, r.text
    assert [i["document_version_id"] for i in r.json()["retried"]] == [str(v2_id)]
