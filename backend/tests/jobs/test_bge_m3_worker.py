"""SA-45 : configuration locale et passe réelle sur les services de test uniquement."""

import os
from unittest.mock import AsyncMock
from uuid import uuid4

import pytest
from sqlalchemy import select

from app.core.config import Settings
from app.models import DocumentChunk, EmbeddingModel
from app.rag.bge_m3 import BgeM3Embedder
from app.rag.components import build_components, indexing_wait_reason
from app.rag.extraction import PDF
from app.rag.indexing import check_embedder, model_ref, prepare_chunks, search_text
from app.rag.vector_store import VectorKind, collection_name
from app.services.documents import changes
from app.services.documents.workflow import publish_version
from tests.integration.test_document_sync_flows import lead
from tests.jobs.helpers import WorkerEnv
from tests.rag.test_extraction import _pdf

REVISION = "5617a9f61b028005a4858fdac845db406aefb181"
PAGES = ("Guide des admissions", "Fournir une copie du diplome.")


@pytest.fixture
def settings(monkeypatch):
    config = Settings(app_env="test", rag_components="bge-m3", _env_file=None)
    monkeypatch.setattr(changes, "get_settings", lambda: config)
    return config


@pytest.fixture
def components(settings):
    if not os.getenv("BGE_M3_ONNX_DIR"):
        pytest.skip("Poids locaux BGE_M3_ONNX_DIR absents")
    return build_components(settings)


def test_modes(settings):
    assert Settings.model_fields["rag_components"].default == "none"
    assert build_components(Settings(rag_components="none")) is None
    settings.bge_m3_onnx_dir = None
    with pytest.raises(ValueError, match="BGE_M3_ONNX_DIR"):
        build_components(settings)
    key = changes.build_dedup_key(
        document_version_id=uuid4(), operation="upsert", embedding_model_id=None
    )
    assert key.endswith(f":chunker-v1-512-bge-m3-{REVISION}")


def _model():
    return EmbeddingModel(
        name="BAAI/bge-m3",
        revision=REVISION,
        dimension=1024,
        max_input_tokens=8192,
        distance="cosine",
        is_active=True,
    )


async def test_active_model(settings):
    session = AsyncMock()
    model = _model()
    session.scalar.return_value = model
    assert await indexing_wait_reason(session, settings) is None
    for field, wrong in (("name", "autre"), ("revision", "autre"), ("dimension", 768)):
        model = _model()
        setattr(model, field, wrong)
        session.scalar.return_value = model
        assert await indexing_wait_reason(session, settings)
    assert collection_name("sa45", VectorKind.CHUNK, model_ref(_model())) == (
        f"sa45__chunks__BAAI-bge-m3__{REVISION}"
    )


def test_real_pdf(components):
    check_embedder(components.embedder, _model())
    prepared = prepare_chunks(
        _pdf(*PAGES),
        PDF,
        extractor=components.extractor,
        chunker=components.chunker,
        embedder=components.embedder,
    )
    assert prepared.chunker_version == BgeM3Embedder.chunker_version
    (chunk,) = prepared.chunks
    assert chunk.content == "\n".join(PAGES)
    assert (chunk.page_start, chunk.page_end) == (1, 2)
    assert (chunk.char_start, chunk.char_end) == (0, len(chunk.content))
    assert chunk.token_count == components.embedder.count_tokens(chunk.content) <= 512
    (vector,) = prepared.embeddings
    assert len(vector) == 1024


@pytest.fixture
async def bge_worker(worker_env: WorkerEnv, settings):
    if not os.getenv("BGE_M3_ONNX_DIR"):
        pytest.skip("Poids locaux BGE_M3_ONNX_DIR absents")
    env = worker_env
    # Transaction db-test annulée en fin de test, préfixe Chroma propre à la fixture.
    env.model.is_active = False
    await env.session.flush()
    env.model = _model()
    env.session.add(env.model)
    await env.session.flush()
    assert await indexing_wait_reason(env.session, settings) is None
    return env


@pytest.mark.db
@pytest.mark.chroma
async def test_real_worker(bge_worker: WorkerEnv, settings):
    env = bge_worker
    version, job = await env.version(await env.document(), _pdf(*PAGES))
    expected = BgeM3Embedder.chunker_version
    assert job.dedup_key.endswith(f":{env.model.id}:{expected}")
    assert (await env.sync(job.id)).chunker_version == expected
    report = await env.run(components=None, settings=settings)
    assert report.statuses() == {job.id: "succeeded"}
    assert (await env.job(job.id)).status == "succeeded"
    assert await env.index_status(version.id) == "indexed"
    assert await env.chunk_count(version.id) == 1
    row = await env.session.scalar(
        select(DocumentChunk).where(DocumentChunk.document_version_id == version.id)
    )
    assert row.metadata_["chunker_version"] == expected
    assert row.embedding_model_id == env.model.id
    assert (row.page_start, row.page_end) == (1, 2)
    assert (row.char_start, row.char_end) == (0, len("\n".join(PAGES)))
    assert row.content == "\n".join(PAGES)
    name = collection_name(env.store._prefix, VectorKind.CHUNK, model_ref(env.model))
    collection = await env.store._client.get_collection(name, embedding_function=None)
    assert await collection.count() == 1
    result = await collection.get(ids=[str(row.id)], include=["embeddings"])
    assert result["ids"] == [str(row.id)]
    assert len(result["embeddings"][0]) == 1024


@pytest.mark.db
@pytest.mark.chroma
async def test_recherche_admission_bge_m3(bge_worker: WorkerEnv, settings, components):
    env = bge_worker
    horaires = await env.document()
    horaires.title_fr = "Horaires des cours"
    admission = await env.document()
    admission.title_fr = "Dossier d'admission"
    texte = "Le dossier de candidature doit contenir une copie du bac et un passeport."
    v_horaires, job_h = await env.version(
        horaires, _pdf("Horaires des cours du soir : 18 h - 20 h.")
    )
    v_admission, job_a = await env.version(admission, _pdf(texte))
    report = await env.run(components=components, settings=settings)
    assert report.statuses() == {job_h.id: "succeeded", job_a.id: "succeeded"}
    for version in (v_horaires, v_admission):
        await env.session.refresh(version)
        assert version.index_status == "indexed"
        assert await env.chunk_count(version.id) == 1
        await publish_version(env.session, lead(env), version.document_id, version.id)
        await env.session.refresh(version)
        assert version.publication_status == "published"

    passages = await search_text(
        env.session,
        env.store,
        components.embedder,
        "Quels papiers dois-je fournir pour m'inscrire ?",
        institution_id=env.world.iit,
        n_results=2,
    )
    for rang, passage in enumerate(passages, 1):
        print(
            rang, passage.title_fr, passage.distance, passage.chunk_id, passage.document_version_id
        )
    premier, second = passages
    assert premier.distance < second.distance
    assert second.document_version_id == v_horaires.id
    assert premier.document_id == admission.id
    assert premier.document_version_id == v_admission.id
    assert premier.chunk_id == await env.session.scalar(
        select(DocumentChunk.id).where(DocumentChunk.document_version_id == v_admission.id)
    )
    assert premier.institution_id == env.world.iit
    assert premier.title_fr == admission.title_fr
    assert premier.content == texte
    assert (premier.version_number, premier.page_start, premier.page_end) == (1, 1, 1)
