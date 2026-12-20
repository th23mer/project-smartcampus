"""Commande `scripts/activate_embedding_model.py` : activation de BGE-M3 sur la vraie base de test.

Seul l'embedder est une doublure : il porte l'identité de BGE-M3 et calcule des vecteurs de test.
La plupart des tests s'annulent avec leur transaction ; ceux qui valident vraiment des lignes
(concurrence, ligne de commande, verrou) les effacent à la fin.
"""

from __future__ import annotations

import asyncio
import uuid
from collections.abc import Iterator
from datetime import UTC, date, datetime
from types import SimpleNamespace

import httpx
import psycopg
import pytest
from sqlalchemy import func, select, update
from sqlalchemy.ext.asyncio import AsyncSession, async_sessionmaker, create_async_engine
from sqlalchemy.pool import NullPool

from app.core.config import Settings
from app.models import DocumentChunk, DocumentVersion, EmbeddingModel, Job, SyncJob
from app.rag import components as rag_components
from app.rag.bge_m3 import BgeM3Embedder
from app.rag.components import WAITING_FOR_ACTIVE_MODEL, RagComponents
from app.rag.indexing import citable_version_ids, search_text
from app.services.documents.changes import (
    ACTIVE_JOB_STATUSES,
    DocumentChange,
    build_dedup_key,
    record_change,
)
from scripts import activate_embedding_model as script
from scripts.activate_embedding_model import (
    ActivationRefusedError,
    activate_bge_m3,
    read_state,
)
from tests.conftest import db_test_env, plain_url, run_python
from tests.jobs.helpers import WorkerEnv, guide_text
from tests.rag.doubles import double_components

pytestmark = [pytest.mark.db, pytest.mark.chroma]

SCRIPT = "scripts/activate_embedding_model.py"


def bge_double() -> RagComponents:
    """Composants de test portant l'identité de BGE-M3 (nom, révision, dimension, capacité)."""
    out = double_components(BgeM3Embedder.dimension)
    out.embedder.model_name = BgeM3Embedder.model_name
    out.embedder.model_revision = BgeM3Embedder.model_revision
    out.embedder.max_input_tokens = BgeM3Embedder.max_input_tokens
    return out


async def no_active_model(env: WorkerEnv) -> None:
    await env.session.execute(update(EmbeddingModel).values(is_active=False))
    await env.session.commit()


async def active_models(session: AsyncSession) -> list[tuple]:
    rows = await session.execute(
        select(
            EmbeddingModel.name,
            EmbeddingModel.revision,
            EmbeddingModel.dimension,
            EmbeddingModel.max_input_tokens,
            EmbeddingModel.distance,
        ).where(EmbeddingModel.is_active)
    )
    return [tuple(r) for r in rows]


async def active_upserts(session: AsyncSession, version_id: uuid.UUID) -> list[tuple[Job, SyncJob]]:
    rows = await session.execute(
        select(Job, SyncJob)
        .join(SyncJob, SyncJob.job_id == Job.id)
        .where(
            SyncJob.document_version_id == version_id,
            SyncJob.operation == "upsert",
            Job.status.in_(ACTIVE_JOB_STATUSES),
        )
        .execution_options(populate_existing=True)
    )
    return [tuple(r) for r in rows]


async def published(env: WorkerEnv, marker: str) -> DocumentVersion:
    """Version indexée avec le modèle actif du test, puis publiée."""
    version, _ = await env.version(await env.document(), guide_text(marker))
    await env.run()
    await env.session.refresh(version)
    assert version.index_status == "indexed"
    version.publication_status = "published"
    version.valid_from = date(2026, 1, 1)
    version.published_by = env.world.lead_a
    version.published_at = datetime(2026, 1, 1, tzinfo=UTC)
    await env.session.commit()
    return version


async def snapshot(session: AsyncSession) -> tuple:
    """Modèles, jobs et versions, pour vérifier que rien n'a bougé."""
    models = await session.execute(
        select(EmbeddingModel.id, EmbeddingModel.is_active).order_by(EmbeddingModel.id)
    )
    jobs = await session.execute(select(Job.id, Job.status, Job.dedup_key).order_by(Job.id))
    versions = await session.execute(
        select(
            DocumentVersion.id, DocumentVersion.index_status, DocumentVersion.indexed_model_id
        ).order_by(DocumentVersion.id)
    )
    return models.all(), jobs.all(), versions.all()


EXPECTED_MODEL = (
    BgeM3Embedder.model_name,
    BgeM3Embedder.model_revision,
    BgeM3Embedder.dimension,
    BgeM3Embedder.max_input_tokens,
    "cosine",
)


