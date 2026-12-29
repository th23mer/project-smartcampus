"""SA-55 : seuil de fiabilité et fondement branchés dans la boucle de l'agent.

Doublures : le LLM (scripté) et les passages trouvés par `search_documents` (ni BGE-M3 ni Chroma
ici) ; ils passent par le vrai `build_results` (scores compris). Le contrôle de la réponse
(SA-54), le registre, le catalogue, le graphe, l'API et l'enregistrement des lacunes sont réels,
sur PostgreSQL.
"""

from __future__ import annotations

import json
from dataclasses import replace
from typing import Any

import httpx
import pytest
from langgraph.checkpoint.memory import MemorySaver
from sqlalchemy import text

from app.agents import tools_registry
from app.core.errors import AppError, ErrorCode
from app.rag.indexing import CitablePassage
from app.services import chat
from app.tools.search_documents import FEES_NOTICE, build_results
from tests.agents.test_agent_graph import (
    SEARCH,
    ScriptedChatLlm,
    make_ctx,
    text_msg,
    tool_msg,
    turn,
)
from tests.agents.test_search_documents_fees import passage
from tests.api.e3_helpers import send, visitor_with_messages
from tests.conftest import make_settings

pytestmark = pytest.mark.db

DOCS = "search_documents"
INVENTED = "Il y a un internat de 200 places."


def found(content: str, score: float) -> CitablePassage:
    return replace(passage(content), distance=1 - score)


@pytest.fixture
def documents(monkeypatch) -> dict[str, list[CitablePassage] | AppError]:
    """Passages (ou panne) rendus par la recherche, selon la question posée par le LLM."""
    answers: dict[str, list[CitablePassage] | AppError] = {}

    async def run(ctx, params) -> dict[str, Any]:
        answer = answers[params.question]
        if isinstance(answer, AppError):
            raise answer
        data = build_results(answer, {}, params.n_results)
        return {"ok": True, "data": data}

    tool = replace(tools_registry.REGISTRY[DOCS], run=run, is_configured=None)
    monkeypatch.setitem(tools_registry.REGISTRY, DOCS, tool)
    return answers


def ask(question: str, call_id: str = "c1") -> dict[str, Any]:
    return tool_msg(DOCS, {"question": question}, call_id)


def final(text: str, *cited: CitablePassage, sufficient: bool = True) -> dict[str, Any]:
    """Réponse finale au format documentaire (SA-54)."""
    ids = [str(p.chunk_id) for p in cited]
    return text_msg(json.dumps({"answer": text, "sufficient": sufficient, "chunk_ids": ids}))


def sent_to_llm(llm: ScriptedChatLlm, request: int = -1) -> dict[str, Any]:
    return json.loads(llm.requests[request]["messages"][-1]["content"])["data"]


async def test_seuls_les_passages_fiables_sont_transmis_et_cites(db_session, documents) -> None:
    good = found("Copie du bac.", 0.7)
    documents["pièces"] = [good, found("Hors sujet.", 0.3)]
    llm = ScriptedChatLlm(ask("pièces"), final("Une copie du bac.", good))
    ctx = make_ctx(llm, session=db_session)
    reply = (await turn(ctx, "Quels papiers ?")).reply
    assert [r["content"] for r in sent_to_llm(llm)["results"]] == ["Copie du bac."]
    assert reply["text"] == "Une copie du bac." and reply["grounding"] == "grounded"
    assert [c["excerpt"] for c in reply["sources"]] == ["Copie du bac."]
    [step] = [s for s in ctx.steps if s.tool_name == DOCS]
    assert (
        step.result_summary == "1 passage(s) fiable(s) sur 2 (meilleur score : 0.70, seuil : 0.50)"
    )
    assert "Hors sujet" not in json.dumps(step.result, ensure_ascii=False)


