"""Cartes sources de l'agent (F1) et nettoyage du raisonnement du modèle (repris de SA-62)."""

from __future__ import annotations

import httpx
import pytest

from app.agents.citations import (
    MAX_CITATIONS,
    collect_citations,
    final_citations,
    merge_citations,
)
from app.agents.llm import chat_with_tools, generate_reply
from app.core.errors import AppError, ErrorCode
from tests.conftest import make_settings


def ref(entity_type: str, entity_id: str, **extra) -> dict:
    return {"entity_type": entity_type, "entity_id": entity_id, **extra}


def test_carte_document_avec_section() -> None:
    passage = {
        "title": "Guide des admissions",
        "content": "Pièces à fournir",
        "page_start": 3,
        "page_end": 3,
        "section_path": "Candidature > Dossier",
        "source": ref("document_version", "v1", version=1),
    }
    [card] = collect_citations({"data": {"results": [passage]}})
    assert card["title"] == "Guide des admissions · p. 3 · Candidature > Dossier"
    assert card["excerpt"] == passage["content"]
    assert card["source"]["version"] == 1


def test_cartes_relevees_dans_source_et_sources() -> None:
    result = {
        "ok": True,
        "data": {
            "results": [
                {"name": "Licence Info", "institution": "iit", "source": ref("programme", "p1")}
            ],
            "conditions": [
                {"label": "Bac maths", "source": ref("admission_condition", "c1", version=2)}
            ],
            "recommendations": [
                {
                    "programme": "Licence Info",
                    "sources": [ref("programme", "p1"), ref("bridge", "b")],
                }
            ],
            "sans_identifiant": {"source": {"entity_type": "programme"}},
        },
    }
    cards = collect_citations(result)
    assert [(c["title"], c["institution"], c["excerpt"]) for c in cards] == [
        ("Fiche formation : Licence Info", "iit", None),
        ("Conditions d'admission", None, "Bac maths"),
        ("Passerelle officielle", None, None),
    ]
    assert cards[0]["source"]["version"] is None and cards[1]["source"]["version"] == 2


def test_fusion_ordre_numerotation_et_plafond() -> None:
    general = collect_citations([{"source": ref("programme", f"p{i}")} for i in range(20)])
    fees = collect_citations({"source": ref("fee_schedule", "f1", version=1)})
    merged = merge_citations(merge_citations(general, fees), fees)
    assert len(merged) == 21
    cards = final_citations(merged)
    assert len(cards) == MAX_CITATIONS
    assert (cards[0]["id"], cards[0]["title"]) == ("S1", "Grille des frais")
    assert cards[-1]["id"] == f"S{MAX_CITATIONS}"


def test_titre_precise_annee_categorie_et_formation() -> None:
    fees = {
        "data": {
            "fee_schedules": [
                {
                    "academic_year": "2026-2027",
                    "student_category": "foreign",
                    "source": ref("fee_schedule", "f1"),
                }
            ],
            "conditions": [
                {"academic_year": "2026-2027", "source": ref("admission_condition", "c1")}
            ],
        }
    }
    assert [c["title"] for c in collect_citations(fees)] == [
        "Grille des frais : 2026-2027, étudiants étrangers",
        "Conditions d'admission : 2026-2027",
    ]
    # Formation et année portées par l'élément parent (recommandation).
    advice = {
        "academic_year": "2026-2027",
        "recommendations": [
            {
                "programme": "Licence Info",
                "fees": [{"student_category": "tunisian", "source": ref("fee_schedule", "f2")}],
            }
        ],
    }
    [card] = collect_citations(advice)
    assert card["title"] == "Grille des frais : Licence Info, 2026-2027, étudiants tunisiens"


def _client(content: str) -> httpx.AsyncClient:
    body = {"choices": [{"message": {"content": content}, "finish_reason": "stop"}]}
    return httpx.AsyncClient(
        transport=httpx.MockTransport(lambda r: httpx.Response(200, json=body))
    )


SETTINGS = make_settings(llm_base_url="https://llm.test/v1", llm_model="doublure-llm")
TURNS = [{"role": "user", "content": "Bonjour"}]


@pytest.mark.parametrize(
    ("raw", "shown"),
    [
        ("<think>je réfléchis\nencore</think>\n\nBonjour !", "Bonjour !"),
        ("<think>\n\n</think>\n\nBonjour !", "Bonjour !"),
        ("je réfléchis</think>Bonjour !", "Bonjour !"),
        ("  Bonjour !\n", "Bonjour !"),
        ("La balise <think> existe.", "La balise <think> existe."),
    ],
)
async def test_raisonnement_retire(raw: str, shown: str) -> None:
    async with _client(raw) as client:
        assert await generate_reply(SETTINGS, TURNS, client) == shown
        assert (await chat_with_tools(SETTINGS, TURNS, client)).text == shown


@pytest.mark.parametrize("raw", ["<think>réponse coupée", "<think>rien après</think>", "  "])
async def test_raisonnement_seul_n_est_jamais_montre(raw: str) -> None:
    async with _client(raw) as client:
        for call in (generate_reply, chat_with_tools):
            with pytest.raises(AppError) as err:
                await call(SETTINGS, TURNS, client)
            assert err.value.code == ErrorCode.LLM_UNAVAILABLE
