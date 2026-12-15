"""Client de génération de réponses pour un fournisseur compatible Chat Completions."""

import asyncio
from collections.abc import Mapping, Sequence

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
