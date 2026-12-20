"""Fiabilité des passages documentaires et fondement des réponses (SA-55).

Règles appliquées **par le code**, jamais par le LLM (« officiel ou rien », repli décidé dans le
code, décision du 15/12/2026) :

1. `filter_reliable(result, min_similarity)` : un passage de `search_documents` (SA-53) n'est
   gardé que si son `score` (similarité cosinus, 0 à 1) atteint `rag_min_similarity`. Un passage
   sans score est écarté : on ne transmet ni ne cite ce dont la fiabilité est inconnue. Les
   passages gardés sont classés par score décroissant.
2. `decide_grounding(...)` : fondement de la réponse finale.

   | Recherche documentaire       | Autres sources officielles | Fondement            |
   |------------------------------|----------------------------|----------------------|
   | passage fiable               | —                          | `grounded`           |
   | aucun passage fiable         | oui (catalogue)            | `partial`            |
   | aucun passage fiable         | non                        | `no_official_source` |
   | pas de recherche             | oui                        | `grounded`           |
   | pas de recherche             | non                        | `not_applicable`     |

3. `no_source_reply()` : réponse **fixe**, sans LLM, quand rien n'est fiable (`no_official_source`)
   : texte de `prompts/rag_no_source_fr.txt` et bouton « contacter un conseiller ». La question
   est enregistrée comme lacune par la route du chat (`services/knowledge_gaps.py`).

Le branchement dans `agent_loop.tools_node` attend l'outil `search_documents` (SA-53) avec un
`score` par résultat.
"""

from __future__ import annotations

from collections.abc import Mapping
from dataclasses import dataclass
from typing import Any, Literal

from app.agents import actions
from app.agents.prompts import load_prompt

DOCUMENT_TOOL = "search_documents"
NO_SOURCE_PROMPT = "rag_no_source_fr.txt"

Grounding = Literal["grounded", "partial", "no_official_source", "not_applicable"]


@dataclass(frozen=True)
class Reliability:
    """Bilan d'une recherche documentaire après le seuil."""

    found: int
    kept: int
    best_score: float | None

    @property
    def reliable(self) -> bool:
        return self.kept > 0


def _score(item: Mapping[str, Any]) -> float | None:
    value = item.get("score")
    if isinstance(value, bool) or not isinstance(value, int | float):
        return None
    return float(value)


def filter_reliable(
    result: Mapping[str, Any], min_similarity: float
) -> tuple[dict[str, Any], Reliability]:
    """Garde les passages fiables d'un résultat `search_documents`, classés par score.

    Rend le résultat filtré (même forme, `total` recalculé, `min_similarity` ajouté) et son bilan.
    Un résultat en erreur est rendu tel quel.
    """
    if result.get("ok") is False:
        return dict(result), Reliability(found=0, kept=0, best_score=None)
    data = dict(result.get("data") or {})
    items = [r for r in data.get("results") or [] if isinstance(r, Mapping)]
    scored = [(s, dict(r)) for r in items if (s := _score(r)) is not None]
    kept = sorted(
        ((s, r) for s, r in scored if s >= min_similarity), key=lambda pair: pair[0], reverse=True
    )
    best = max((s for s, _ in scored), default=None)
    data.update(results=[r for _, r in kept], total=len(kept), min_similarity=min_similarity)
    return (
        {**result, "data": data},
        Reliability(found=len(items), kept=len(kept), best_score=best),
    )


def decide_grounding(
    *, citations: list[Mapping[str, Any]], document_search: Reliability | None
) -> Grounding:
    """Fondement de la réponse (tableau du module)."""
    if document_search is not None and not document_search.reliable:
        return "partial" if citations else "no_official_source"
    return "grounded" if citations else "not_applicable"


def no_source_reply() -> dict[str, Any]:
    """Réponse explicite, sans LLM, quand aucun passage fiable n'a été trouvé."""
    return {
        "text": load_prompt(NO_SOURCE_PROMPT).strip(),
        "suggested_actions": [actions.contact_human()],
        "finish_reason": "fallback_human",
        "grounding": "no_official_source",
        "sources": [],
    }
