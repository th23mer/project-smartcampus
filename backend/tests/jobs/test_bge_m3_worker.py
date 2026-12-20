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
from app.rag.indexing import check_embedder, model_ref, prepare_chunks
from app.rag.vector_store import VectorKind, collection_name
from app.services.documents import changes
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


@pytest.mark.db
@pytest.mark.chroma
async def test_real_worker(worker_env: WorkerEnv, settings):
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
