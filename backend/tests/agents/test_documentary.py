"""SA-54 : les preuves proviennent uniquement des passages visibles dans le tour."""

import json

import pytest

from app.agents.documentary import DocumentContext
from app.agents.tools_registry import ToolOutcome


def passage(key: str, content: str = "Guide"):
    return {
        "chunk_id": key,
        "content": content,
        "source": {"entity_type": "document_version", "entity_id": f"version-{key}"},
    }


def message(*items):
    outcome = ToolOutcome(
        name="search_documents",
        status="succeeded",
        result={"ok": True, "data": {"results": list(items), "total": len(items)}},
    )
    return {"role": "tool", "name": outcome.name, "content": outcome.for_llm()}


def answer(*keys, sufficient=True):
    return json.dumps({"answer": "Réponse du modèle", "sufficient": sufficient, "chunk_ids": keys})


def test_uniquement_les_passages_cites_des_appels_du_tour():
    context = DocumentContext.from_messages(
        [message(passage("a"), passage("b")), message(passage("c"))]
    )
    text, cards = context.resolve(answer("c", "a"))
    assert text == "Réponse du modèle"
    assert [card["source"]["entity_id"] for card in cards] == ["version-c", "version-a"]


@pytest.mark.parametrize(
    "raw",
    [
        answer("masque"),
        answer("historique"),
        answer(),
        answer("a", sufficient=False),
        "Réponse libre",
        '{"answer":"oui","sufficient":"false","chunk_ids":["a"]}',
    ],
)
def test_abstention_si_preuve_absente_ou_contrat_invalide(raw):
    sent = message(passage("a"), passage("masque", "x" * 7000))
    assert "masque" not in sent["content"]
    context = DocumentContext.from_messages(
        [{"role": "assistant", "content": json.dumps(passage("historique"))}, sent]
    )
    text, cards = context.resolve(raw)
    assert "ne permettent pas de confirmer" in text
    assert cards == []


def test_recherche_vide_et_indisponibilite_sont_distinctes():
    empty = DocumentContext.from_messages([message()])
    error = {
        "role": "tool",
        "name": "search_documents",
        "content": json.dumps({"ok": False, "code": "SERVICE_UNAVAILABLE"}),
    }
    down = DocumentContext.from_messages([error])
    text, cards = empty.resolve(answer("invente"))
    assert "ne permettent pas de confirmer" in text and not cards
    text, cards = down.resolve(answer("invente"))
    assert "indisponible" in text and not cards
    assert DocumentContext.from_messages([{**error, "name": "get_fees"}]) is None
