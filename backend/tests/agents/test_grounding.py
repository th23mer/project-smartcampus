"""SA-55 : seuil de fiabilité des passages documentaires et fondement des réponses."""

from __future__ import annotations

from typing import Any

import pytest

from app.agents.grounding import (
    Reliability,
    asks_candidate,
    decide_grounding,
    filter_reliable,
    merge_reliability,
    no_source_reply,
)
from app.agents.tools_registry import ToolOutcome
from app.services.knowledge_gaps import cluster_label, scrub


def passage(name: str, score: Any) -> dict[str, Any]:
    item: dict[str, Any] = {"chunk_id": name, "title": f"Doc {name}", "content": "…"}
    if score is not ...:
        item["score"] = score
    return item


def search(*items: dict[str, Any]) -> dict[str, Any]:
    return {"ok": True, "data": {"results": list(items), "total": len(items)}}


def test_seuil_garde_les_passages_fiables() -> None:
    result, bilan = filter_reliable(
        search(passage("b", 0.55), passage("a", 0.66), passage("c", 0.40)), 0.5
    )
    assert [r["chunk_id"] for r in result["data"]["results"]] == ["b", "a"]
    assert result["data"]["total"] == 2 and result["data"]["min_similarity"] == 0.5
    assert bilan == Reliability(found=3, kept=2, best_score=0.66)
    assert bilan.reliable


@pytest.mark.parametrize(
    ("items", "kept"),
    [
        # Cas réel : BM25 (SA-58) fait passer GLSI p. 2-3 devant GLSI p. 1, au score plus élevé.
        (
            [("GLSI p. 2-3", 0.57196406), ("hors sujet", 0.31), ("GLSI p. 1", 0.57249498)],
            ["GLSI p. 2-3", "GLSI p. 1"],
        ),
        # BM25 désactivé : ordre BGE-M3, déjà décroissant.
        (
            [("GLSI p. 1", 0.57249498), ("GLSI p. 2-3", 0.57196406), ("hors sujet", 0.31)],
            ["GLSI p. 1", "GLSI p. 2-3"],
        ),
    ],
    ids=["bm25", "bge-m3"],
)
def test_ordre_de_la_recherche_conserve(items, kept) -> None:
    result, bilan = filter_reliable(search(*(passage(n, s) for n, s in items)), 0.5)
    assert [r["chunk_id"] for r in result["data"]["results"]] == kept
    assert bilan == Reliability(found=3, kept=2, best_score=0.57249498)


def test_seuil_inclusif() -> None:
    result, _ = filter_reliable(search(passage("a", 0.5)), 0.5)
    assert result["data"]["total"] == 1


@pytest.mark.parametrize("score", [..., None, "0.9", True])
def test_passage_sans_score_valide_ecarte(score: Any) -> None:
    result, bilan = filter_reliable(search(passage("a", score)), 0.0)
    assert result["data"]["results"] == []
    assert bilan == Reliability(found=1, kept=0, best_score=None)


def test_aucun_resultat_ou_erreur() -> None:
    _, empty = filter_reliable(search(), 0.5)
    assert empty == Reliability(found=0, kept=0, best_score=None) and not empty.reliable
    error = {"ok": False, "code": "SERVICE_UNAVAILABLE"}
    same, bilan = filter_reliable(error, 0.5)
    assert same == error and not bilan.reliable


def test_resultat_d_origine_inchange() -> None:
    original = search(passage("a", 0.9), passage("b", 0.1))
    filter_reliable(original, 0.5)
    assert original["data"]["total"] == 2 and len(original["data"]["results"]) == 2


CARD = [{"kind": "catalogue", "title": "Grille des frais"}]
NONE = Reliability(found=2, kept=0, best_score=0.3)
SOME = Reliability(found=2, kept=1, best_score=0.7)


