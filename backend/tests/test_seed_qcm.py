"""Questions de test du QCM (SA-78) : données cohérentes avec le catalogue officiel, sans base."""

from __future__ import annotations

from pathlib import Path

import yaml

from scripts.seed_qcm import load_questions

CATALOGUE = yaml.safe_load(
    (Path(__file__).resolve().parents[1] / "scripts/official_data/catalogue.yaml").read_text(
        encoding="utf-8"
    )
)
FORMATIONS = {p["code"]: p["programme_type"] for p in CATALOGUE["programmes"]}
SPECIALITES = {(s["programme"], s["code"]) for s in CATALOGUE["specialities"]}

BACHELIER = ((1, 2), (3,), (4,))
APRES_LICENCE = ((3,), (4,), (5,))


def test_questions_valides_et_toujours_a_relire() -> None:
    questions = load_questions()  # lève une erreur si un corrigé est incohérent
    assert len({(code, q.stem) for code, _, q in questions}) == len(questions)
    assert all(q.origin == "ai_generated" and q.generator_model for _, _, q in questions)


def _grille(formation: str) -> tuple[tuple[int, ...], ...]:
    """Niveaux attendus : plus élevés après une licence ou un cycle préparatoire."""
    return APRES_LICENCE if FORMATIONS[formation] in ("engineering", "master") else BACHELIER


def test_toutes_les_formations_et_specialites_officielles_sont_couvertes() -> None:
    questions = load_questions()
    assert {code for code, _, _ in questions if code} == set(FORMATIONS)
    assert {(code, spec) for code, spec, _ in questions if spec} == SPECIALITES


def test_chaque_formation_peut_composer_un_test() -> None:
    """Par difficulté : 1 question d'aptitude et 2 de la formation, selon le parcours."""
    choix = [
        (p, q.difficulty)
        for p, spec, q in load_questions()
        if q.question_type == "choice" and spec is None
    ]
    for formation in FORMATIONS:
        for niveaux in _grille(formation):
            assert sum(p == formation and n in niveaux for p, n in choix) >= 2, formation
            assert sum(p is None and n in niveaux for p, n in choix) >= 1


def test_chaque_specialite_a_deux_questions_par_niveau() -> None:
    choix = [
        ((p, spec), q.difficulty)
        for p, spec, q in load_questions()
        if q.question_type == "choice" and spec
    ]
    for formation, spec in SPECIALITES:
        for niveaux in _grille(formation):
            nombre = sum(s == (formation, spec) and n in niveaux for s, n in choix)
            assert nombre >= 2, (formation, spec)
