"""Lecture des textes versionnés de l'agent (`prompts/`, jamais de chaînes en dur).

Les fichiers sont cherchés à la racine du dépôt (`prompts/`), puis dans `backend/prompts/`
(image Docker du backend, qui ne contient que `backend/`).
"""

from __future__ import annotations

import string
from functools import lru_cache
from typing import Any

from app.core.config import BACKEND_DIR, REPO_DIR

PROMPT_DIRS = (REPO_DIR / "prompts", BACKEND_DIR / "prompts")


@lru_cache
def load_prompt(relative_path: str) -> str:
    """Contenu d'un prompt versionné (ex. `scenarios/preregistration/programme.txt`)."""
    for folder in PROMPT_DIRS:
        path = folder / relative_path
        if path.is_file():
            return path.read_text(encoding="utf-8").strip()
    raise FileNotFoundError(f"Prompt introuvable : {relative_path}")


class _Keep(dict):
    """Laisse `{inconnu}` tel quel au lieu de lever `KeyError`."""

    def __missing__(self, key: str) -> str:
        return "{" + key + "}"


def render_prompt(relative_path: str, values: dict[str, Any] | None = None) -> str:
    """Prompt versionné avec ses champs `{nom}` remplacés par des valeurs calculées par le code."""
    return string.Formatter().vformat(load_prompt(relative_path), (), _Keep(values or {}))
