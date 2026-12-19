"""Normalisation des arguments d'outils proposés par le LLM (SA-62).

Mesure du 19/12 (Qwen3-14B, 20 questions) : le modèle choisit presque toujours le bon outil,
mais écrit parfois les valeurs autrement que le schéma (« sciences expérimentales » au lieu de
`sciences_experimentales`, « technique », `IIT-PREPA` au lieu de `PREPA`). Ces appels étaient
rejetés (`INVALID_ARGUMENTS` / `NOT_FOUND`) alors que l'intention était claire.

Ce module corrige **uniquement l'écriture** des valeurs, avant la validation Pydantic :
casse, accents, espaces et quelques synonymes courants (fonctions pures). Il ne devine rien :
une valeur qu'il ne reconnaît pas est laissée telle quelle, et la validation la rejette comme
avant. Seul `resolve_programme_code` lit la base : il retire un préfixe d'établissement
(`IIT-PREPA` → `PREPA`) seulement si le code complet n'existe pas, que le préfixe est le code
d'un établissement et que le reste est le code d'une formation.
"""

from __future__ import annotations

import re
import unicodedata
from typing import Any

from sqlalchemy import select
from sqlalchemy.ext.asyncio import AsyncSession

from app.models import Institution, Programme
from app.models.enums import BAC_SECTION, BAC_SUBJECT_KEY

_CODE_FIELDS = ("programme_code", "speciality_code")

#: Synonymes de séries du bac (après passage en clé : minuscules, sans accents, `_`).
_SECTION_SYNONYMS = {
    "math": "mathematiques",
    "maths": "mathematiques",
    "mathematique": "mathematiques",
    "sciences": "sciences_experimentales",
    "science": "sciences_experimentales",
    "sciences_exp": "sciences_experimentales",
    "sciences_experimentale": "sciences_experimentales",
    "experimentales": "sciences_experimentales",
    "sc_exp": "sciences_experimentales",
    "technique": "sciences_techniques",
    "techniques": "sciences_techniques",
    "sciences_technique": "sciences_techniques",
    "informatique": "sciences_informatique",
    "info": "sciences_informatique",
    "sciences_informatiques": "sciences_informatique",
    "economie": "economie_gestion",
    "eco": "economie_gestion",
    "gestion": "economie_gestion",
    "eco_gestion": "economie_gestion",
    "economie_et_gestion": "economie_gestion",
    "lettre": "lettres",
    "sports": "sport",
}

_SUBJECT_SYNONYMS = {
    "math": "mathematiques",
    "maths": "mathematiques",
    "mathematique": "mathematiques",
    "physique_chimie": "physique",
    "sciences_physiques": "physique",
    "svt": "sciences_vie_terre",
    "sciences_naturelles": "sciences_vie_terre",
    "info": "informatique",
    "algo": "algorithmique_programmation",
    "algorithmique": "algorithmique_programmation",
    "histoire_geo": "histoire_geographie",
    "philo": "philosophie",
    "sport": "education_physique",
}

_GRADE_FIELDS = ("bac_average", "last_year_average", "cycle_average")


def _key(value: str) -> str:
    """« Sciences Expérimentales » → `sciences_experimentales`."""
    text = unicodedata.normalize("NFKD", value)
    text = "".join(c for c in text if not unicodedata.combining(c)).lower().strip()
    return re.sub(r"[^a-z0-9]+", "_", text).strip("_")


def normalize_code(value: Any) -> Any:
    """` lic info `, `lic_info` → `LIC-INFO`."""
    if not isinstance(value, str):
        return value
    return re.sub(r"[\s_]+", "-", value.strip().upper())


def normalize_bac_section(value: Any) -> Any:
    if not isinstance(value, str):
        return value
    key = _key(value)
    key = re.sub(r"^bac_", "", key)
    if key in BAC_SECTION:
        return key
    return _SECTION_SYNONYMS.get(key, value)


def normalize_subject(value: Any) -> Any:
    if not isinstance(value, str):
        return value
    key = _key(value)
    if key in BAC_SUBJECT_KEY:
        return key
    return _SUBJECT_SYNONYMS.get(key, value)


def normalize_grade(value: Any) -> Any:
    """« 12,5 » → « 12.5 » ; les nombres restent des nombres."""
    if isinstance(value, str):
        return value.strip().replace(",", ".")
    return value


def _normalize_profile(profile: dict[str, Any]) -> dict[str, Any]:
    out = dict(profile)
    if "bac_section" in out:
        out["bac_section"] = normalize_bac_section(out["bac_section"])
    for name in _GRADE_FIELDS:
        if name in out:
            out[name] = normalize_grade(out[name])
    grades = out.get("subject_grades")
    if isinstance(grades, dict):
        out["subject_grades"] = {
            normalize_subject(k): normalize_grade(v) for k, v in grades.items()
        }
    return out


def normalize_arguments(arguments: dict[str, Any]) -> dict[str, Any]:
    """Renvoie une copie des arguments avec l'écriture des valeurs corrigée."""
    out = dict(arguments)
    for name in _CODE_FIELDS:
        if name in out:
            out[name] = normalize_code(out[name])
    if isinstance(out.get("profile"), dict):
        out["profile"] = _normalize_profile(out["profile"])
    return out


async def resolve_programme_code(
    session: AsyncSession, arguments: dict[str, Any]
) -> dict[str, Any]:
    """`IIT-PREPA` → `PREPA` quand `IIT-PREPA` n'existe pas mais `IIT` et `PREPA` existent."""
    code = arguments.get("programme_code")
    if not isinstance(code, str) or "-" not in code:
        return arguments
    prefix, rest = code.split("-", 1)
    if not rest:
        return arguments
    known = set(
        (
            await session.scalars(select(Programme.code).where(Programme.code.in_([code, rest])))
        ).all()
    )
    if code in known or rest not in known:
        return arguments
    institution = await session.scalar(select(Institution.id).where(Institution.code == prefix))
    if institution is None:
        return arguments
    return {**arguments, "programme_code": rest}