# --- Première activation -------------------------------------------------------------------------


async def test_premiere_activation_le_job_en_attente_part_et_l_api_n_attend_plus(
    worker_env: WorkerEnv, api: httpx.AsyncClient, monkeypatch: pytest.MonkeyPatch
):
    env = worker_env
    config = Settings(app_env="test", rag_components="bge-m3", _env_file=None)
    monkeypatch.setattr(rag_components, "get_settings", lambda: config)
    await no_active_model(env)
    version, job = await env.version(await env.document(), guide_text("ATTENTE"))

    async def waiting_reason() -> str | None:
        r = await api.get(f"/staff/sync-jobs/{job.id}", headers=env.world.h_lead_a())
        assert r.status_code == 200, r.text
        assert r.json()["status"] == "queued"
        return r.json()["waiting_reason"]

    assert await waiting_reason() == WAITING_FOR_ACTIVE_MODEL
    assert (await env.run(components=bge_double())).upsert_paused == WAITING_FOR_ACTIVE_MODEL

    report = await activate_bge_m3(env.session)
    await env.session.commit()
    assert (report.created, report.activated, report.replaced) == (True, True, None)
    # Le job sans modèle n'est ni modifié ni doublé.
    assert (report.jobs_redirected, report.jobs_closed, report.versions_requeued) == (0, 0, 0)
    assert await active_models(env.session) == [EXPECTED_MODEL]
    assert await waiting_reason() is None
    state = await read_state(env.session)
    assert (state.indexed, state.waiting, state.reindexing, state.failed) == (0, 1, 0, 0)

    assert (await env.run(components=bge_double())).statuses() == {job.id: "succeeded"}
    assert await env.index_status(version.id) == "indexed"
    assert (await read_state(env.session)).indexed == 1


async def test_relance_ne_change_rien(worker_env: WorkerEnv):
    env = worker_env
    await no_active_model(env)
    await env.version(await env.document(), guide_text("RELANCE"))
    await activate_bge_m3(env.session)
    await env.session.commit()
    before = await snapshot(env.session)
    again = await activate_bge_m3(env.session)
    assert again == script.ActivationReport()
    assert await snapshot(env.session) == before


async def test_ligne_inactive_identique_reutilisee(worker_env: WorkerEnv):
    env = worker_env
    await activate_bge_m3(env.session, replace=True)
    await no_active_model(env)
    report = await activate_bge_m3(env.session)
    assert (report.created, report.activated) == (False, True)
    assert await active_models(env.session) == [EXPECTED_MODEL]


@pytest.mark.parametrize(
    ("column", "value"), [("dimension", 768), ("max_input_tokens", None), ("distance", "l2")]
)
async def test_caracteristiques_differentes_refusees(worker_env: WorkerEnv, column: str, value):
    env = worker_env
    await no_active_model(env)
    values = {
        "dimension": BgeM3Embedder.dimension,
        "max_input_tokens": BgeM3Embedder.max_input_tokens,
        "distance": "cosine",
        column: value,
    }
    env.session.add(
        EmbeddingModel(
            name=BgeM3Embedder.model_name, revision=BgeM3Embedder.model_revision, **values
        )
    )
    await env.session.commit()
    before = await snapshot(env.session)
    with pytest.raises(ActivationRefusedError, match=column):
        await activate_bge_m3(env.session, replace=True)
    assert await snapshot(env.session) == before
    assert await active_models(env.session) == []


# --- Un autre modèle est actif --------------------------------------------------------------------


async def test_autre_modele_actif_refuse_sans_option(worker_env: WorkerEnv):
    env = worker_env
    await published(env, "REFUS")
    before = await snapshot(env.session)
    with pytest.raises(ActivationRefusedError) as exc:
        await activate_bge_m3(env.session)
    message = str(exc.value)
    assert env.model.name in message and "--replace" in message
    assert "1 version(s) à réindexer, dont 1 publiée(s)" in message
    assert await snapshot(env.session) == before


