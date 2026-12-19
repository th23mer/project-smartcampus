"""Calcul pur des équivalences (SA-71) : aucun accès à la base ni à un modèle."""

from __future__ import annotations

import uuid
from decimal import Decimal

import pytest

from app.services.equivalences.comparison import SubjectFacts, compare, texts_to_embed
from tests.conftest import make_settings
from tests.equivalences.helpers import ALGO, ALGO_SKILLS, NETWORK
from tests.rag.doubles import WordHashEmbedder

CONFIG = make_settings().equivalence


def facts(name: str, **kw) -> SubjectFacts:
    numbers = {k: Decimal(str(kw.pop(k))) for k in ("credits", "hours", "grade") if k in kw}
    return SubjectFacts(id=uuid.uuid4(), name=name, **numbers, **kw)


def run(origins: list[SubjectFacts], targets: list[SubjectFacts], granted=None):
    texts = texts_to_embed(origins, targets)
    vectors = dict(zip(texts, WordHashEmbedder(dimension=4096).embed(texts), strict=True))
    return compare(origins, targets, vectors, CONFIG, granted)


FULL = {"content": ALGO, "competencies": ALGO_SKILLS, "credits": 5, "hours": 42}


def test_matiere_complete_identique_est_equivalente() -> None:
    result = run([facts("Algorithmique", **FULL)], [facts("Algorithmique", **FULL)])
    [line] = result.lines
    assert line.verdict == "equivalent" and line.score == pytest.approx(1)
    assert line.missing == []
    assert result.rate == Decimal("100.00") and result.missing_subjects == []


def test_intitule_seul_jamais_equivalent_et_criteres_dits() -> None:
    """Décision du brief : même intitulé, rien d'autre → aucun verdict, critères manquants."""
    result = run([facts("Algorithmique")], [facts("Algorithmique")])
    [line] = result.lines
    assert line.target is not None and line.similarity == pytest.approx(1)
    assert line.score is None and line.verdict is None
    assert [m["criterion"] for m in line.missing] == ["content", "competencies", "credits", "hours"]
    assert {m["side"] for m in line.missing} == {"both"}
    assert result.rate is None  # pas de 0 % ni de 100 % inventé
    assert result.rate_reason == "official_credits_missing"


@pytest.mark.parametrize("absent", ["credits", "hours"])
def test_credits_ou_heures_absents_plafonnent_a_partiel(absent: str) -> None:
    origin = {k: v for k, v in FULL.items() if k != absent}
    [line] = run([facts("Algorithmique", **origin)], [facts("Algorithmique", **FULL)]).lines
    assert line.verdict == "partial" and line.score == pytest.approx(1)
    assert line.missing == [{"criterion": absent, "side": "origin"}]


def test_credits_et_heures_sans_contenu_ne_suffisent_pas() -> None:
    origin = facts("Algorithmique", credits=5, hours=42)
    [line] = run([origin], [facts("Algorithmique", **FULL)]).lines
    assert line.verdict is None
    assert {"criterion": "content", "side": "origin"} in line.missing


def test_score_pondere_et_ratio_plafonne() -> None:
    origin = facts("Algorithmique", **{**FULL, "credits": 2.5, "hours": 84})
    [line] = run([origin], [facts("Algorithmique", **FULL)]).lines
    assert line.scores["credits"] == 0.5 and line.scores["hours"] == 1.0
    assert line.score == pytest.approx(0.4 + 0.2 + 0.2 * 0.5 + 0.2)


def test_taux_matieres_manquantes_et_options() -> None:
    algo, network = facts("Algorithmique", **FULL), facts("Réseaux", content=NETWORK, credits=4)
    option = facts("Théâtre", credits=3, is_elective=True)
    result = run([facts("Algorithmique", **FULL)], [algo, network, option])
    assert result.total_credits == 9  # l'option ne compte pas
    assert result.rate == Decimal("55.56")  # 5 crédits sur 9
    assert [s.name for s in result.missing_subjects] == ["Réseaux"]


def test_une_matiere_officielle_ne_sert_qu_une_fois() -> None:
    target = facts("Algorithmique", **FULL)
    result = run([facts("Algorithmique", **FULL), facts("Algorithmique", **FULL)], [target])
    assert [line.target is not None for line in result.lines] == [True, False]
    assert result.rate == Decimal("100.00")


def test_note_basse_est_une_alerte_pas_un_refus() -> None:
    origin = facts("Algorithmique", **FULL, grade=8)
    [line] = run([origin], [facts("Algorithmique", **FULL)]).lines
    assert line.warnings == ["grade_below_threshold"] and line.verdict == "equivalent"


def test_aucune_correspondance_donne_zero() -> None:
    result = run([facts("Poterie ancienne")], [facts("Algorithmique", **FULL)])
    assert result.lines[0].target is None and result.lines[0].verdict is None
    assert result.rate == Decimal("0.00")


def test_contenu_sans_rapport_jamais_propose() -> None:
    """Crédits, heures et compétences identiques ne compensent pas un contenu étranger."""
    origin = facts("Algorithmique", **{**FULL, "content": NETWORK})
    [line] = run([origin], [facts("Algorithmique", **FULL)]).lines
    assert line.scores["content"] < CONFIG.content_min_score
    assert line.score >= CONFIG.partial_min_score and line.verdict == "not_equivalent"


def test_credits_obligatoires_absents_taux_non_calcule() -> None:
    targets = [facts("Algorithmique", **FULL), facts("Réseaux", content=NETWORK)]
    result = run([facts("Algorithmique", **FULL)], targets)
    assert result.lines[0].verdict == "equivalent"
    assert result.rate is None and result.rate_reason == "official_credits_missing"


def test_matiere_obligatoire_avant_l_option() -> None:
    option = facts("Algorithmique", **FULL, is_elective=True)
    mandatory = facts("Algorithmique appliquée", **FULL)
    result = run([facts("Algorithmique", **FULL)], [option, mandatory])
    assert result.lines[0].target is mandatory and result.rate == Decimal("100.00")


def test_matiere_accordee_comptee_et_non_reproposee() -> None:
    algo, network = facts("Algorithmique", **FULL), facts("Réseaux", content=NETWORK, credits=4)
    result = run([facts("Algorithmique", **FULL)], [algo, network], {algo.id: Decimal(3)})
    assert result.lines[0].target is None
    assert result.covered_credits == 3 and result.rate == Decimal("33.33")  # 3 crédits sur 9
    assert result.missing_subjects == [network]
