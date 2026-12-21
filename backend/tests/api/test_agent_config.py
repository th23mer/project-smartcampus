"""SA-67 : configuration des outils de l'agent par l'admin plateforme (PostgreSQL réel).

Le LLM est la seule doublure (scripté, `tests/agents/test_agent_graph.py`).
"""

from __future__ import annotations

import json
from pathlib import Path

import httpx
import pytest
from sqlalchemy import text
from sqlalchemy.exc import DBAPIError
from sqlalchemy.ext.asyncio import AsyncSession

from app.agents import tool_admin
from app.agents.tools_registry import REGISTRY, execute_tool
from app.core.errors import AppError
from app.core.security import CurrentUser, Role
from app.schemas.agent_config import AgentConfigUpdate
from tests.agents.test_agent_graph import (
    ScriptedChatLlm,
    confirmed,
    make_ctx,
    text_msg,
    tool_msg,
    turn,
)
from tests.api.conftest import World, headers
from tests.api.test_preregistrations import put_profile
from tests.conftest import make_settings

pytestmark = pytest.mark.db

URL = "/admin/agent-tools"

#: Recherche documentaire configurée (BGE-M3 + lecteur RAG) ; aucun modèle chargé ici.
RAG_CONFIGURED = {
    "rag_components": "bge-m3",
    "bge_m3_onnx_dir": Path("/modeles/bge-m3"),
    "rag_reader_database_url": "postgresql+asyncpg://smartcampus_rag_reader@localhost/base",
}


async def overview(api: httpx.AsyncClient, world: World) -> dict:
    r = await api.get(URL, headers=world.h_admin())
    assert r.status_code == 200, r.text
    return r.json()


async def switch(
    api: httpx.AsyncClient, world: World, name: str, enabled: bool, *, kind: str = "tools"
) -> httpx.Response:
    """Lit l'ETag courant puis change l'interrupteur."""
    items = (await overview(api, world))[kind]
    etag = next(i["etag"] for i in items if i["name"] == name)
    return await api.patch(
        f"/admin/agent-{kind}/{name}",
        json={"is_enabled": enabled, "reason": "Vérification en cours"},
        headers=world.h_admin() | {"If-Match": etag},
    )


async def test_liste_du_registre(api: httpx.AsyncClient, world: World) -> None:
    body = await overview(api, world)
    assert {t["name"] for t in body["tools"]} == set(REGISTRY)
    assert all(t["is_enabled"] for t in body["tools"])
    # Réglages de test : RAG_COMPONENTS=none, la recherche documentaire n'est pas configurée.
    effective = {t["name"] for t in body["tools"] if t["is_effective"]}
    assert effective == set(REGISTRY) - {"search_documents"}
    assert all(t["updated_at"] is None for t in body["tools"])
    sources = {s["name"]: s for s in body["sources"]}
    assert sources["catalogue"]["is_available"] and "get_fees" in sources["catalogue"]["tools"]
    assert sources["official_documents"]["is_available"] is False
    assert sources["official_documents"]["tools"] == ["search_documents"]


async def test_admin_plateforme_seulement(api: httpx.AsyncClient, world: World) -> None:
    interview = headers("interview_lead", user=world.lead_a)
    for h in (world.h_lead_a(), world.h_direction(), world.h_candidate(), interview):
        for r in (
            await api.get(URL, headers=h),
            await api.get(f"{URL}/history", headers=h),
            await api.patch(f"{URL}/get_fees", json={"is_enabled": False}, headers=h),
            await api.patch(
                "/admin/agent-sources/catalogue", json={"is_enabled": False}, headers=h
            ),
        ):
            assert r.status_code == 403, r.text
    assert (await api.get(URL)).status_code == 401


async def test_concurrence_et_journal(api: httpx.AsyncClient, world: World) -> None:
    h = world.h_admin()
    body = {"is_enabled": False, "reason": "Tarifs en révision"}
    assert (await api.patch(f"{URL}/get_fees", json=body, headers=h)).status_code == 428
    etag = next(t["etag"] for t in (await overview(api, world))["tools"] if t["name"] == "get_fees")
    r = await api.patch(f"{URL}/get_fees", json=body, headers=h | {"If-Match": etag})
    assert r.status_code == 200, r.text
    assert r.json()["is_enabled"] is False and r.json()["is_effective"] is False
    assert r.json()["updated_by"] == str(world.admin)
    assert r.headers["ETag"] == r.json()["etag"] != etag
    # Deuxième admin resté sur l'ancien état : refusé, rien n'est écrit.
    stale = await api.patch(
        f"{URL}/get_fees", json={"is_enabled": True}, headers=h | {"If-Match": etag}
    )
    assert stale.status_code == 412
    # Même valeur : sans effet, aucune ligne au journal.
    same = await switch(api, world, "get_fees", False)
    assert same.status_code == 200 and same.json()["etag"] == r.json()["etag"]
    assert (await switch(api, world, "get_fees", True)).json()["is_effective"] is True

    page = (await api.get(f"{URL}/history", headers=h)).json()
    assert [(i["version"], i["was_enabled"], i["is_enabled"]) for i in page["items"]] == [
        (2, False, True),
        (1, True, False),
    ]
    assert page["items"][1]["reason"] == "Tarifs en révision"
    assert page["items"][1]["changed_by"] == str(world.admin)


