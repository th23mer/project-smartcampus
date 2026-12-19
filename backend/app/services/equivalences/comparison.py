"""Comparaison déterministe entre matières suivies et programme officiel (SA-71).

Décision du 24/11/2026 (approche hybride) : l'embedder propose les correspondances par le sens,
**le code** calcule crédits, heures, score, verdict proposé et taux. Aucun accès à la base ni au
réseau ici. Rien n'est une décision : le responsable académique tranche chaque ligne.
"""

from __future__ import annotations

import math
import uuid
from collections.abc import Mapping, Sequence
from dataclasses import dataclass, field
from decimal import ROUND_HALF_UP, Decimal
from typing import Any

from app.core.config import EquivalenceSettings

CONTENT = "content"
COMPETENCIES = "competencies"
CREDITS = "credits"
HOURS = "hours"
CRITERIA = (CONTENT, COMPETENCIES, CREDITS, HOURS)
#: Sans ces trois critères des deux côtés, « equivalent » n'est jamais proposé.
REQUIRED_FOR_EQUIVALENT = frozenset({CONTENT, CREDITS, HOURS})


@dataclass(frozen=True)
class SubjectFacts:
    """Matière d'origine ou matière officielle, réduite aux faits comparés."""

    id: uuid.UUID
    name: str
    content: str | None = None
    competencies: str | None = None
    credits: Decimal | None = None
    hours: Decimal | None = None
    #: Origine seulement.
    grade: Decimal | None = None
    #: Matière officielle seulement.
    semester: int | None = None
    is_elective: bool = False

    @property
    def full_text(self) -> str:
        """Texte vectorisé pour proposer les correspondances."""
        return "\n".join(p for p in (self.name, self.content, self.competencies) if p)


@dataclass(frozen=True)
class LineResult:
    """Proposition pour une matière d'origine (aucune correspondance : `target` = None)."""

    origin: SubjectFacts
    target: SubjectFacts | None = None
    similarity: float | None = None
    scores: dict[str, float] = field(default_factory=dict)
    #: Critères impossibles à comparer, avec le côté où l'information manque.
    missing: list[dict[str, str]] = field(default_factory=list)
    score: float | None = None
    verdict: str | None = None
    warnings: list[str] = field(default_factory=list)

    def criteria_json(self) -> dict[str, Any]:
        return {
            "similarity": self.similarity,
            "scores": self.scores,
            "missing": self.missing,
            "warnings": self.warnings,
        }


@dataclass(frozen=True)
class ComparisonResult:
    lines: list[LineResult]
    #: Taux indicatif en % ; `None` si aucune correspondance n'a pu être évaluée.
    rate: Decimal | None
    total_credits: Decimal
    covered_credits: Decimal
    #: Matières officielles sans correspondance suffisante.
    missing_subjects: list[SubjectFacts]
    #: Matières officielles rapprochées mais impossibles à évaluer (critères manquants).
    unassessed_subjects: list[SubjectFacts]


def texts_to_embed(origins: Sequence[SubjectFacts], targets: Sequence[SubjectFacts]) -> list[str]:
    """Textes distincts à vectoriser, dans un ordre stable."""
    texts: dict[str, None] = {}
    for subject in (*origins, *targets):
        for text in (subject.name, subject.full_text, subject.content, subject.competencies):
            if text:
                texts[text] = None
    return list(texts)


def cosine(a: Sequence[float], b: Sequence[float]) -> float:
    """Cosinus ramené à [0, 1] (une similarité négative vaut 0)."""
    norm = math.sqrt(sum(x * x for x in a)) * math.sqrt(sum(x * x for x in b))
    if norm == 0:
        return 0.0
    return min(max(sum(x * y for x, y in zip(a, b, strict=True)) / norm, 0.0), 1.0)


def similarity(
    origin: SubjectFacts, target: SubjectFacts, vectors: Mapping[str, Sequence[float]]
) -> float:
    """Proximité utilisée pour rapprocher deux matières : intitulés seuls ou textes complets.

    L'intitulé seul compte aussi, car un descriptif manque souvent d'un côté. Cette valeur sert à
    proposer la paire, jamais à juger l'équivalence.
    """
    return max(
        cosine(vectors[origin.name], vectors[target.name]),
        cosine(vectors[origin.full_text], vectors[target.full_text]),
    )


