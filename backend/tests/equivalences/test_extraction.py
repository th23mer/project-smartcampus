"""Texte des PDF et contrôle des valeurs lues par le LLM (SA-70), sans base ni réseau."""

from __future__ import annotations

import pytest

from app.schemas.equivalences import SubjectIn
from app.services.equivalences.extraction import normalize, verify_subject
from app.services.equivalences.pdf_text import PdfTextError, pdf_pages, segments
from app.services.equivalences.rationale import grounded
from tests.equivalences.helpers import make_pdf, subject

LINE = "Algorithmique 1 42h 5 crédits 13,50/20"
SOURCE = normalize(f"Relevé\n{LINE}\nRéseaux 30h")


def test_texte_du_pdf_par_page() -> None:
    pages, unread = pdf_pages(make_pdf([LINE], [], ["Réseaux 30h"]), 5)
    assert [p.strip() for p in pages] == [LINE, "Réseaux 30h"]
    assert unread == [2]  # page scannée signalée, pas ignorée en silence


@pytest.mark.parametrize(
    ("data", "code"),
    [
        (make_pdf([]), "pdf_without_text"),
        (b"%PDF-1.4 illisible", "pdf_unreadable"),
        (make_pdf(["a"], ["b"], ["c"]), "pdf_too_long"),
    ],
)
def test_pdf_sans_texte_exploitable(data: bytes, code: str) -> None:
    with pytest.raises(PdfTextError) as exc:
        pdf_pages(data, 2)
    assert exc.value.code == code


def test_decoupage_entre_deux_lignes() -> None:
    page = "aaaa\nbbbb\ncccc\n"
    assert segments(page, 10) == ["aaaa\nbbbb\n", "cccc\n"]


def test_valeurs_presentes_dans_le_texte() -> None:
    raw = subject("Algorithmique 1", LINE, hours="42h", credits="5", grade="13,5/20")
    out, rejected = verify_subject(raw, SOURCE)
    assert rejected == []
    assert (out["hours"], out["credits"], out["grade"]) == ("42", "5", "13.5")


def test_valeur_inventee_ecartee() -> None:
    raw = subject("Algorithmique 1", LINE, hours="45", credits="5", content="Tri rapide")
    out, rejected = verify_subject(raw, SOURCE)
    assert out["hours"] is None and out["content"] is None and out["credits"] == "5"
    assert {(r["field"], r["reason"]) for r in rejected} == {
        ("hours", "not_in_source"),
        ("content", "not_in_source"),
    }


def test_chiffre_de_l_intitule_n_est_pas_une_valeur() -> None:
    out, rejected = verify_subject(subject("Algorithmique 1", LINE, credits="1"), SOURCE)
    assert out["credits"] is None and rejected[0]["field"] == "credits"


def test_un_nombre_ne_sert_qu_une_fois() -> None:
    raw = subject("Réseaux", "Réseaux 30h", hours="30", credits="30")
    out, rejected = verify_subject(raw, SOURCE)
    assert out["hours"] == "30" and out["credits"] is None and len(rejected) == 1


@pytest.mark.parametrize(
    "raw",
    [
        subject("Chimie", "Chimie 20h"),
        subject("Chimie", LINE),
        subject("Réseaux", "Réseaux 31h"),
        "texte",
    ],
)
def test_matiere_absente_du_texte_rejetee(raw) -> None:
    out, rejected = verify_subject(raw, SOURCE)
    assert out is None and rejected


@pytest.mark.parametrize(
    ("excerpt", "values"),
    [
        ("Algorithmique 1 42h 5 crédits 13", {"grade": "13"}),  # écrit 13,50
        ("Algorithmique 1 4", {"credits": "4"}),  # écrit 42h
        ("gorithmique 1 42h", {"hours": "42"}),
    ],
)
def test_extrait_coupe_rejete(excerpt: str, values: dict) -> None:
    name = "gorithmique 1" if excerpt.startswith("g") else "Algorithmique 1"
    out, rejected = verify_subject(subject(name, excerpt, **values), SOURCE)
    assert out is None and rejected[0]["reason"] == "not_in_source"


def test_intitule_qui_coupe_un_nombre_rejete() -> None:
    raw = subject("Algorithmique 1", "Algorithmique 12 crédits", credits="2")
    out, _ = verify_subject(raw, normalize("Algorithmique 12 crédits"))
    assert out is None


@pytest.mark.parametrize(
    ("field", "value", "reason"),
    [
        ("credits", "4,25", "too_many_decimals"),
        ("hours", "42,5", "too_many_decimals"),
        ("grade", "25", "out_of_range"),
        ("content", "mot " * 2001, "too_long"),
    ],
)
def test_valeur_refusee_par_le_formulaire_signalee(field: str, value: str, reason: str) -> None:
    excerpt = f"Chimie {value}".strip()
    out, rejected = verify_subject(subject("Chimie", excerpt, **{field: value}), normalize(excerpt))
    assert out[field] is None
    assert [(r["field"], r["reason"]) for r in rejected] == [(field, reason)]


def test_valeurs_proposees_acceptees_telles_quelles() -> None:
    line = "Chimie 42,0 h 5,50 crédits 13,50"
    raw = subject("Chimie", line, hours="42,0", credits="5,50", grade="13,50")
    out, rejected = verify_subject(raw, normalize(line))
    assert rejected == [] and out.pop("source_excerpt")
    assert SubjectIn.model_validate(out).hours == 42


def test_intitule_trop_long_signale() -> None:
    name = "Chimie " * 40
    out, rejected = verify_subject(subject(name, name), normalize(name))
    assert out is None and rejected[0]["reason"] == "too_long"


def test_justification_sans_nombre_invente() -> None:
    facts = "Crédits : 5, contenus 87 %"
    assert grounded("Contenus proches à 87 % pour 5 crédits.", facts)
    assert not grounded("Proximité de 92 %.", facts)