async def test_journal_append_only(
    api: httpx.AsyncClient, world: World, db_session: AsyncSession
) -> None:
    assert (await switch(api, world, "get_fees", False)).status_code == 200
    for sql in (
        "UPDATE agent_tool_config_history SET reason = 'x'",
        "DELETE FROM agent_tool_config_history",
    ):
        with pytest.raises(DBAPIError, match=r"permission denied|droit refusé"):
            async with db_session.begin_nested():
                await db_session.execute(text(sql))


async def test_noms_inconnus_et_source_indisponible(api: httpx.AsyncClient, world: World) -> None:
    h = world.h_admin() | {"If-Match": "*"}
    for url, reason, status in (
        (f"{URL}/drop_database", "unknown_tool", 404),
        ("/admin/agent-sources/internet", "unknown_source", 404),
        # Sans BGE-M3 ni lecteur RAG, la source des documents n'est pas disponible.
        ("/admin/agent-sources/official_documents", "source_unavailable", 409),
    ):
        r = await api.patch(url, json={"is_enabled": True}, headers=h)
        assert r.status_code == status, r.text
        assert r.json()["error"]["details"]["reason"] == reason


async def test_effet_au_message_suivant(
    api: httpx.AsyncClient, world: World, db_session: AsyncSession
) -> None:
    """Outil désactivé : absent de la liste du LLM, et refusé s'il est demandé quand même."""

    def shown(llm: ScriptedChatLlm) -> set[str]:
        return {t["function"]["name"] for t in llm.requests[0].get("tools", [])}

    first = ScriptedChatLlm(text_msg("ok"))
    await turn(make_ctx(first, session=db_session), "Quels sont les frais ?")
    assert "get_fees" in shown(first)

    assert (await switch(api, world, "get_fees", False)).status_code == 200
    second = ScriptedChatLlm(tool_msg("get_fees", {}), text_msg("Je ne peux pas vérifier."))
    ctx = make_ctx(second, session=db_session)
    await turn(ctx, "Quels sont les frais ?")
    assert "get_fees" not in shown(second) and "search_catalogue" in shown(second)
    refusal = json.loads(second.requests[1]["messages"][-1]["content"])
    assert refusal["code"] == "TOOL_DISABLED"
    assert "get_fees" not in refusal["details"]["available_tools"]
    assert ("guardrail", "refused") in [(s.step_type, s.status) for s in ctx.steps]

    assert (await switch(api, world, "get_fees", True)).status_code == 200
    third = ScriptedChatLlm(text_msg("ok"))
    await turn(make_ctx(third, session=db_session), "Quels sont les frais ?")
    assert "get_fees" in shown(third)


ORIENTATION_ARGS = {
    "domain_keywords": ["informatique"],
    "goal": "Un métier",
    "academic_year": "2026-2027",
}


@pytest.mark.parametrize(
    "name", ["search_catalogue", "get_admission_conditions", "check_eligibility"]
)
async def test_outil_coupe_coupe_aussi_l_orientation(
    api: httpx.AsyncClient, world: World, db_session: AsyncSession, name: str
) -> None:
    assert (await switch(api, world, name, False)).status_code == 200
    tools = {t["name"]: t for t in (await overview(api, world))["tools"]}
    orientation = tools["recommend_orientation"]
    assert orientation["is_enabled"] and not orientation["is_effective"]
    assert tools["get_fees"]["is_effective"]
    user = CurrentUser(id=world.candidate, roles=frozenset({Role.CANDIDATE}))
    llm = ScriptedChatLlm(text_msg("ok"))
    ctx = make_ctx(llm, session=db_session, user=user)
    await turn(ctx, "Quelle formation me conseillez-vous ?")
    shown = {t["function"]["name"] for t in llm.requests[0]["tools"]}
    assert "get_fees" in shown and not shown & {name, "recommend_orientation"}
    out = await execute_tool("recommend_orientation", ORIENTATION_ARGS, ctx.caller)
    assert out.error_code == "TOOL_DISABLED"


