"""SA-53 : appel du registre et lecture réelle depuis une deuxième connexion PostgreSQL."""

import os
from pathlib import Path
from uuid import uuid4

import pytest
from sqlalchemy.ext.asyncio import create_async_engine

from app.agents.citations import collect_citations
from app.agents.tools_registry import CallerContext, execute_tool
from app.core.config import Settings
from app.models import EmbeddingModel, Institution
from app.services.documents.workflow import publish_version
from tests.integration.test_document_sync_flows import lead
from tests.jobs.test_bge_m3_worker import (
    PAGES,
    bge_worker,  # noqa: F401
    components,  # noqa: F401
    settings,  # noqa: F401
)
from tests.rag.test_extraction import _pdf

pytestmark = pytest.mark.db


@pytest.fixture
async def db_conn(empty_db):
    # Le lecteur RAG doit voir les publications validées. empty_db nettoie ensuite le module.
    engine = create_async_engine(empty_db)
    try:
        async with engine.connect() as conn:
            yield conn
    finally:
        await engine.dispose()


@pytest.mark.parametrize(
    "arguments",
    [
        {"institution": "XYZ"},
        {"institution": ""},
        {"n_results": 0},
        {"n_results": 11},
        {"question": " "},
        {"institution_id": str(uuid4())},
    ],
)
async def test_arguments_invalides(db_session, arguments):
    # Configuration présente (sinon l'outil est refusé avant la validation des arguments).
    config = Settings(
        app_env="test",
        rag_components="bge-m3",
        bge_m3_onnx_dir=Path("/modeles/bge-m3"),
        rag_reader_database_url="postgresql+asyncpg://lecteur@localhost/base",
        _env_file=None,
    )
    ctx = CallerContext(db_session, config, uuid4())
    outcome = await execute_tool("search_documents", {"question": "Admission", **arguments}, ctx)
    assert outcome.error_code == "INVALID_ARGUMENTS"
    assert outcome.result["details"][0]["field"] in arguments


@pytest.mark.parametrize(
    "overrides",
    [
        {
            "rag_components": "bge-m3",
            "bge_m3_onnx_dir": Path("/m"),
            "rag_reader_database_url": None,
        },
        {"rag_components": "bge-m3", "bge_m3_onnx_dir": None, "rag_reader_database_url": "x://y"},
        {
            "rag_components": "none",
            "bge_m3_onnx_dir": Path("/m"),
            "rag_reader_database_url": "x://y",
        },
    ],
)
async def test_configuration_absente(db_session, overrides):
    config = Settings(app_env="test", _env_file=None, **overrides)
    ctx = CallerContext(db_session, config, uuid4())
    result = await execute_tool("search_documents", {"question": "Admission"}, ctx)
    assert result.error_code == "TOOL_UNAVAILABLE"
    assert "search_documents" not in result.result["details"]["available_tools"]


async def test_l2_indisponible_meme_sans_passage(db_session, monkeypatch):
    def unexpected_load(directory):
        pytest.fail("La distance l2 doit bloquer la recherche avant le chargement du modèle")

    monkeypatch.setattr("app.tools.search_documents._load", unexpected_load)
    db_session.add(
        EmbeddingModel(name="test", revision="r1", dimension=2, distance="l2", is_active=True)
    )
    await db_session.flush()
    config = Settings(
        app_env="test",
        rag_components="bge-m3",
        bge_m3_onnx_dir=Path("/modeles/bge-m3"),
        rag_reader_database_url="postgresql+asyncpg://lecteur@localhost/base",
        _env_file=None,
    )
    ctx = CallerContext(db_session, config, uuid4())
    outcome = await execute_tool("search_documents", {"question": "Admission"}, ctx)
    assert outcome.error_code == "SERVICE_UNAVAILABLE"
    assert outcome.result["message"] == "Recherche documentaire indisponible."


@pytest.mark.chroma
async def test_recherche_reelle(bge_worker, settings, components):  # noqa: F811
    env = bge_worker
    url = os.getenv("TEST_RAG_READER_DATABASE_URL")
    if not url:
        pytest.skip("TEST_RAG_READER_DATABASE_URL absente")
    settings.rag_reader_database_url = url
    settings.chroma_url = settings.chroma_test_url
    settings.chroma_collection_prefix = env.store._prefix
    env.session.add(Institution(code="ISB", name_fr="ISB", city="Sfax", **env.world._published()))
    doc = await env.document()
    version, job = await env.version(doc, _pdf(*PAGES))
    report = await env.run(components=components, settings=settings)
    assert report.statuses()[job.id] == "succeeded"
    await env.session.refresh(version)
    await publish_version(env.session, lead(env), doc.id, version.id)
    await env.session.commit()
    await env.conn.commit()
    ctx = CallerContext(env.session, settings, uuid4())
    result = await execute_tool("search_documents", {"question": "Admission", "n_results": 1}, ctx)
    assert result.ok, result.result
    [item] = result.shown_result()["data"]["results"]
    assert 0.0 <= item["score"] <= 1.0
    assert item["chunk_id"] and item["document_version_id"] == str(version.id)
    assert item["content"] == "\n".join(PAGES)
    assert item["title"] == doc.title_fr
    assert (item["page_start"], item["page_end"]) == (1, 2)
    [card] = collect_citations(result.shown_result())
    assert card["kind"] == "document"
    assert card["source"]["entity_type"] == "document_version"
    assert card["source"]["entity_id"] == str(version.id)
    assert card["excerpt"] == item["content"]
    assert doc.title_fr in card["title"] and "1–2" in card["title"]
    other = await execute_tool(
        "search_documents", {"question": "Admission", "institution": "ISB"}, ctx
    )
    assert other.ok and other.result["data"]["results"] == []
    missing = await execute_tool(
        "search_documents", {"question": "Admission", "institution": "IIT"}, ctx
    )
    assert missing.error_code == "NOT_FOUND"
    # Une URL valide mais pointant sur le rôle applicatif doit aussi être refusée.
    settings.rag_reader_database_url = os.environ["TEST_DATABASE_URL"]
    refused = await execute_tool("search_documents", {"question": "Admission"}, ctx)
    assert refused.error_code == "SERVICE_UNAVAILABLE"