async def test_rien_de_fiable_reponse_fixe(db_session, documents) -> None:
    documents["internat"] = [found("Hors sujet.", 0.3)]
    llm = ScriptedChatLlm(ask("internat"), text_msg(INVENTED))
    ctx = make_ctx(llm, session=db_session)
    result = await turn(ctx, "Y a-t-il un internat ?")
    assert sent_to_llm(llm)["results"] == []
    assert result.route == "agent" and result.reply["grounding"] == "no_official_source"
    assert "aucun passage fiable" in result.reply["text"] and INVENTED not in result.reply["text"]
    assert result.reply["sources"] == []
    assert [a["type"] for a in result.reply["suggested_actions"]] == ["contact_human"]
    assert ctx.steps[-1].error_code == "NO_OFFICIAL_SOURCE"


@pytest.mark.parametrize("order", [("vide", "bon"), ("bon", "vide")])
async def test_une_recherche_fiable_sur_deux_suffit(db_session, documents, order) -> None:
    good = found("Règle utile.", 0.8)
    documents.update(vide=[found("Hors sujet.", 0.2)], bon=[good])
    llm = ScriptedChatLlm(ask(order[0]), ask(order[1], "c2"), final("Réponse.", good))
    reply = (await turn(make_ctx(llm, session=db_session), "question")).reply
    assert reply["grounding"] == "grounded" and reply["text"] == "Réponse."
    assert [c["excerpt"] for c in reply["sources"]] == ["Règle utile."]


async def test_deux_recherches_dans_un_meme_message(db_session, documents) -> None:
    documents.update(a=[found("Hors sujet.", 0.2)], b=[])
    both = ask("a")
    both["tool_calls"] += ask("b", "c2")["tool_calls"]
    llm = ScriptedChatLlm(both, text_msg(INVENTED))
    reply = (await turn(make_ctx(llm, session=db_session), "question")).reply
    assert reply["grounding"] == "no_official_source"


@pytest.mark.parametrize(
    ("sufficient", "expected"), [(True, "grounded"), (False, "partial")], ids=["oui", "non"]
)
async def test_autre_source_officielle(world, db_session, documents, sufficient, expected) -> None:
    documents["stage"] = []
    llm = ScriptedChatLlm(
        ask("stage"),
        tool_msg(SEARCH, {"query": world.programme_code}, "c2"),
        final("Voici.", sufficient=sufficient),
    )
    reply = (await turn(make_ctx(llm, session=db_session), "question")).reply
    assert reply["grounding"] == expected and reply["text"] == "Voici."
    assert {c["kind"] for c in reply["sources"]} == {"catalogue"}


async def test_passage_fiable_juge_insuffisant(db_session, documents) -> None:
    """Le seuil est passé mais le LLM ne trouve pas la réponse : abstention de SA-54, inchangée."""
    documents["date"] = [found("Pièces du dossier.", 0.7)]
    llm = ScriptedChatLlm(ask("date"), final("Pas de date.", sufficient=False))
    reply = (await turn(make_ctx(llm, session=db_session), "Quelle date ?")).reply
    assert "ne permettent pas de confirmer" in reply["text"]
    assert reply["grounding"] == "not_applicable" and reply["sources"] == []


@pytest.mark.parametrize("message", [text_msg, final], ids=["texte", "json"])
async def test_montant_ecarte_garde_la_note_get_fees(db_session, documents, message) -> None:
    documents["frais"] = [found("Frais d'inscription : 450 DT.", 0.9)]
    llm = ScriptedChatLlm(ask("frais"), message("Pour quelle formation ?"))
    reply = (await turn(make_ctx(llm, session=db_session), "Combien ?")).reply
    data = sent_to_llm(llm)
    assert data["notice"] == FEES_NOTICE.format(count=1) and "withheld_score" not in data
    assert "450" not in json.dumps(data)
    assert reply["grounding"] == "not_applicable" and reply["text"] == "Pour quelle formation ?"