async def test_tarifs_coupes_orientation_sans_montant(
    api: httpx.AsyncClient, world: World, db_session: AsyncSession
) -> None:
    await world.condition("2026-2027")
    fee = await world.fee("2026-2027")
    await world.commit()
    await put_profile(api, world.h_candidate(), interests=["informatique"], goals="Un métier")
    assert (await switch(api, world, "get_fees", False)).status_code == 200
    user = CurrentUser(id=world.candidate, roles=frozenset({Role.CANDIDATE}))
    ctx = make_ctx(session=db_session, user=user).caller
    out = await execute_tool("recommend_orientation", ORIENTATION_ARGS, ctx)
    [item] = out.result["data"]["recommendations"]
    assert item["fees"] == [] and "désactivée" in item["fees_notice"]
    sent = out.for_llm()
    assert "6800" not in sent and str(fee.id) not in sent and "Tarif officiel non" not in sent
    # L'API du candidat n'est pas l'agent : elle garde les tarifs.
    r = await api.get(
        "/orientation/recommendations",
        params={"academic_year": "2026-2027"},
        headers=world.h_candidate(),
    )
    assert r.json()["recommendations"][0]["fees"]["published"] is True


async def test_source_desactivee_coupe_tous_ses_outils(
    api: httpx.AsyncClient, world: World, db_session: AsyncSession
) -> None:
    r = await switch(api, world, "catalogue", False, kind="sources")
    assert r.status_code == 200, r.text
    tools = {t["name"]: t for t in (await overview(api, world))["tools"]}
    assert tools["get_fees"]["is_enabled"] and not tools["get_fees"]["is_effective"]
    assert tools["create_preregistration"]["is_effective"]
    llm = ScriptedChatLlm(text_msg("Je ne peux pas vérifier."))
    await turn(make_ctx(llm, session=db_session), "Quels sont les frais ?")
    assert "tools" not in llm.requests[0]


async def test_recherche_documentaire_non_configuree(db_session: AsyncSession) -> None:
    """RAG_COMPONENTS=none (défaut) : l'outil n'est ni proposé ni exécutable."""
    llm = ScriptedChatLlm(text_msg("Je ne peux pas vérifier."))
    await turn(make_ctx(llm, session=db_session), "Que dit le règlement des examens ?")
    offered = [t["function"]["name"] for t in llm.requests[0]["tools"]]
    assert "search_documents" not in offered and "get_fees" in offered
    ctx = make_ctx(session=db_session).caller
    out = await execute_tool("search_documents", {"question": "Examens"}, ctx)
    assert out.error_code == "TOOL_UNAVAILABLE" and out.status == "refused"


async def test_recherche_documentaire_configuree(world: World, db_session: AsyncSession) -> None:
    """BGE-M3 et lecteur RAG configurés : source disponible, outil proposé au LLM, et
    l'interrupteur de l'admin le coupe comme les autres."""
    settings = make_settings(**RAG_CONFIGURED)
    body = await tool_admin.overview(db_session, settings)
    sources = {s.name: s for s in body.sources}
    assert sources["official_documents"].is_available
    tools = {t.name: t for t in body.tools}
    assert tools["search_documents"].is_effective
    llm = ScriptedChatLlm(text_msg("Je cherche."))
    await turn(
        make_ctx(llm, session=db_session, **RAG_CONFIGURED), "Que dit le règlement des examens ?"
    )
    assert "search_documents" in [t["function"]["name"] for t in llm.requests[0]["tools"]]

    admin = CurrentUser(id=world.admin, roles=frozenset({Role.PLATFORM_ADMIN}))
    off = AgentConfigUpdate(is_enabled=False, reason="Vérification en cours")
    source = await tool_admin.update_source(
        db_session, admin, "official_documents", off, "*", settings
    )
    assert source.is_enabled is False and source.is_available
    ctx = make_ctx(session=db_session, **RAG_CONFIGURED).caller
    out = await execute_tool("search_documents", {"question": "Examens"}, ctx)
    assert out.error_code == "TOOL_DISABLED"
    # Même source, serveur non configuré : 409 (rien à activer).
    with pytest.raises(AppError) as exc:
        await tool_admin.update_source(
            db_session, admin, "official_documents", off, "*", make_settings()
        )
    assert exc.value.details == {"reason": "source_unavailable"}


async def test_outil_d_ecriture_desactive(
    api: httpx.AsyncClient, world: World, db_session: AsyncSession
) -> None:
    """Le scénario de préinscription l'annonce avant de poser une question."""
    assert (await switch(api, world, "create_preregistration", False)).status_code == 200
    user = CurrentUser(id=world.candidate, roles=frozenset({Role.CANDIDATE}))
    ctx = make_ctx(session=db_session, user=user)
    outcome = await execute_tool(
        "create_preregistration", {}, ctx.caller, confirmation=confirmed({}), confirmed_values={}
    )
    assert outcome.error_code == "TOOL_DISABLED"
    result = await turn(ctx, "Je veux m'inscrire")
    assert "désactivée" in result.reply["text"]
    assert [a["type"] for a in result.reply["suggested_actions"]] == ["contact_human"]
