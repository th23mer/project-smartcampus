"""Listes fermées du formulaire « Mon profil » : le front propose exactement celles du backend.

Un élément manquant dans `frontend/src/lib/api/profile-options.ts` ne pourrait pas être choisi ; un
élément en trop, ou un libellé de diplôme différent, ferait échouer ou fausserait l'enregistrement.
"""

from __future__ import annotations

import re
from pathlib import Path
from typing import get_args

import pytest

from app.models import enums
from app.schemas.candidate_profile import CandidateType, HigherDiplomaKind
from app.services.candidate_profile import HIGHER_DIPLOMA_LABELS

BACKEND_DIR = Path(__file__).resolve().parents[2]
OPTIONS = BACKEND_DIR.parent / "frontend" / "src" / "lib" / "api" / "profile-options.ts"

_ENTRY = re.compile(r'^  (\w+): "([^"]+)",$')


@pytest.fixture(scope="module")
def source() -> str:
    if not OPTIONS.exists():
        pytest.skip("frontend/ absent (conteneur backend) : lancer pytest depuis le dépôt")
    return OPTIONS.read_text(encoding="utf-8")


def entries(source: str, name: str) -> dict[str, str]:
    """Clés et libellés de `export const <name> = { ... } as const;`."""
    block = re.search(rf"^export const {name} = \{{\n(.*?)^\}} as const;", source, re.M | re.S)
    assert block, f"{name} introuvable"
    lines = block[1].splitlines()
    found = [_ENTRY.match(line) for line in lines]
    # Une ligne écrite autrement échapperait à la comparaison.
    assert all(found), [line for line, match in zip(lines, found, strict=True) if not match]
    return {match[1]: match[2] for match in found if match}


@pytest.mark.parametrize(
    ("name", "expected"),
    [
        ("CANDIDATE_TYPE_LABELS", get_args(CandidateType)),
        ("BAC_SECTION_LABELS", enums.BAC_SECTION),
        ("BAC_SUBJECT_LABELS", enums.BAC_SUBJECT_KEY),
    ],
)
def test_listes_identiques(source: str, name: str, expected: tuple[str, ...]) -> None:
    assert sorted(entries(source, name)) == sorted(expected)


def test_diplomes_identiques(source: str) -> None:
    """Le front retire ce libellé de l'intitulé enregistré : il doit être le même, au mot près."""
    assert entries(source, "OBTAINED_DIPLOMA_LABELS") == HIGHER_DIPLOMA_LABELS
    assert {*HIGHER_DIPLOMA_LABELS, "none"} == set(get_args(HigherDiplomaKind))
    assert 'HigherDiplomaKind = ObtainedDiploma | "none"' in source
