"""État du serveur du modèle, pour le voyant de l'interface.

Le serveur (llama.cpp sur Colab) peut s'arrêter à tout moment. On lit la liste de ses modèles, sans
rien générer. Le résultat est gardé quelques secondes : la route est publique et chaque page ouverte
l'appelle, le serveur ne reçoit donc qu'un appel par période.
"""

from __future__ import annotations

import asyncio
import time
from typing import Literal

import httpx

from app.agents.llm import chat_completion_target
from app.core.config import Settings

LlmState = Literal["ok", "down", "not_configured"]
CHECK_TIMEOUT_S = 4
CACHE_TTL_S = 15

_cache: tuple[str, float, LlmState] | None = None
_lock = asyncio.Lock()


async def check(settings: Settings, client: httpx.AsyncClient) -> LlmState:
    """Interroge `/models` ; toute réponse inattendue compte comme « arrêté »."""
    target = chat_completion_target(settings)
    if target is None:
        return "not_configured"
    url = target[0].removesuffix("/chat/completions") + "/models"
    key = settings.llm_api_key
    headers = {"Authorization": f"Bearer {key.get_secret_value()}"} if key else {}
    try:
        async with asyncio.timeout(CHECK_TIMEOUT_S):
            response = await client.get(url, headers=headers, follow_redirects=False)
        response.raise_for_status()
        return "ok" if response.json().get("data") else "down"
    except (TimeoutError, httpx.HTTPError, ValueError, AttributeError):
        return "down"


async def current(settings: Settings) -> LlmState:
    global _cache
    source = str(settings.llm_base_url)
    async with _lock:
        if _cache and _cache[0] == source and time.monotonic() - _cache[1] < CACHE_TTL_S:
            return _cache[2]
        async with httpx.AsyncClient() as client:
            state = await check(settings, client)
        _cache = (source, time.monotonic(), state)
        return state
