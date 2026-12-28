"""SA-53 : les montants ne sortent jamais de la recherche documentaire (décision du 15/12).

Règle déterministe, sans base ni modèle : les passages sont de vrais `CitablePassage`.
"""

from __future__ import annotations

import uuid
from datetime import date

import pytest

from app.core.config import Settings
from app.rag.indexing import CitablePassage
from app.tools.search_documents import FEES_NOTICE, build_results, states_amount

IIT = uuid.uuid4()


def passage(content: str, section_path: str | None = None, **extra) -> CitablePassage:
    return CitablePassage(
        chunk_id=uuid.uuid4(),
        content=content,
        distance=extra.pop("distance", 0.1),
        document_id=uuid.uuid4(),
        document_code="GUIDE",
        title_fr="Guide des admissions",
        document_type="official_guide",
        document_version_id=uuid.uuid4(),
        version_number=2,
        language="fr",
        page_start=1,
        page_end=1,
        section_path=section_path,
        institution_id=IIT,
        **extra,
    )


@pytest.mark.parametrize(
    ("content", "section"),
    [
        ("Les frais d'inscription s'élèvent à 450 DT par an.", None),
        ("Montant : 6 800 dinars, payable en deux fois.", None),
        ("Paiement de 1.200,500 TND avant le 15 septembre.", None),
        ("Tarif : DT 350 pour les étudiants étrangers.", None),
        ("Le stage à l'étranger coûte environ 1500 euros.", None),
        ("Frais d'inscription : 450", None),
        ("Droits d'inscription annuels 300 payables à la rentrée.", None),
        ("Licence : 4200", "Guide > Frais de scolarité"),
        ("Cycle ingénieur 7 500", "Tarifs 2026-2027"),
        ("رسوم التسجيل 450 د.ت في السنة", None),
        ("المبلغ 300 دينار", None),
        ("Voir le barème", "Frais > 450 DT"),
    ],
)
def test_passage_avec_montant_ecarte(content: str, section: str | None) -> None:
    assert states_amount(content, section)


@pytest.mark.parametrize(
    ("content", "section"),
    [
        ("Le dossier de candidature contient une copie du bac et un passeport.", None),
        ("La licence dure 3 ans ; le cycle ingénieur 5 ans.", "Formations > Durée"),
        ("Inscriptions ouvertes pour l'année 2026-2027.", "Calendrier"),
        ("La scolarité dure 3 ans.", "Organisation"),
        ("Les frais sont publiés par l'établissement.", "Inscription"),
        ("Le module compte 30 crédits ECTS.", "Programme > Semestre 2"),
        ("L'étudiant doit s'adresser au service de scolarité.", "Contacts"),
    ],
)
def test_passage_sans_montant_garde(content: str, section: str | None) -> None:
    assert not states_amount(content, section)


def test_passage_de_frais_jamais_rendu_et_note_ajoutee() -> None:
    fee = passage("Les frais d'inscription s'élèvent à 450 DT.", "Guide > Frais")
    normal = passage(
        "Le dossier contient une copie du bac.", "Candidature > Dossier", valid_to=date(2027, 9, 1)
    )
    data = build_results([fee, normal], {IIT: "IIT"}, n_results=5)
    assert [r["chunk_id"] for r in data["results"]] == [str(normal.chunk_id)]
    assert data["total"] == 1
    assert data["notice"] == FEES_NOTICE.format(count=1)
    assert "get_fees" in data["notice"]
    assert "450" not in str(data["results"])
    [item] = data["results"]
    assert item["institution"] == "IIT"
    assert item["source"]["valid_to"] == "2027-09-01"
    assert item["source"]["version"] == 2


def test_sans_montant_aucune_note_et_limite_respectee() -> None:
    passages = [passage(f"Pièce justificative numéro {i}.") for i in range(1, 4)]
    data = build_results(passages, {IIT: "IIT"}, n_results=2)
    assert [r["chunk_id"] for r in data["results"]] == [str(p.chunk_id) for p in passages[:2]]
    assert "notice" not in data
    assert "withheld_score" not in data


def test_tous_ecartes() -> None:
    data = build_results([passage("Frais : 450 DT")], {}, n_results=1)
    assert data["results"] == [] and data["total"] == 0
    assert data["notice"] == FEES_NOTICE.format(count=1)
    assert data["withheld_score"] == 0.9


@pytest.mark.parametrize("distance, expected", [(0.25, 0.75), (-0.01, 1.0), (1.5, 0.0)])
def test_score_borne(distance, expected) -> None:
    data = build_results([passage("Admission", distance=distance)], {}, 1)
    assert data["results"][0]["score"] == expected


def test_meilleur_score_des_montants_meme_apres_la_limite() -> None:
    passages = [
        passage("Admission", distance=0.0),
        passage("450 DT", distance=0.8),
        passage("500 DT", distance=0.25),
        passage("600 DT", distance=0.5),
    ]
    data = build_results(passages, {}, 1)
    assert data["withheld_score"] == 0.75
    assert data["notice"] == FEES_NOTICE.format(count=3)


def test_bm25_desactive_par_defaut(monkeypatch):
    monkeypatch.delenv("RAG_BM25_ENABLED", raising=False)
    assert not Settings(_env_file=None).rag_bm25_enabled
    first, second = passage("Admission"), passage("Programmation")
    data = build_results([first, second], {}, 1)
    assert data["results"][0]["chunk_id"] == str(first.chunk_id)


def test_bm25_avant_limite_preserve_sources_scores_et_montants(monkeypatch):
    monkeypatch.setenv("RAG_BM25_ENABLED", "true")
    assert Settings(_env_file=None).rag_bm25_enabled
    passages = [
        passage("Frais : 450 DT", distance=0.01),
        passage("Admission", distance=0.1),
        passage("Programmation avancée", distance=0.35),
        passage("Programmation : 500 DT", distance=0.5),
    ]
    base = build_results(passages, {IIT: "IIT"}, 2)
    ranked = build_results(passages, {IIT: "IIT"}, 2, rerank_question="PROGRAMMATION avancee")
    assert ranked == {**base, "results": base["results"][::-1]}
    assert ranked["withheld_score"] == 0.99
    assert [item["score"] for item in ranked["results"]] == [0.65, 0.9]
    limited = build_results(passages, {IIT: "IIT"}, 1, rerank_question="Programmation")
    assert limited == {**ranked, "results": ranked["results"][:1], "total": 1}


@pytest.mark.parametrize("question", ["GLSI في ليسانس", "ARSI", "inconnu", "de la", "frais GLSI"])
def test_bm25_repli_sans_terme_admissible(question):
    passages = [passage("Admission"), passage("GLSI ARSI"), passage("Frais : 450 DT")]
    assert build_results(passages, {}, 2, rerank_question=question) == build_results(
        passages, {}, 2
    )


def test_bm25_egalite_stable_et_mot_generique():
    passages = [passage("Autre"), passage("Semestre X"), passage("Semestre B")]
    data = build_results(passages, {}, 3, rerank_question="semestre")
    assert [item["chunk_id"] for item in data["results"]] == [
        str(passages[i].chunk_id) for i in (1, 2, 0)
    ]