async def test_remplacement_reindexe_une_fois_et_ne_cite_jamais_l_ancien_modele(
    worker_env: WorkerEnv,
):
    env = worker_env
    version = await published(env, "REMPLACEMENT")
    old_embedder, new = env.components.embedder, bge_double()
    question = "calendrier du guide REMPLACEMENT"
    assert await search_text(env.session, env.store, old_embedder, question)

    report = await activate_bge_m3(env.session, replace=True)
    await env.session.commit()
    assert report.replaced == f"{env.model.name}@{env.model.revision}"
    assert (report.versions_to_reindex, report.published_to_reindex) == (1, 1)
    assert report.versions_requeued == 1
    assert await active_models(env.session) == [EXPECTED_MODEL]
    ((job, sync),) = await active_upserts(env.session, version.id)
    assert (sync.trigger, job.status) == ("model_changed", "queued")
    state = await read_state(env.session)
    assert (state.indexed, state.waiting, state.reindexing) == (0, 1, 1)

    # Avant la réindexation : plus rien n'est citable, avec l'un ou l'autre embedder.
    assert await citable_version_ids(env.session) == []
    assert await search_text(env.session, env.store, old_embedder, question) == []
    assert await search_text(env.session, env.store, new.embedder, question) == []
    # Relance avant le passage du worker : pas de second job.
    assert await activate_bge_m3(env.session) == script.ActivationReport()
    assert len(await active_upserts(env.session, version.id)) == 1

    assert (await env.run(components=new)).statuses() == {job.id: "succeeded"}
    bge_id = await env.session.scalar(select(EmbeddingModel.id).where(EmbeddingModel.is_active))
    passages = await search_text(env.session, env.store, new.embedder, question, n_results=50)
    assert passages
    cited = await env.session.scalars(
        select(DocumentChunk.embedding_model_id)
        .where(DocumentChunk.id.in_([p.chunk_id for p in passages]))
        .distinct()
    )
    assert cited.all() == [bge_id]
    assert await env.session.scalar(
        select(DocumentVersion.publication_status).where(DocumentVersion.id == version.id)
    ) == ("published")


async def test_remplacement_redirige_les_jobs_de_l_ancien_modele_sans_doublon(
    worker_env: WorkerEnv,
):
    env = worker_env
    # a : job pour l'ancien modèle ; b : le même, plus un job déposé sans modèle.
    version_a, job_a = await env.version(await env.document(), guide_text("A"))
    version_b, job_b = await env.version(await env.document(), guide_text("B"))
    await no_active_model(env)
    job_b_free = await env.change(version_b, DocumentChange.VERSION_ADDED)
    assert job_b_free.id != job_b.id
    await env.session.execute(
        update(EmbeddingModel).where(EmbeddingModel.id == env.model.id).values(is_active=True)
    )
    # c : échec définitif, qui attend une relance manuelle.
    version_c, job_c = await env.version(await env.document(), guide_text("C"))
    await env.session.execute(update(Job).where(Job.id == job_c.id).values(status="failed"))
    version_c.index_status = "failed"
    await env.session.commit()

    report = await activate_bge_m3(env.session, replace=True)
    await env.session.commit()
    assert (report.jobs_redirected, report.jobs_closed, report.versions_requeued) == (1, 1, 0)
    bge_id = await env.session.scalar(select(EmbeddingModel.id).where(EmbeddingModel.is_active))
    ((redirected, sync),) = await active_upserts(env.session, version_a.id)
    assert (redirected.id, sync.embedding_model_id) == (job_a.id, bge_id)
    assert redirected.dedup_key == build_dedup_key(
        document_version_id=version_a.id, operation="upsert", embedding_model_id=bge_id
    )
    assert [j.id for j, _ in await active_upserts(env.session, version_b.id)] == [job_b_free.id]
    closed = await env.job(job_b.id)
    assert (closed.status, closed.result["reason"]) == ("skipped", "model_inactive")
    # Un changement identique enregistré ensuite retrouve le job redirigé.
    same = await record_change(
        env.session,
        document_version=version_a,
        change=DocumentChange.VERSION_ADDED,
        requested_by=None,
    )
    assert same.id == job_a.id
    state = await read_state(env.session)
    assert (state.waiting, state.failed) == (2, 1)

    outcome = (await env.run(components=bge_double())).statuses()
    assert outcome == {job_a.id: "succeeded", job_b_free.id: "succeeded"}
    assert await env.index_status(version_c.id) == "failed"


async def test_version_restee_sans_job_reparee_et_archivee_ignoree(worker_env: WorkerEnv):
    env = worker_env
    orphan, _ = await env.version(await env.document(), guide_text("SEULE"), change=None)
    archived, _ = await env.version(await env.document(), guide_text("ARCHIVE"), change=None)
    archived.publication_status = "archived"
    await env.session.commit()
    report = await activate_bge_m3(env.session, replace=True)
    assert report.versions_requeued == 1
    assert len(await active_upserts(env.session, orphan.id)) == 1
    assert await active_upserts(env.session, archived.id) == []


