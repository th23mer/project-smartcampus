"""SA-54 : contrôler les références de la réponse sur les seuls passages du tour."""

from __future__ import annotations

import json
from dataclasses import dataclass, field
from typing import Any

from pydantic import BaseModel, ConfigDict, Field, ValidationError

from app.agents.citations import collect_citations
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

    def resolve(self, text: str) -> tuple[str, list[dict[str, Any]]]:
        if self.unavailable and not self.passages:
            return load_prompt("documentary_unavailable_fr.txt"), []
        try:
            answer = DocumentaryAnswer.model_validate(json_object(text))
        except ValidationError:
            return load_prompt("documentary_abstention_fr.txt"), []
        if (
            not answer.sufficient
            or not answer.chunk_ids
            or not self.passages.keys() >= set(answer.chunk_ids)
        ):
            return load_prompt("documentary_abstention_fr.txt"), []
        selected = [self.passages[key] for key in answer.chunk_ids]
        return answer.answer, collect_citations(selected)
