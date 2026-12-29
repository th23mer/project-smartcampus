"""SA-55 : réponse avec sources, et réponse explicite sans passage fiable.

Le répondeur est remplacé par une doublure qui rend une réponse déjà fondée : on vérifie ici ce
que l'API expose (`grounding`, `citations`) et l'enregistrement de la question sans source.
"""

from __future__ import annotations

from collections.abc import Iterator

import pytest
from sqlalchemy import text

from app.agents.grounding import no_source_reply
from app.services import chat
from tests.api.e3_helpers import send, visitor_with_messages

pytestmark = pytest.mark.db

DOC_CARD = {
    "kind": "document",
    "title": "Guide d'admission · p. 2",
    "excerpt": "Pièces à fournir : relevés de notes, copie du baccalauréat.",
    "entity_type": "document_version",
}


class FixedResponder:
    """Doublure du répondeur : rend la réponse préparée par le test."""

    def __init__(self) -> None:
        self.next: chat.AssistantReply | None = None

    async def reply(self, session, caller, conversation, user_message, context, action=None):
        assert self.next is not None
        return self.next


@pytest.fixture
def responder() -> Iterator[FixedResponder]:
    fixed = FixedResponder()
    chat.set_chat_responder(fixed)
    yield fixed
    chat.set_chat_responder(None)


def no_source() -> chat.AssistantReply:
    out = no_source_reply()
    return chat.AssistantReply(
        text=out["text"],
        finish_reason=out["finish_reason"],
        grounding=out["grounding"],
        sources=out["sources"],
        route="agent",
        suggested_actions=out["suggested_actions"],
    )


async def test_reponse_sourcee_expose_grounding_et_citations(api, responder) -> None:
    responder.next = chat.AssistantReply(
        text="Il faut fournir vos relevés.", grounding="grounded", sources=[DOC_CARD]
    )
    _, conv = await visitor_with_messages(api, ())
    body = (await send(api, conv, "Quels papiers fournir ?")).json()
    message = body["assistant_message"]
    assert message["grounding"] == {"status": "grounded", "knowledge_gap_id": None}
    assert message["citations"] == [DOC_CARD]
    assert body["user_message"]["grounding"] is None
    # Relecture de l'historique : mêmes champs.
    [_, stored] = (await api.get(f"/conversations/{conv}/messages")).json()["items"]
    assert stored["grounding"] == message["grounding"] and stored["citations"] == [DOC_CARD]


async def test_aucun_passage_fiable_reponse_explicite_et_lacune(api, responder, db_conn) -> None:
    responder.next = no_source()
    _, conv = await visitor_with_messages(api, ())
    question = "Quelle est la date limite ? Mon mail : sami@example.com, tél 22 123 456"
    body = (await send(api, conv, question)).json()
    message = body["assistant_message"]
    assert message["grounding"]["status"] == "no_official_source"
    assert message["citations"] == []
    assert "aucun passage fiable" in message["text"]
    assert [a["type"] for a in message["suggested_actions"]] == ["contact_human"]

    row = (
        await db_conn.execute(
            text(
                "SELECT m.knowledge_gap_id, g.status, g.question_count, q.question_text,"
                " q.grounding, q.message_id = u.id AS linked_to_question"
                " FROM message m"
                " JOIN knowledge_gap g ON g.id = m.knowledge_gap_id"
                " JOIN knowledge_gap_question q ON q.knowledge_gap_id = g.id"
                " JOIN message u ON u.conversation_id = m.conversation_id AND u.role = 'user'"
                " WHERE m.id = :id"
            ),
            {"id": message["id"]},
        )
    ).one()
    assert str(row.knowledge_gap_id) == message["grounding"]["knowledge_gap_id"]
    assert row.status == "open" and row.question_count == 1
    assert row.grounding == "no_official_source" and row.linked_to_question
    # Données personnelles retirées avant stockage.
    assert "sami@example.com" not in row.question_text
    assert "22 123 456" not in row.question_text
    assert "[e-mail]" in row.question_text and "[téléphone]" in row.question_text


async def test_meme_question_meme_lacune(api, responder, db_conn) -> None:
    responder.next = no_source()
    _, conv = await visitor_with_messages(api, ())
    await send(api, conv, "Y a-t-il un internat ?")
    await send(api, conv, "y a-t-il un internat")
    gaps = (
        await db_conn.execute(
            text(
                "SELECT DISTINCT m.knowledge_gap_id FROM message m"
                " WHERE m.conversation_id = :c AND m.role = 'assistant'"
            ),
            {"c": conv},
        )
    ).all()
    assert len(gaps) == 1
    count = await db_conn.scalar(
        text("SELECT question_count FROM knowledge_gap WHERE id = :g"), {"g": gaps[0][0]}
    )
    assert count == 2


async def test_reponse_sans_fondement_sans_lacune(api, responder, db_conn) -> None:
    responder.next = chat.AssistantReply(text="Bonjour !", grounding="not_applicable")
    _, conv = await visitor_with_messages(api, ())
    body = (await send(api, conv, "Bonjour")).json()
    assert body["assistant_message"]["grounding"]["status"] == "not_applicable"
    gap = await db_conn.scalar(
        text("SELECT knowledge_gap_id FROM message WHERE id = :id"),
        {"id": body["assistant_message"]["id"]},
    )
    assert gap is None