async def test_indexation_en_cours_refusee(worker_env: WorkerEnv):
    env = worker_env
    _, job = await env.version(await env.document(), guide_text("COURS"))
    await env.session.execute(update(Job).where(Job.id == job.id).values(status="running"))
    await env.session.commit()
    before = await snapshot(env.session)
    with pytest.raises(ActivationRefusedError, match="en cours"):
        await activate_bge_m3(env.session, replace=True)
    assert await snapshot(env.session) == before


# --- Lignes vraiment validées : concurrence, ligne de commande, verrou ----------------------------


@pytest.fixture
def committed_db(api_migrated: str) -> Iterator[str]:
    """db-test sans aucun modèle ; ceux que le test valide sont effacés à la fin."""
    owner = plain_url(db_test_env("TEST_MIGRATION_DATABASE_URL"))
    with psycopg.connect(owner, autocommit=True) as db:
        assert db.execute("SELECT count(*) FROM embedding_model").fetchone() == (0,)
        try:
            yield api_migrated
        finally:
            db.execute("DELETE FROM embedding_model")


def rows(url: str) -> list[tuple]:
    with psycopg.connect(plain_url(url)) as db:
        return db.execute("SELECT name, revision, is_active FROM embedding_model").fetchall()


ACTIVE_ROW = (BgeM3Embedder.model_name, BgeM3Embedder.model_revision, True)


async def test_deux_activations_simultanees(committed_db: str):
    engine = create_async_engine(committed_db, poolclass=NullPool)

    async def attempt() -> script.ActivationReport:
        async with AsyncSession(engine) as session:
            report = await activate_bge_m3(session)
            await asyncio.sleep(0.2)  # garde le verrou : l'autre activation attend
            await session.commit()
            return report

    try:
        reports = await asyncio.gather(attempt(), attempt())
    finally:
        await engine.dispose()
    assert sorted(r.created for r in reports) == [False, True]
    assert sorted(r.activated for r in reports) == [False, True]
    assert rows(committed_db) == [ACTIVE_ROW]


def test_ligne_de_commande(committed_db: str):
    dry = run_python([SCRIPT, "--dry-run"], DATABASE_URL=committed_db)
    assert dry.returncode == 0, dry.stderr
    assert "rien n'est écrit" in dry.stdout and "ligne créée" in dry.stdout
    assert rows(committed_db) == []

    first = run_python([SCRIPT], DATABASE_URL=committed_db)
    assert first.returncode == 0, first.stderr
    assert "Modèle activé" in first.stdout and "RAG_COMPONENTS" in first.stdout
    password = plain_url(committed_db).split("@")[0].rsplit(":", 1)[1]
    assert password not in first.stdout
    assert rows(committed_db) == [ACTIVE_ROW]

    again = run_python([SCRIPT], DATABASE_URL=committed_db)
    assert again.returncode == 0 and "Modèle déjà actif" in again.stdout
    assert rows(committed_db) == [ACTIVE_ROW]


def test_ligne_de_commande_refus(committed_db: str):
    with psycopg.connect(plain_url(committed_db), autocommit=True) as db:
        db.execute(
            "INSERT INTO embedding_model (name, revision, dimension, is_active)"
            " VALUES ('autre-modele', 'v1', 8, true)"
        )
    refused = run_python([SCRIPT], DATABASE_URL=committed_db)
    assert refused.returncode == 1
    assert "autre-modele@v1" in refused.stderr and "Traceback" not in refused.stderr
    assert rows(committed_db) == [("autre-modele", "v1", True)]


async def test_base_occupee_refus_clair(committed_db: str, monkeypatch: pytest.MonkeyPatch):
    engine = create_async_engine(committed_db, poolclass=NullPool)
    settings = SimpleNamespace(database_url=committed_db, rag_components="none")
    monkeypatch.setattr(script, "get_settings", lambda: settings)
    monkeypatch.setattr(script, "get_sessionmaker", lambda: async_sessionmaker(engine))
    monkeypatch.setattr(script, "MODEL_LOCK_TIMEOUT", "200ms")
    try:
        async with AsyncSession(engine) as reader:
            # Requête de l'application qui a lu le modèle actif et n'a pas fini.
            await reader.scalar(select(func.count()).select_from(EmbeddingModel))
            with pytest.raises(ActivationRefusedError, match="occupée"):
                await script.run(replace=False, dry_run=False)
    finally:
        await engine.dispose()
    assert rows(committed_db) == []
