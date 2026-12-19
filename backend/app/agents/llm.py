"""Client de génération de réponses pour un fournisseur compatible Chat Completions."""

import asyncio
import json
import re
import time
from collections.abc import Mapping, Sequence
from dataclasses import dataclass, field
from typing import Any

import httpx

from app.core.config import Settings
from app.core.errors import AppError, ErrorCode

#: Raisonnement laissé par certains modèles (Qwen3) en tête de réponse : jamais montré ni analysé.
#: Couvre aussi un bloc non refermé (réponse coupée) et une balise ouvrante retirée par le serveur.
_THINKING = re.compile(
    r"\A\s*(?:<think>.*?(?:</think>|\Z)|(?:(?!<think>).)*?</think>)\s*", re.DOTALL
)


#: Délai de connexion : un serveur injoignable se distingue ainsi d'une réponse trop lente.
CONNECT_TIMEOUT_S = 10


def _clean_content(content: object) -> str | None:
    """Texte utile de la réponse, sans le raisonnement ; `None` s'il n'en reste rien."""
    if not isinstance(content, str):
        return None
    return _THINKING.sub("", content, count=1).strip() or None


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

    text = _clean_content(content)
    if text is None:
        raise AppError(ErrorCode.LLM_UNAVAILABLE)
    return text


@dataclass(frozen=True)
class ToolCallRequest:
    """Appel d'outil demandé par le LLM (format Chat Completions)."""

    id: str
    name: str
    #: Arguments bruts tels que produits par le LLM (chaîne JSON, à valider par le code).
    arguments: str


@dataclass(frozen=True)
class LLMResult:
    """Résultat d'un appel au LLM avec outils : texte et/ou appels d'outils, coût et latence."""

    text: str | None
    tool_calls: list[ToolCallRequest] = field(default_factory=list)
    finish_reason: str | None = None
    tokens_in: int | None = None
    tokens_out: int | None = None
    latency_ms: int = 0
    model: str | None = None


def json_object(text: str) -> dict[str, Any] | None:
    """Premier objet JSON d'une réponse du LLM (avec ou sans texte autour) ; `None` sinon."""
    match = re.search(r"\{.*\}", text, re.DOTALL)
    if not match:
        return None
    try:
        value = json.loads(match.group(0))
    except ValueError:
        return None
    return value if isinstance(value, dict) else None


def _parse_tool_calls(raw: Any) -> list[ToolCallRequest]:
    if not raw:
        return []
    if not isinstance(raw, list):
        raise TypeError("tool_calls doit être une liste")
    calls = []
    for i, item in enumerate(raw):
        function = item["function"]
        arguments = function.get("arguments") or "{}"
        if not isinstance(arguments, str):  # certains serveurs renvoient déjà un objet
            arguments = json.dumps(arguments, ensure_ascii=False)
        calls.append(
            ToolCallRequest(
                id=str(item.get("id") or f"call_{i}"), name=function["name"], arguments=arguments
            )
        )
    return calls


async def chat_with_tools(
    settings: Settings,
    messages: Sequence[Mapping[str, Any]],
    client: httpx.AsyncClient,
    *,
    tools: Sequence[Mapping[str, Any]] | None = None,
    timeout_s: float | None = None,
    response_format: Mapping[str, Any] | None = None,
) -> LLMResult:
    """Envoie `messages` (et les schémas d'outils au format OpenAI) au fournisseur.

    Renvoie le texte et/ou les appels d'outils demandés, les jetons et la latence. Erreurs :
    `LLM_UNAVAILABLE` (configuration absente, erreur du fournisseur, réponse illisible ou vide)
    et `LLM_TIMEOUT` (délai dépassé). Le serveur doit accepter `tools` (llama-server `--jinja`).
    """
    target = chat_completion_target(settings)
    if target is None:
        raise AppError(ErrorCode.LLM_UNAVAILABLE)
    url, model = target
    timeout = (
        settings.llm_timeout_s if timeout_s is None else min(timeout_s, settings.llm_timeout_s)
    )
    if timeout <= 0:
        raise AppError(ErrorCode.LLM_TIMEOUT)

    body: dict[str, Any] = {
        "model": model,
        "messages": [dict(m) for m in messages],
        "stream": False,
    }
    if tools:
        body["tools"] = [dict(t) for t in tools]
        body["tool_choice"] = "auto"
    if response_format is not None:
        body["response_format"] = dict(response_format)

    limits = httpx.Timeout(timeout, connect=min(timeout, CONNECT_TIMEOUT_S))
    request = client.build_request("POST", url, json=body, timeout=limits)
    if settings.llm_api_key is None:
        request.headers.pop("Authorization", None)
    else:
        request.headers["Authorization"] = f"Bearer {settings.llm_api_key.get_secret_value()}"

    started = time.perf_counter()
    try:
        async with asyncio.timeout(timeout):
            response = await client.send(request, auth=None, follow_redirects=False)
            response.raise_for_status()
            payload = response.json()
        choice = payload["choices"][0]
        message = choice["message"]
        content = message.get("content")
        tool_calls = _parse_tool_calls(message.get("tool_calls"))
        usage = payload.get("usage") or {}
    except (TimeoutError, httpx.TimeoutException):
        raise AppError(ErrorCode.LLM_TIMEOUT) from None
    except (httpx.HTTPError, ValueError, KeyError, IndexError, TypeError, AttributeError):
        raise AppError(ErrorCode.LLM_UNAVAILABLE) from None

    text = _clean_content(content)
    if text is None and not tool_calls:
        raise AppError(ErrorCode.LLM_UNAVAILABLE)
    return LLMResult(
        text=text,
        tool_calls=tool_calls,
        finish_reason=choice.get("finish_reason"),
        tokens_in=usage.get("prompt_tokens"),
        tokens_out=usage.get("completion_tokens"),
        latency_ms=int((time.perf_counter() - started) * 1000),
        model=model,
    )
