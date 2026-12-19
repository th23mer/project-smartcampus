"""Client de génération de réponses pour un fournisseur compatible Chat Completions."""

import asyncio
import json
import re
from collections.abc import Mapping, Sequence
from dataclasses import dataclass, field
from typing import Any

import httpx

from app.core.config import Settings
from app.core.errors import AppError, ErrorCode


def chat_completion_target(settings: Settings) -> tuple[str, str] | None:
    """Renvoie l'URL de génération et le modèle si la configuration est utilisable."""
    base_url = settings.llm_base_url
    model = settings.llm_model
    if base_url is None or not model or not model.strip():
        return None

    url = str(base_url)
    if base_url.username is not None or base_url.password is not None or "?" in url or "#" in url:
        return None
    return f"{url.rstrip('/')}/chat/completions", model


async def generate_reply(
    settings: Settings,
    turns: Sequence[Mapping[str, str]],
    client: httpx.AsyncClient,
) -> str:
    """Retourne le contenu du premier choix du fournisseur."""
    target = chat_completion_target(settings)
    if target is None:
        raise AppError(ErrorCode.LLM_UNAVAILABLE)
    url, model = target

    request = client.build_request(
        "POST",
        url,
        json={"model": model, "messages": [dict(turn) for turn in turns], "stream": False},
        timeout=settings.llm_timeout_s,
    )
    if settings.llm_api_key is None:
        request.headers.pop("Authorization", None)
    else:
        request.headers["Authorization"] = f"Bearer {settings.llm_api_key.get_secret_value()}"

    try:
        async with asyncio.timeout(settings.llm_timeout_s):
            response = await client.send(request, auth=None, follow_redirects=False)
            response.raise_for_status()
            content = response.json()["choices"][0]["message"]["content"]
    except (TimeoutError, httpx.TimeoutException):
        raise AppError(ErrorCode.LLM_TIMEOUT) from None
    except (httpx.HTTPError, ValueError, KeyError, IndexError, TypeError):
        raise AppError(ErrorCode.LLM_UNAVAILABLE) from None

    if not isinstance(content, str) or not content.strip():
        raise AppError(ErrorCode.LLM_UNAVAILABLE)
    return content


# --- Appels d'outils (SA-62) ---------------------------------------------------------------------

#: Bloc de raisonnement que certains modèles (Qwen3) peuvent laisser en tête de réponse.
_THINK_BLOCK = re.compile(r"^\s*<think>.*?</think>\s*", re.DOTALL)


@dataclass(frozen=True)
class ToolCallRequest:
    """Appel d'outil demandé par le LLM. `arguments` reste le texte JSON brut du fournisseur :
    le registre (`app.agents.registry`) le décode et le valide, jamais ce client."""

    id: str
    name: str
    arguments: str


@dataclass(frozen=True)
class LLMTurn:
    """Un tour de génération : soit du texte, soit des appels d'outils (soit les deux)."""

    content: str | None
    tool_calls: list[ToolCallRequest] = field(default_factory=list)
    finish_reason: str | None = None
    model: str | None = None
    tokens_in: int | None = None
    tokens_out: int | None = None


def _clean_content(content: object) -> str | None:
    if not isinstance(content, str):
        return None
    content = _THINK_BLOCK.sub("", content).strip()
    return content or None


def _parse_tool_calls(raw: object) -> list[ToolCallRequest]:
    if raw is None:
        return []
    if not isinstance(raw, list):
        raise TypeError("tool_calls doit être une liste")
    calls: list[ToolCallRequest] = []
    for index, item in enumerate(raw):
        function = item["function"]
        name = function["name"]
        if not isinstance(name, str) or not name.strip():
            raise ValueError("nom d'outil vide")
        arguments = function.get("arguments", "{}")
        if not isinstance(arguments, str):  # certains serveurs renvoient déjà un objet
            arguments = json.dumps(arguments, ensure_ascii=False)
        call_id = item.get("id")
        calls.append(
            ToolCallRequest(
                id=call_id if isinstance(call_id, str) and call_id else f"call_{index}",
                name=name.strip(),
                arguments=arguments,
            )
        )
    return calls


def _usage(body: Mapping[str, Any], key: str) -> int | None:
    usage = body.get("usage")
    value = usage.get(key) if isinstance(usage, Mapping) else None
    return value if isinstance(value, int) and value >= 0 else None


async def generate_with_tools(
    settings: Settings,
    messages: Sequence[Mapping[str, Any]],
    tools: Sequence[Mapping[str, Any]],
    client: httpx.AsyncClient,
) -> LLMTurn:
    """Un appel Chat Completions avec la liste d'outils autorisés (`tool_choice = auto`).

    Mêmes garanties que `generate_reply` : `LLM_UNAVAILABLE` si la cible est absente ou si la
    réponse est inexploitable (ni texte ni appel d'outil), `LLM_TIMEOUT` au-delà du délai.
    """
    target = chat_completion_target(settings)
    if target is None:
        raise AppError(ErrorCode.LLM_UNAVAILABLE)
    url, model = target

    payload: dict[str, Any] = {
        "model": model,
        "messages": [dict(message) for message in messages],
        "stream": False,
    }
    if tools:
        payload["tools"] = [dict(tool) for tool in tools]
        payload["tool_choice"] = "auto"

    request = client.build_request("POST", url, json=payload, timeout=settings.llm_timeout_s)
    if settings.llm_api_key is None:
        request.headers.pop("Authorization", None)
    else:
        request.headers["Authorization"] = f"Bearer {settings.llm_api_key.get_secret_value()}"

    try:
        async with asyncio.timeout(settings.llm_timeout_s):
            response = await client.send(request, auth=None, follow_redirects=False)
            response.raise_for_status()
            body = response.json()
            choice = body["choices"][0]
            message = choice["message"]
            content = _clean_content(message.get("content"))
            tool_calls = _parse_tool_calls(message.get("tool_calls"))
    except (TimeoutError, httpx.TimeoutException):
        raise AppError(ErrorCode.LLM_TIMEOUT) from None
    except (httpx.HTTPError, ValueError, KeyError, IndexError, TypeError, AttributeError):
        raise AppError(ErrorCode.LLM_UNAVAILABLE) from None

    if content is None and not tool_calls:
        raise AppError(ErrorCode.LLM_UNAVAILABLE)
    finish_reason = choice.get("finish_reason")
    return LLMTurn(
        content=content,
        tool_calls=tool_calls,
        finish_reason=finish_reason if isinstance(finish_reason, str) else None,
        model=model,
        tokens_in=_usage(body, "prompt_tokens"),
        tokens_out=_usage(body, "completion_tokens"),
    )