def _ratio(origin: Decimal, target: Decimal) -> float:
    """Part couverte du volume officiel, plafonnée à 1."""
    return min(float(origin / target), 1.0)


def _missing_side(origin: Any, target: Any) -> str | None:
    if origin and target:
        return None
    if not origin and not target:
        return "both"
    return "origin" if not origin else "target"


def assess_pair(
    origin: SubjectFacts,
    target: SubjectFacts,
    vectors: Mapping[str, Sequence[float]],
    config: EquivalenceSettings,
) -> LineResult:
    """Compare deux matières critère par critère. Un critère absent n'est jamais supposé."""
    scores: dict[str, float] = {}
    missing: list[dict[str, str]] = []
    for criterion in CRITERIA:
        a, b = getattr(origin, criterion), getattr(target, criterion)
        side = _missing_side(a, b)
        if side is not None:
            missing.append({"criterion": criterion, "side": side})
        elif criterion in (CONTENT, COMPETENCIES):
            scores[criterion] = round(cosine(vectors[a], vectors[b]), 4)
        else:
            scores[criterion] = round(_ratio(a, b), 4)

    weights = {c: getattr(config, f"weight_{c}") for c in scores}
    total = sum(weights.values())
    score = round(sum(scores[c] * weights[c] for c in scores) / total, 4) if total else None
    warnings = []
    if origin.grade is not None and origin.grade < Decimal(str(config.grade_alert_below)):
        warnings.append("grade_below_threshold")
    return LineResult(
        origin=origin,
        target=target,
        similarity=round(similarity(origin, target, vectors), 4),
        scores=scores,
        missing=missing,
        score=score,
        verdict=_verdict(score, scores, config),
        warnings=warnings,
    )


def _verdict(
    score: float | None, scores: Mapping[str, float], config: EquivalenceSettings
) -> str | None:
    """Verdict proposé ; `None` = impossible à évaluer (ni contenu ni compétences comparables)."""
    if score is None or not {CONTENT, COMPETENCIES} & scores.keys():
        return None
    if score >= config.equivalent_min_score and scores.keys() >= REQUIRED_FOR_EQUIVALENT:
        return "equivalent"
    return "partial" if score >= config.partial_min_score else "not_equivalent"


def compare(
    origins: Sequence[SubjectFacts],
    targets: Sequence[SubjectFacts],
    vectors: Mapping[str, Sequence[float]],
    config: EquivalenceSettings,
) -> ComparisonResult:
    """Correspondances une à une (la plus proche d'abord), puis taux et matières manquantes."""
    candidates = sorted(
        (-similarity(o, t, vectors), i, j)
        for i, o in enumerate(origins)
        for j, t in enumerate(targets)
    )
    pairs: dict[int, int] = {}
    for negative, i, j in candidates:
        if -negative < config.pair_min_similarity:
            break
        if i not in pairs and j not in pairs.values():
            pairs[i] = j

    lines = [
        assess_pair(o, targets[pairs[i]], vectors, config) if i in pairs else LineResult(origin=o)
        for i, o in enumerate(origins)
    ]
    return _summary(lines, targets, config)


def _summary(
    lines: list[LineResult], targets: Sequence[SubjectFacts], config: EquivalenceSettings
) -> ComparisonResult:
    """Taux = crédits obligatoires couverts / crédits obligatoires du périmètre comparé."""
    by_target = {line.target.id: line for line in lines if line.target is not None}
    share = {"equivalent": Decimal(1), "partial": Decimal(str(config.partial_credit_share))}
    total = covered = Decimal(0)
    missing: list[SubjectFacts] = []
    unassessed: list[SubjectFacts] = []
    for target in targets:
        if target.is_elective:
            continue
        credits = target.credits or Decimal(0)
        total += credits
        line = by_target.get(target.id)
        if line is not None and line.verdict is None:
            unassessed.append(target)
        elif line is None or line.verdict == "not_equivalent":
            missing.append(target)
        else:
            covered += credits * share[line.verdict]
    assessed = any(line.verdict is not None for line in by_target.values())
    rate = None
    if total > 0 and (assessed or not by_target):
        rate = (100 * covered / total).quantize(Decimal("0.01"), ROUND_HALF_UP)
    return ComparisonResult(
        lines=lines,
        rate=rate,
        total_credits=total,
        covered_credits=covered,
        missing_subjects=missing,
        unassessed_subjects=unassessed,
    )
