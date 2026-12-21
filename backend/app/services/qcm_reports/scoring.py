"""Note du test (SA-80) : calcul fait par le code, jamais par le LLM.

- question à choix : 1 point si la réponse est la bonne ;
- question ouverte : 1 point par élément attendu présent (analyse du LLM vérifiée par le code) ;
- résultat d'un critère = points obtenus / points possibles ;
- note = somme des résultats × poids, sur 100.

Une réponse impossible à évaluer de façon fiable n'est pas comptée. Un critère sans aucune question
comptée n'est pas mesuré : son poids est réparti sur les autres, et le rapport le signale.
"""

from __future__ import annotations

from collections.abc import Sequence
from dataclasses import dataclass
from decimal import ROUND_HALF_UP, Decimal
from fractions import Fraction
from typing import Literal

Level = Literal["solid", "satisfactory", "to_strengthen"]
LEVEL_LABELS: dict[str, str] = {
    "solid": "Solide",
    "satisfactory": "Satisfaisant",
    "to_strengthen": "À renforcer",
}
MAX_SCORE = 100


@dataclass(frozen=True)
class ItemResult:
    """Résultat d'une question ; `reliable = False` : réponse signalée, non comptée."""

    position: int
    criterion_key: str
    earned: int
    possible: int
    reliable: bool = True


@dataclass(frozen=True)
class Criterion:
    key: str
    label: str
    weight: int


@dataclass(frozen=True)
class CriterionResult:
    key: str
    label: str
    weight: int
    earned: int
    possible: int

    @property
    def measured(self) -> bool:
        return self.possible > 0

    @property
    def ratio(self) -> Fraction | None:
        return Fraction(self.earned, self.possible) if self.measured else None

    @property
    def percent(self) -> int | None:
        return None if self.ratio is None else int(_round(self.ratio * 100, "1"))


def _round(value: Fraction, step: str) -> Decimal:
    exact = Decimal(value.numerator) / Decimal(value.denominator)
    return exact.quantize(Decimal(step), rounding=ROUND_HALF_UP)


def by_criterion(
    criteria: Sequence[Criterion], items: Sequence[ItemResult]
) -> list[CriterionResult]:
    results = []
    for criterion in criteria:
        counted = [i for i in items if i.reliable and i.criterion_key == criterion.key]
        results.append(
            CriterionResult(
                key=criterion.key,
                label=criterion.label,
                weight=criterion.weight,
                earned=sum(i.earned for i in counted),
                possible=sum(i.possible for i in counted),
            )
        )
    return results


def total(results: Sequence[CriterionResult]) -> Decimal | None:
    """Note sur 100, à une décimale ; `None` si aucun critère n'a pu être mesuré."""
    measured = [(r.ratio, r.weight) for r in results if r.ratio is not None]
    weights = sum(weight for _, weight in measured)
    if not weights:
        return None
    points = sum((ratio * weight for ratio, weight in measured), Fraction(0))
    return _round(points / weights * MAX_SCORE, "0.1")


def level(value: Decimal | int, *, solid_min: float, satisfactory_min: float) -> Level:
    if value >= solid_min:
        return "solid"
    return "satisfactory" if value >= satisfactory_min else "to_strengthen"
