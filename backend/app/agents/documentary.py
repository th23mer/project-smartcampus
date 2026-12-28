"""SA-54 : contrôler les références de la réponse sur les seuls passages du tour."""

from __future__ import annotations

import json
from dataclasses import dataclass, field
from typing import Any

from pydantic import BaseModel, ConfigDict, Field, ValidationError

from app.agents.citations import collect_citations, merge_citations
from app.agents.llm import json_object
from app.agents.prompts import load_prompt


class DocumentaryAnswer(BaseModel):
    model_config = ConfigDict(extra="forbid", strict=True, str_strip_whitespace=True)

    answer: str = Field(min_length=1)
    sufficient: bool
    chunk_ids: list[str]


RESPONSE_FORMAT = {
    "type": "json_schema",
    "json_schema": {"name": "documentary_answer", "schema": DocumentaryAnswer.model_json_schema()},
}


def parse_answer(text: str) -> DocumentaryAnswer | None:
    """Réponse au format demandé, sinon `None`."""
    try:
        return DocumentaryAnswer.model_validate(json_object(text))
    except ValidationError:
        return None


@dataclass
class DocumentContext:
    passages: dict[str, dict[str, Any]] = field(default_factory=dict)
    unavailable: bool = False

    @classmethod
    def from_messages(cls, messages: list[dict[str, Any]]) -> DocumentContext | None:
        """Les messages tool contiennent le JSON après réduction à la taille autorisée."""
        context = None
        for message in messages:
            if message["role"] != "tool" or message.get("name") != "search_documents":
                continue
            result = json.loads(message["content"])
            if result.get("ok"):
                context = context or cls()
                for passage in result["data"]["results"]:
                    context.passages[passage["chunk_id"]] = passage
            elif result.get("code") in {"SERVICE_UNAVAILABLE", "INTERNAL_ERROR", "TOOL_DISABLED"}:
                context = context or cls()
                context.unavailable = True
        return context

    def needs_format(self, text: str, others: list[dict[str, Any]]) -> bool:
        """Vrai si remettre la réponse en forme peut éviter une abstention ou du JSON affiché."""
        if parse_answer(text) is not None:
            return False
        return bool(self.passages) or bool(others and "{" in text)

    def resolve(
        self, text: str, others: list[dict[str, Any]]
    ) -> tuple[str, list[dict[str, Any]], bool]:
        """Texte affiché, cartes sources et réponse fondée ou non.

        `others` : cartes des autres outils du tour (frais, catalogue…). Elles suffisent à garder
        une réponse sans passage ; une référence inconnue, elle, invalide toujours la réponse.
        """
        answer = parse_answer(text)
        if answer is None:
            # Texte libre : gardé si un autre outil le soutient, jamais s'il contient du JSON.
            if others and text.strip() and "{" not in text:
                return text, others, not self.passages
            return self._abstain()
        if not self.passages.keys() >= set(answer.chunk_ids):
            return self._abstain()
        if answer.sufficient and answer.chunk_ids:
            selected = collect_citations([self.passages[key] for key in answer.chunk_ids])
            return answer.answer, merge_citations(selected, others), True
        if others:
            return answer.answer, others, answer.sufficient
        return self._abstain()

    def _abstain(self) -> tuple[str, list[dict[str, Any]], bool]:
        down = self.unavailable and not self.passages
        name = "documentary_unavailable_fr.txt" if down else "documentary_abstention_fr.txt"
        return load_prompt(name), [], False