async def test_recherche_en_panne_n_est_pas_une_absence_de_source(db_session, documents) -> None:
    documents["x"] = AppError(ErrorCode.SERVICE_UNAVAILABLE, message="Recherche indisponible.")
    llm = ScriptedChatLlm(ask("x"), text_msg(INVENTED))
    reply = (await turn(make_ctx(llm, session=db_session), "question")).reply
    assert reply["grounding"] == "not_applicable"
    assert "momentanément indisponible" in reply["text"]


@pytest.mark.parametrize("message", [text_msg, final], ids=["texte", "json"])
async def test_question_au_candidat_gardee(world, db_session, documents, message) -> None:
    documents["orientation"] = []
    llm = ScriptedChatLlm(
        ask("orientation"),
        tool_msg("recommend_orientation", {}, "c2"),
        message("Quel est ton bac ?"),
    )
    reply = (await turn(make_ctx(llm, session=db_session), "Que choisir ?")).reply
    assert reply["text"] == "Quel est ton bac ?" and reply["grounding"] == "not_applicable"


async def test_reference_inventee_jamais_gardee_comme_question(world, db_session, documents):
    documents["orientation"] = []
    llm = ScriptedChatLlm(
        ask("orientation"),
        tool_msg("recommend_orientation", {}, "c2"),
        final(INVENTED, found("Passage jamais transmis.", 0.9)),
    )
    reply = (await turn(make_ctx(llm, session=db_session), "Que choisir ?")).reply
    assert INVENTED not in reply["text"] and reply["sources"] == []


async def test_reference_inventee_malgre_une_autre_source(world, db_session, documents) -> None:
    documents["stage"] = []
    llm = ScriptedChatLlm(
        ask("stage"),
        tool_msg(SEARCH, {"query": world.programme_code}, "c2"),
        final(INVENTED, found("Passage jamais transmis.", 0.9)),
    )
    reply = (await turn(make_ctx(llm, session=db_session), "question")).reply
    assert "ne permettent pas de confirmer" in reply["text"]
    assert reply["grounding"] == "not_applicable" and reply["sources"] == []


async def test_bilan_remis_a_zero_au_tour_suivant(db_session, documents) -> None:
    documents["internat"] = []
    llm = ScriptedChatLlm(ask("internat"), text_msg(INVENTED), text_msg("De rien."))
    saver, ctx = MemorySaver(), make_ctx(llm, session=db_session)
    assert (await turn(ctx, "internat ?", saver, "t")).reply["grounding"] == "no_official_source"
    second = (await turn(ctx, "merci", saver, "t")).reply
    assert second["text"] == "De rien." and second["grounding"] == "not_applicable"


async def test_api_de_bout_en_bout_lacune_enregistree(api, db_conn, documents, monkeypatch) -> None:
    """Graphe réel derrière l'API : la contrainte `knowledge_gap` de la base est respectée."""
    documents["internat"] = [found("Hors sujet.", 0.3)]
    llm = ScriptedChatLlm(ask("internat"), text_msg(INVENTED))
    transport = httpx.MockTransport(llm)
    monkeypatch.setattr(chat, "AsyncClient", lambda: httpx.AsyncClient(transport=transport))
    settings = make_settings(llm_base_url="https://llm.test/v1", llm_model="doublure-llm")
    chat.set_chat_responder(chat.GraphResponder(settings, MemorySaver()))
    try:
        _, conv = await visitor_with_messages(api, ())
        r = await send(api, conv, "Y a-t-il un internat ?")
    finally:
        chat.set_chat_responder(None)
    assert r.status_code == 200, r.text
    message = r.json()["assistant_message"]
    assert message["grounding"]["status"] == "no_official_source" and message["route"] == "agent"
    row = (
        await db_conn.execute(
            text(
                "SELECT q.question_text, q.grounding FROM message m"
                " JOIN knowledge_gap_question q ON q.knowledge_gap_id = m.knowledge_gap_id"
                " WHERE m.id = :id"
            ),
            {"id": message["id"]},
        )
    ).one()
    assert tuple(row) == ("Y a-t-il un internat ?", "no_official_source")
