"""Fiabilité des passages documentaires et fondement des réponses (SA-55).

Règles appliquées **par le code**, jamais par le LLM (« officiel ou rien », repli décidé dans le
code, décision du 15/12/2026) :

1. `filter_reliable(result, min_similarity)` : un passage de `search_documents` (SA-53) n'est
   gardé que si son `score` (similarité cosinus, 0 à 1) atteint `rag_min_similarity`. Un passage
   sans score est écarté : on ne transmet ni ne cite ce dont la fiabilité est inconnue. Les
   passages gardés restent dans l'ordre reçu : la recherche décide du classement (BGE-M3, puis
   reclassement éventuel, SA-58), le seuil décide seulement de ce qui est gardé.
2. `decide_grounding(...)` : fondement de la réponse finale, après **toutes** les recherches du
   tour (`merge_reliability` : une seule recherche fiable suffit).

   `sufficient` vient du contrôle de la réponse documentaire (SA-54, `documentary.resolve`).

   | Recherche documentaire du tour      | Sources citées | Réponse    | Fondement            |
   |-------------------------------------|----------------|------------|----------------------|
   | toutes                              | oui            | suffisante | `grounded`           |
   | aucun passage fiable                | oui            | non        | `partial`            |
   | aucun passage fiable                | non            | —          | `no_official_source` |
   | fiable, montant écarté, ou en panne | oui            | non        | `not_applicable`     |
   | fiable, montant écarté, ou en panne | non            | —          | `not_applicable`     |

   Une recherche en panne ne prouve pas l'absence de source : elle ne compte pas. Un passage
   écarté parce qu'il énonce un montant non plus : l'information existe, `get_fees` la donne.
3. `asks_candidate(outcome)` : un autre outil attend une précision du candidat (année
   universitaire, profil, compte). La réponse du LLM est alors une question, pas une affirmation :
   elle n'est pas remplacée par la réponse fixe.
4. `no_source_reply()` : réponse **fixe**, qui remplace le texte du LLM quand rien n'est fiable
   (`no_official_source`) : texte de `prompts/rag_no_source_fr.txt` et bouton « contacter un
   conseiller ». La question est enregistrée comme lacune par la route du chat
   (`services/knowledge_gaps.py`).

Branché dans `agent_loop` : seuil et cumul dans `tools_node`, décision dans `agent_node`.
"""

from __future__ import annotations

from collections.abc import Mapping
from dataclasses import asdict, dataclass
from typing import TYPE_CHECKING, Any, Literal

from app.agents import actions
from app.agents.prompts import load_prompt

if TYPE_CHECKING:
    from app.agents.tools_registry import ToolOutcome

DOCUMENT_TOOL = "search_documents"
NO_SOURCE_PROMPT = "rag_no_source_fr.txt"

#: Codes d'outils qui se résolvent en demandant quelque chose au candidat.
_NEEDS_CANDIDATE = frozenset({"ACADEMIC_YEAR_REQUIRED", "FORBIDDEN", "WRITE_REQUIRES_SCENARIO"})

Grounding = Literal["grounded", "partial", "no_official_source", "not_applicable"]


@dataclass(frozen=True)
class Reliability:
    """Bilan des recherches documentaires après le seuil (dict JSON dans l'état du graphe)."""

    found: int
    kept: int
    best_score: float | None
    #: Un passage au-dessus du seuil a été écarté parce qu'il énonce un montant (get_fees).
    withheld: bool = False

    @property
    def reliable(self) -> bool:
        return self.kept > 0

    def summary(self, min_similarity: float) -> str:
        """Résumé journalisé (utile pour calibrer le seuil, SA-58)."""
        best = "aucun" if self.best_score is None else f"{self.best_score:.2f}"
        return (
            f"{self.kept} passage(s) fiable(s) sur {self.found} "
            f"(meilleur score : {best}, seuil : {min_similarity:.2f})"
        )


def merge_reliability(current: Mapping[str, Any] | None, new: Reliability) -> dict[str, Any]:
    """Cumule une recherche au bilan du tour."""
    if current is None:
        return asdict(new)
    before = Reliability(**current)
    scores = [s for s in (before.best_score, new.best_score) if s is not None]
    return asdict(
        Reliability(
            found=before.found + new.found,
            kept=before.kept + new.kept,
            best_score=max(scores, default=None),
            withheld=before.withheld or new.withheld,
        )
    )


def _score(item: Mapping[str, Any]) -> float | None:
    value = item.get("score")
    if isinstance(value, bool) or not isinstance(value, int | float):
        return None
    return float(value)


def filter_reliable(
    result: Mapping[str, Any], min_similarity: float
) -> tuple[dict[str, Any], Reliability]:
    """Garde les passages fiables d'un résultat `search_documents`, dans l'ordre reçu.

    Rend le résultat filtré (même forme, `total` recalculé, `min_similarity` ajouté) et son bilan.
    Un résultat en erreur est rendu tel quel.
    """
    if result.get("ok") is False:
        return dict(result), Reliability(found=0, kept=0, best_score=None)
    data = dict(result.get("data") or {})
    items = [r for r in data.get("results") or [] if isinstance(r, Mapping)]
    scored = [(s, dict(r)) for r in items if (s := _score(r)) is not None]
    kept = [r for s, r in scored if s >= min_similarity]
    best = max((s for s, _ in scored), default=None)
    withheld = _score({"score": data.pop("withheld_score", None)})
    data.update(results=kept, total=len(kept), min_similarity=min_similarity)
    return (
        {**result, "data": data},
        Reliability(
            found=len(items),
            kept=len(kept),
            best_score=best,
            withheld=withheld is not None and withheld >= min_similarity,
        ),
    )


def decide_grounding(
    *,
    citations: list[Mapping[str, Any]],
    document_search: Reliability | None,
    sufficient: bool = True,
) -> Grounding:
    """Fondement de la réponse (tableau du module)."""
    unreliable = document_search is not None and not (
        document_search.reliable or document_search.withheld
    )
    if not citations:
        return "no_official_source" if unreliable else "not_applicable"
    if sufficient:
        return "grounded"
    return "partial" if unreliable else "not_applicable"


def asks_candidate(outcome: ToolOutcome) -> bool:
    """Vrai si un outil attend une précision ou une action du candidat pour aboutir."""
    if outcome.error_code in _NEEDS_CANDIDATE:
        return True
    data = outcome.result.get("data")
    return outcome.ok and isinstance(data, Mapping) and data.get("status") == "incomplete"


def no_source_reply() -> dict[str, Any]:
    """Réponse explicite, non rédigée par le LLM, quand aucun passage fiable n'a été trouvé."""
    return {
        "text": load_prompt(NO_SOURCE_PROMPT).strip(),
        "suggested_actions": [actions.contact_human()],
        "finish_reason": "fallback_human",
        "grounding": "no_official_source",
        "sources": [],
    }