@pytest.mark.parametrize(
    ("citations", "search_bilan", "sufficient", "expected"),
    [
        ([{"kind": "document"}], SOME, True, "grounded"),
        (CARD, NONE, True, "grounded"),
        (CARD, NONE, False, "partial"),
        (CARD, SOME, False, "not_applicable"),
        ([], NONE, False, "no_official_source"),
        ([], SOME, False, "not_applicable"),
        (CARD, None, True, "grounded"),
        ([], None, False, "not_applicable"),
    ],
)
def test_fondement_de_la_reponse(citations, search_bilan, sufficient, expected) -> None:
    grounding = decide_grounding(
        citations=citations, document_search=search_bilan, sufficient=sufficient
    )
    assert grounding == expected


def test_reponse_fixe_sans_source() -> None:
    reply = no_source_reply()
    assert reply["grounding"] == "no_official_source" and reply["sources"] == []
    assert reply["finish_reason"] == "fallback_human"
    assert "aucun passage fiable" in reply["text"]
    assert [a["type"] for a in reply["suggested_actions"]] == ["contact_human"]


@pytest.mark.parametrize(
    ("raw", "expected"),
    [
        ("Écrivez à sami.b@example.tn svp", "Écrivez à [e-mail] svp"),
        ("Mon numéro : +216 22 123 456", "Mon numéro : [téléphone]"),
        ("appelez le 98.765.432", "appelez le [téléphone]"),
        ("CIN 09876543, dossier 2024123", "CIN [numéro], dossier [numéro]"),
        ("voir https://x.tn/a?b=1 merci", "voir [lien] merci"),
        ("  Quels   frais\nen 2026 ?  ", "Quels frais en 2026 ?"),
        ("", "(question sans texte)"),
    ],
)
def test_donnees_personnelles_retirees(raw: str, expected: str) -> None:
    assert scrub(raw) == expected


def test_libelle_de_lacune() -> None:
    assert cluster_label("Y a-t-il un internat ?") == "y a-t-il un internat"
    assert cluster_label(scrub("y a-t-il un internat")) == "y a-t-il un internat"
    assert len(cluster_label("x" * 500)) == 200


# --- Montants écartés, cumul des recherches, précisions demandées --------------------------------


def test_note_des_montants_gardee_et_score_ecarte_retire() -> None:
    found = search(passage("a", 0.2))
    found["data"].update(notice="voir get_fees", withheld_score=0.8)
    result, bilan = filter_reliable(found, 0.5)
    assert result["data"]["notice"] == "voir get_fees"
    assert "withheld_score" not in result["data"]
    assert bilan.withheld and not bilan.reliable
    # Un passage de frais hors sujet (sous le seuil) ne compte pas.
    found["data"]["withheld_score"] = 0.3
    assert not filter_reliable(found, 0.5)[1].withheld


@pytest.mark.parametrize(("citations", "expected"), [(CARD, "grounded"), ([], "not_applicable")])
def test_montants_ecartes_ne_valent_pas_absence_de_source(citations, expected) -> None:
    bilan = Reliability(found=0, kept=0, best_score=None, withheld=True)
    assert decide_grounding(citations=citations, document_search=bilan) == expected


def test_cumul_des_recherches_du_tour() -> None:
    first = merge_reliability(None, NONE)
    assert first == {"found": 2, "kept": 0, "best_score": 0.3, "withheld": False}
    total = Reliability(**merge_reliability(first, SOME))
    assert total == Reliability(found=4, kept=1, best_score=0.7) and total.reliable
    empty = Reliability(found=0, kept=0, best_score=None)
    assert Reliability(**merge_reliability(first, empty)).best_score == 0.3


@pytest.mark.parametrize(
    ("outcome", "expected"),
    [
        (ToolOutcome("get_fees", "failed", {}, error_code="ACADEMIC_YEAR_REQUIRED"), True),
        (ToolOutcome("get_fees", "failed", {}, error_code="NOT_FOUND"), False),
        (
            ToolOutcome("recommend_orientation", "succeeded", {"data": {"status": "incomplete"}}),
            True,
        ),
        (ToolOutcome("search_catalogue", "succeeded", {"data": {"results": []}}), False),
    ],
)
def test_outil_en_attente_du_candidat(outcome: ToolOutcome, expected: bool) -> None:
    assert asks_candidate(outcome) is expected
