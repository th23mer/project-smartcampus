"""SA-54 : les preuves proviennent uniquement des passages visibles dans le tour."""

import json
from types import SimpleNamespace

import httpx
import pytest

from app.agents import agent_loop
from app.agents.documentary import DocumentContext
from app.agents.tools_registry import ToolOutcome
from tests.agents.test_agent_graph import ScriptedChatLlm, make_ctx, text_msg, tool_msg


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
    text, cards, grounded = context.resolve(answer("c", "a"), [])
    assert grounded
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
    text, cards, grounded = context.resolve(raw, [])
    assert not grounded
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
    text, cards, _ = empty.resolve(answer("invente"), [])
    assert "ne permettent pas de confirmer" in text and not cards
    text, cards, _ = down.resolve(answer("invente"), [])
    assert "indisponible" in text and not cards
    assert DocumentContext.from_messages([{**error, "name": "get_fees"}]) is None


FEES_ANSWER = "Les frais sont de 1234 DT."
FEES = {
    "ok": True,
    "data": {
        "programme": "Licence en informatique",
        "academic_year": "2026-2027",
        "source": {"entity_type": "fee_schedule", "entity_id": "frais-1"},
    },
}
DOWN = {"ok": False, "code": "SERVICE_UNAVAILABLE"}
SEARCH = tool_msg("search_documents", {"question": "frais"})
GET_FEES = tool_msg("get_fees", {"programme_code": "X"}, "c2")


def found(*items):
    return {"ok": True, "data": {"results": list(items), "total": len(items)}}


@pytest.fixture
def ask(monkeypatch):
    """Tour complet agent ⇄ outils : résultats d'outils fixés, LLM scripté, sans base."""

    async def run(documents, *responses, llm=None):
        async def availability(*_args):
            return {}

        async def execute(name, _raw, _caller):
            result = documents if name == "search_documents" else FEES
            status = "succeeded" if result["ok"] else "failed"
            return ToolOutcome(
                name=name, status=status, result=result, error_code=result.get("code")
            )

        offered = [{"type": "function", "function": {"name": "get_fees", "parameters": {}}}]
        monkeypatch.setattr(agent_loop, "current_availability", availability)
        monkeypatch.setattr(agent_loop, "llm_tools", lambda _availability: offered)
        monkeypatch.setattr(agent_loop, "execute_tool", execute)
        llm = llm or ScriptedChatLlm(*responses)
        ctx = make_ctx(llm)
        runtime = SimpleNamespace(context=ctx)
        state = {"turn": {"text": "Combien coûte la licence ?"}, "agent_messages": []}
        nodes = {"agent": agent_loop.agent_node, "tools": agent_loop.tools_node}
        goto = "agent"
        async with ctx.http:
            while goto in nodes:
                command = await nodes[goto](state, runtime)
                state.update(command.update)
                goto = command.goto
        # Jamais de format imposé pendant que des outils sont proposés.
        assert all(("tools" in r) != ("response_format" in r) for r in llm.requests)
        return state["reply"], llm.requests

    return run


def kinds(reply):
    return [card["source"]["entity_type"] for card in reply["sources"]]


@pytest.mark.parametrize("documents", [found(), DOWN], ids=["vide", "indisponible"])
@pytest.mark.parametrize(
    "final",
    [json.dumps({"answer": FEES_ANSWER, "sufficient": True, "chunk_ids": []}), FEES_ANSWER],
    ids=["json", "texte"],
)
async def test_reponse_d_un_autre_outil_gardee(ask, documents, final):
    reply, requests = await ask(documents, SEARCH, GET_FEES, text_msg(final))
    assert reply["text"] == FEES_ANSWER
    assert reply["grounding"] == "grounded" and kinds(reply) == ["fee_schedule"]
    assert len(requests) == 3 and all(r["tools"] for r in requests)


async def test_reponse_mixte_document_et_frais(ask):
    reply, _ = await ask(found(passage("a")), SEARCH, GET_FEES, text_msg(answer("a")))
    assert reply["grounding"] == "grounded"
    assert kinds(reply) == ["document_version", "fee_schedule"]


async def test_reponse_insuffisante_avec_frais_non_presentee_comme_fondee(ask):
    final = text_msg(answer(sufficient=False))
    reply, _ = await ask(found(passage("a")), SEARCH, GET_FEES, final)
    assert reply["text"] == "Réponse du modèle"
    assert reply["grounding"] == "not_applicable" and kinds(reply) == ["fee_schedule"]


@pytest.mark.parametrize(
    "documents, expected",
    [(found(), "ne permettent pas de confirmer"), (DOWN, "indisponible")],
    ids=["vide", "indisponible"],
)
async def test_aucune_source_dans_le_tour(ask, documents, expected):
    reply, requests = await ask(documents, SEARCH, text_msg(FEES_ANSWER))
    assert expected in reply["text"] and reply["sources"] == []
    assert reply["grounding"] == "not_applicable"
    assert len(requests) == 2


async def test_reference_inventee_invalide_meme_avec_des_frais(ask):
    final = text_msg(answer("a", "invente"))
    reply, _ = await ask(found(passage("a")), SEARCH, GET_FEES, final)
    assert "ne permettent pas de confirmer" in reply["text"]
    assert reply["grounding"] == "not_applicable" and reply["sources"] == []


async def test_texte_libre_remis_en_forme_une_fois(ask):
    reply, requests = await ask(
        found(passage("a")), SEARCH, text_msg("Voir le guide."), text_msg(answer("a"))
    )
    assert reply["text"] == "Réponse du modèle" and reply["grounding"] == "grounded"
    assert kinds(reply) == ["document_version"]
    assert len(requests) == 3
    last = requests[-1]
    assert last["response_format"]["json_schema"]["name"] == "documentary_answer"
    assert last["messages"][-2] == {"role": "assistant", "content": "Voir le guide."}


@pytest.mark.parametrize("with_fees", [False, True])
@pytest.mark.parametrize("raw", ["Voir le guide.", '{"answer": "Voir le'], ids=["texte", "json"])
async def test_remise_en_forme_en_echec(ask, raw, with_fees):
    script = [SEARCH, *([GET_FEES] if with_fees else []), text_msg(raw)]

    class Broken(ScriptedChatLlm):
        def __call__(self, request):
            if "response_format" in json.loads(request.content):
                self.requests.append(json.loads(request.content))
                return httpx.Response(500)
            return super().__call__(request)

    reply, requests = await ask(found(passage("a")), llm=Broken(*script))
    assert sum("response_format" in r for r in requests) == 1
    assert "{" not in reply["text"] and reply["grounding"] == "not_applicable"
    if with_fees and "{" not in raw:
        assert reply["text"] == raw and kinds(reply) == ["fee_schedule"]
    else:
        assert "ne permettent pas de confirmer" in reply["text"] and reply["sources"] == []
