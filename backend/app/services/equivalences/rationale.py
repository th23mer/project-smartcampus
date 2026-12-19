"""Justification d'une correspondance, rédigée par le LLM à partir des faits calculés (SA-71).

Le LLM ne calcule rien et ne décide rien. Une justification qui cite un nombre absent des faits
est écartée : la ligne est alors affichée sans justification, jamais avec un texte de repli.
"""

from __future__ import annotations

import re
from typing import Any

import httpx

from app.agents.llm import LLMResult, chat_with_tools, json_object
from app.agents.prompts import load_prompt, render_prompt
from app.core.config import Settings
from app.services.equivalences.comparison import LineResult, SubjectFacts
from app.services.equivalences.queue import LlmOutputError

PROMPT_VERSION = "equivalence_rationale_v1"
SYSTEM_PROMPT = "equivalence/rationale_v1_system.txt"
USER_PROMPT = "equivalence/rationale_v1_user.txt"
MAX_CHARS = 800

_NUMBER = re.compile(r"\d+(?:[.,]\d+)?")
RESPONSE_FORMAT: dict[str, Any] = {
    "type": "json_schema",
    "json_schema": {
        "name": "equivalence_rationale",
        "schema": {
            "type": "object",
            "properties": {"rationale": {"type": "string"}},
            "required": ["rationale"],
            "additionalProperties": False,
        },
    },
}
_UNKNOWN = "non renseigné"
_VERDICTS = {
    "equivalent": "équivalente",
    "partial": "partiellement équivalente",
    "not_equivalent": "non équivalente",
    None: "impossible à évaluer (critères manquants)",
}
_CRITERIA = {
    "content": "contenus",
    "competencies": "compétences",
    "credits": "crédits",
    "hours": "volume horaire",
}


def _facts(subject: SubjectFacts) -> dict[str, Any]:
    return {
        "name": subject.name,
        "content": subject.content or _UNKNOWN,
        "competencies": subject.competencies or _UNKNOWN,
        "credits": _UNKNOWN if subject.credits is None else subject.credits.normalize(),
        "hours": _UNKNOWN if subject.hours is None else subject.hours.normalize(),
    }


def user_message(line: LineResult) -> str:
    assert line.target is not None
    origin, target = _facts(line.origin), _facts(line.target)
    values = {f"origin_{k}": _plain(v) for k, v in origin.items()}
    values |= {f"target_{k}": _plain(v) for k, v in target.items()}
    values["scores"] = (
        ", ".join(f"{_CRITERIA[c]} {round(s * 100)} %" for c, s in line.scores.items()) or "aucun"
    )
    values["missing"] = ", ".join(_CRITERIA[m["criterion"]] for m in line.missing) or "aucun"
    values["verdict"] = _VERDICTS[line.verdict]
    return render_prompt(USER_PROMPT, values)


def _plain(value: Any) -> str:
    """Décimal sans notation scientifique (`Decimal('6E+1')` → « 60 »)."""
    return value if isinstance(value, str) else f"{value:f}"


def grounded(text: str, facts: str) -> bool:
    """Vrai si chaque nombre du texte est présent dans les faits transmis."""

    def numbers(value: str) -> set[float]:
        return {float(n.replace(",", ".")) for n in _NUMBER.findall(value)}

    return numbers(text) <= numbers(facts)


async def write_rationale(
    settings: Settings, http: httpx.AsyncClient, line: LineResult
) -> tuple[str | None, LLMResult]:
    """Texte vérifié (ou `None` s'il n'est pas fondé sur les faits) et appel au LLM."""
    facts = user_message(line)
    answer = await chat_with_tools(
        settings,
        [
            {"role": "system", "content": load_prompt(SYSTEM_PROMPT)},
            {"role": "user", "content": facts},
        ],
        http,
        response_format=RESPONSE_FORMAT,
    )
    data = json_object(answer.text or "")
    if data is None or not isinstance(data.get("rationale"), str):
        raise LlmOutputError("Réponse du LLM hors du format demandé (justification).")
    text = " ".join(data["rationale"].split())
    if not text or len(text) > MAX_CHARS or not grounded(text, facts):
        return None, answer
    return text, answer
