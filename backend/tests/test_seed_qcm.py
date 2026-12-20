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

#: Formations officielles sans question propre : à compléter (retirer le code une fois fait).
SANS_QUESTION = {
    "LIC-MECATRO",
    "LIC-LBA",
    "LIC-BI",
    "LIC-BECO",
    "LIC-DPRIVE",
    "LIC-DAFF",
    "MAS-MBA",
    "MAS-MKDIG",
    "MAS-MKDIG-EN",
    "MAS-COMPTA",
    "MAS-FINANCE",
    "MAS-MSCFIN",
    "MAS-DAFF",
}


def test_questions_valides_et_toujours_a_relire() -> None:
    questions = load_questions()  # lève une erreur si un corrigé est incohérent
    assert len({(code, q.stem) for code, _, q in questions}) == len(questions)
    assert all(q.origin == "ai_generated" and q.generator_model for _, _, q in questions)


def test_formations_du_catalogue_officiel() -> None:
    """Aucun code inconnu, et la liste des formations sans question est exacte."""
    questions = load_questions()
    assert {(code, spec) for code, spec, _ in questions if spec} <= SPECIALITES
    couvertes = {code for code, _, _ in questions if code}
    assert couvertes == set(FORMATIONS) - SANS_QUESTION


def test_chaque_formation_couverte_peut_composer_un_test() -> None:
    """Par difficulté : 1 question d'aptitude et 2 de la formation, selon le parcours."""
    choix = [
        (p, q.difficulty)
        for p, spec, q in load_questions()
        if q.question_type == "choice" and spec is None
    ]
    for formation in set(FORMATIONS) - SANS_QUESTION:
        grille = APRES_LICENCE if FORMATIONS[formation] == "engineering" else BACHELIER
        for niveaux in grille:
            assert sum(p == formation and n in niveaux for p, n in choix) >= 2, formation
            assert sum(p is None and n in niveaux for p, n in choix) >= 1
