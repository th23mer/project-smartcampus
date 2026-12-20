"""Cartes sources des réponses de l'agent (F1, contrat `Citation` de SA-5 §3).

Chaque donnée officielle rendue par un outil porte une carte `source` (`SourceRef`). **Le code** la
relève dans le résultat de l'outil ; le LLM ne produit ni ne choisit aucune source. Repris de
l'agent de Waddah (SA-62).
"""

from __future__ import annotations

from collections.abc import Mapping
from typing import Any

#: Libellés des cartes selon le type de donnée officielle.
SOURCE_TITLES = {
    "fee_schedule": "Grille des frais",
    "admission_condition": "Conditions d'admission",
    "programme": "Fiche formation",
    "speciality": "Fiche spécialité",
    "bridge": "Passerelle officielle",
    "curriculum": "Plan d'études",
    "subject": "Fiche matière",
    "institution": "Établissement",
    "document_version": "Document officiel",
}
STUDENT_CATEGORIES = {"tunisian": "étudiants tunisiens", "foreign": "étudiants étrangers"}
#: Données héritées de l'élément qui contient la source (recommandation, réponse de l'outil).
_INHERITED = ("programme", "academic_year")
#: Fiches générales : citées après les données précises (frais, conditions, passerelles).
_GENERAL = frozenset({"programme", "speciality", "subject", "institution"})
#: Une recherche peut rendre 25 formations : au-delà, les cartes noient la réponse.
MAX_CITATIONS = 8
EXCERPT_MAX_CHARS = 300


def _text(value: Any) -> str | None:
    return value.strip() if isinstance(value, str) and value.strip() else None


def _precision(entity_type: str, owner: Mapping[str, Any], known: Mapping[str, str]) -> list[str]:
    """Ce qui distingue une carte d'une autre du même type, lu dans le résultat de l'outil."""
    if entity_type == "programme":
        parts = [_text(owner.get("name")) or _text(owner.get("programme"))]
    elif entity_type == "fee_schedule":
        category = STUDENT_CATEGORIES.get(str(owner.get("student_category")))
        parts = [known.get("programme"), known.get("academic_year"), category]
    elif entity_type == "admission_condition":
        parts = [known.get("academic_year")]
    else:
        parts = []
    return [p for p in parts if p]


def _citation(
    source: Mapping[str, Any], owner: Mapping[str, Any], known: Mapping[str, str]
) -> dict[str, Any]:
    entity_type = str(source.get("entity_type") or "")
    title = SOURCE_TITLES.get(entity_type, "Source officielle")
    if precision := _precision(entity_type, owner, known):
        title = f"{title} : {', '.join(precision)}"
    excerpt = _text(owner.get("label"))
    if entity_type == "document_version":
        title = _text(owner.get("title")) or title
        excerpt = _text(owner.get("content")) or excerpt
        start, end = owner.get("page_start"), owner.get("page_end")
        if start is not None:
            title += f" · p. {start}"
            if end is not None and end != start:
                title += f"–{end}"
        if section := _text(owner.get("section_path")):
            title += f" · {section}"
    return {
        "kind": "document" if entity_type == "document_version" else "catalogue",
        "title": title,
        "institution": _text(owner.get("institution")),
        "excerpt": excerpt[:EXCERPT_MAX_CHARS] if excerpt else None,
        "source": {"version": None, "valid_from": None, "valid_to": None, **source},
    }


def _key(citation: Mapping[str, Any]) -> tuple[Any, Any]:
    """Une ligne officielle = une carte, quel que soit l'outil qui l'a lue."""
    return citation["source"].get("entity_type"), str(citation["source"]["entity_id"])


def collect_citations(result: Any) -> list[dict[str, Any]]:
    """Cartes des clés `source` et `sources` d'un résultat d'outil, sans doublon, dans l'ordre."""
    found: dict[tuple[Any, Any], dict[str, Any]] = {}

    def walk(node: Any, known: Mapping[str, str]) -> None:
        if isinstance(node, Mapping):
            known = {**known, **{k: v for k in _INHERITED if (v := _text(node.get(k)))}}
            many = node.get("sources")
            for source in [node.get("source"), *(many if isinstance(many, list) else [])]:
                if isinstance(source, Mapping) and source.get("entity_id"):
                    citation = _citation(source, node, known)
                    found.setdefault(_key(citation), citation)
            for child in node.values():
                walk(child, known)
        elif isinstance(node, list):
            for child in node:
                walk(child, known)

    walk(result, {})
    return list(found.values())


def merge_citations(
    current: list[dict[str, Any]], new: list[dict[str, Any]]
) -> list[dict[str, Any]]:
    """Ajoute les cartes d'un nouvel appel d'outil à celles du tour, sans doublon."""
    merged = {_key(c): c for c in current}
    for citation in new:
        merged.setdefault(_key(citation), citation)
    return list(merged.values())


def final_citations(citations: list[dict[str, Any]]) -> list[dict[str, Any]]:
    """Cartes affichées : données précises d'abord, au plus `MAX_CITATIONS`, numérotées S1, S2…"""
    ordered = sorted(citations, key=lambda c: c["source"].get("entity_type") in _GENERAL)
    return [{"id": f"S{i}", **c} for i, c in enumerate(ordered[:MAX_CITATIONS], start=1)]
