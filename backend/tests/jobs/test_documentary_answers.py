"""SA-54 : deux conversations indépendantes sur le même passage officiel de test."""

import json
import os
from uuid import uuid4

import pytest
from sqlalchemy import select

from app.models import DocumentChunk
from app.services.documents.workflow import publish_version
from tests.agents.test_agent_graph import ScriptedChatLlm, make_ctx, text_msg, tool_msg, turn
from tests.integration.test_document_sync_flows import lead
from tests.jobs.test_bge_m3_worker import bge_worker, components, settings  # noqa: F401
from tests.jobs.test_search_documents import db_conn  # noqa: F401
from tests.rag.test_extraction import _pdf

PASSAGE = "Le dossier de candidature doit contenir une copie du bac et un passeport."


@pytest.mark.db
@pytest.mark.chroma
async def test_reponses_documentaires(bge_worker, settings, components, subtests):  # noqa: F811
    reader = os.getenv("TEST_RAG_READER_DATABASE_URL")
    if not reader:
        pytest.skip("TEST_RAG_READER_DATABASE_URL absente")
    env = bge_worker
    doc = await env.document()
    doc.title_fr = "Dossier d'admission"
    version, job = await env.version(doc, _pdf(PASSAGE))
    report = await env.run(components=components, settings=settings)
    assert report.statuses()[job.id] == "succeeded"
    await env.session.refresh(version)
    await publish_version(env.session, lead(env), doc.id, version.id)
    chunk_id = await env.session.scalar(
        select(DocumentChunk.id).where(DocumentChunk.document_version_id == version.id)
    )
    assert chunk_id is not None
    await env.session.commit()
    await env.conn.commit()

    async def ask(question: str, answer: str, sufficient: bool, ids: list[str]):
        llm = ScriptedChatLlm(
            tool_msg("search_documents", {"question": question, "n_results": 1}),
            text_msg(json.dumps({"answer": answer, "sufficient": sufficient, "chunk_ids": ids})),
        )
        ctx = make_ctx(
            llm,
            session=env.session,
            rag_components="bge-m3",
            bge_m3_onnx_dir=settings.bge_m3_onnx_dir,
            rag_reader_database_url=reader,
            chroma_url=settings.chroma_test_url,
            chroma_collection_prefix=env.store._prefix,
        )
        async with ctx.http:
            result = await turn(ctx, question)
        assert result.route == "agent"
        first, second = llm.requests
        assert "response_format" not in first
        assert "response_format" not in second and second["tools"]
        assert "chunk_ids" in second["messages"][0]["content"]
        assert first["messages"][-1] == {"role": "user", "content": question}
        sent = second["messages"][-1]
        assert (sent["role"], sent["name"], sent["tool_call_id"]) == (
            "tool",
            "search_documents",
            "c1",
        )
        [item] = json.loads(sent["content"])["data"]["results"]
        assert item["content"] == PASSAGE
        assert item["chunk_id"] == str(chunk_id)
        assert item["source"]["entity_type"] == "document_version"
        assert item["source"]["entity_id"] == str(version.id)
        assert item["source"]["version"] == version.version_number
        return result.reply, item["source"]

    with subtests.test("Pièces présentes dans le passage"):
        pieces, source = await ask(
            "Quelles pièces faut-il fournir pour le dossier de candidature ?",
            "Il faut fournir une copie du bac et un passeport.",
            True,
            [str(chunk_id)],
        )
        assert pieces["text"] == "Il faut fournir une copie du bac et un passeport."
        assert pieces["grounding"] == "grounded"
        [card] = pieces["sources"]
        assert card["kind"] == "document" and card["source"] == source
        assert doc.title_fr in card["title"] and "p. 1" in card["title"]
        assert card["excerpt"] == PASSAGE

    with subtests.test("Date limite absente du passage"):
        deadline, _ = await ask(
            "Quelle est la date limite pour déposer le dossier de candidature ?",
            "Le passage ne précise pas la date limite de dépôt du dossier.",
            False,
            [],
        )
        assert (
            deadline["text"]
            == "Les documents consultés ne permettent pas de confirmer cette information."
        )
        assert deadline["grounding"] == "not_applicable"
        assert deadline["sources"] == []

    with subtests.test("Une référence inventée invalide aussi une sélection mixte"):
        invalid, _ = await ask(
            "Quand déposer le dossier ?",
            "La date limite est le 15 juin.",
            True,
            [str(chunk_id), str(uuid4())],
        )
        assert "15 juin" not in invalid["text"]
        assert invalid["grounding"] == "not_applicable"
        assert invalid["sources"] == []
