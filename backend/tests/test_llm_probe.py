"""Tests de la sonde LLM via ASGI et un fournisseur LLM remplacé au niveau HTTP."""

import asyncio
import json
from collections.abc import Awaitable, Callable
from functools import partial
from types import SimpleNamespace

import httpx
import pytest

from app.api.v1 import llm_probe
from app.core.config import Settings
from app.core.errors import ErrorCode
from app.main import create_app
from tests.conftest import make_settings

PROBE_PATH = "/api/v1/llm/probe"
PROVIDER_URL = "https://provider.example/v1"
PROVIDER_MODEL = "test-model"
PROVIDER_DETAIL = "internal provider diagnostic"


@pytest.fixture
def probe_settings() -> Settings:
    return make_settings(
        api_prefix="/api/v1",
        llm_probe_enabled=True,
        llm_base_url=PROVIDER_URL,
        llm_model=PROVIDER_MODEL,
        llm_timeout_s=0.05,
    )


@pytest.fixture
def llm_provider(
    monkeypatch: pytest.MonkeyPatch,
) -> Callable[[Callable[[httpx.Request], Awaitable[httpx.Response]]], None]:
    def install(handler: Callable[[httpx.Request], Awaitable[httpx.Response]]) -> None:
        monkeypatch.setattr(
            llm_probe,
            "httpx",
            SimpleNamespace(
                AsyncClient=partial(httpx.AsyncClient, transport=httpx.MockTransport(handler))
            ),
        )

    install(reject_provider_call)
    return install


async def reject_provider_call(request: httpx.Request) -> httpx.Response:
    pytest.fail("Le fournisseur ne devait pas être appelé.")


async def post_probe(settings: Settings, text: str) -> httpx.Response:
    transport = httpx.ASGITransport(app=create_app(settings))
    async with httpx.AsyncClient(transport=transport, base_url="http://testserver") as client:
        return await client.post(PROBE_PATH, json={"text": text})


async def test_probe_success(probe_settings, llm_provider):
    async def provider(request: httpx.Request) -> httpx.Response:
        assert request.method == "POST"
        assert str(request.url) == f"{PROVIDER_URL}/chat/completions"
        assert json.loads(request.content) == {
            "model": PROVIDER_MODEL,
            "messages": [{"role": "user", "content": "Bonjour"}],
            "stream": False,
        }
        return httpx.Response(200, json={"choices": [{"message": {"content": "Bienvenue"}}]})

    llm_provider(provider)
    response = await post_probe(probe_settings, "  Bonjour  ")

    assert response.status_code == 200
    assert response.json() == {"text": "Bienvenue"}


async def test_probe_rejects_blank_text(probe_settings, llm_provider):
    response = await post_probe(probe_settings, "  \t\n ")

    assert response.status_code == 422
    assert response.json()["error"]["code"] == ErrorCode.VALIDATION_ERROR


async def test_probe_timeout(probe_settings, llm_provider):
    async def provider(request: httpx.Request) -> httpx.Response:
        await asyncio.Event().wait()
        pytest.fail("Le délai total devait interrompre l'appel fournisseur.")

    llm_provider(provider)
    async with asyncio.timeout(2):
        response = await post_probe(probe_settings, "Bonjour")

    assert response.status_code == 504
    assert response.json()["error"]["code"] == ErrorCode.LLM_TIMEOUT


async def test_probe_provider_unavailable(probe_settings, llm_provider):
    async def provider(request: httpx.Request) -> httpx.Response:
        return httpx.Response(503, text=PROVIDER_DETAIL)

    llm_provider(provider)
    response = await post_probe(probe_settings, "Bonjour")

    assert response.status_code == 503
    assert response.json()["error"]["code"] == ErrorCode.LLM_UNAVAILABLE
    assert PROVIDER_DETAIL not in response.text


@pytest.mark.parametrize("app_env", ["test", "prod"], ids=["default", "prod-enabled"])
async def test_probe_inaccessible(app_env, monkeypatch, llm_provider):
    monkeypatch.delenv("LLM_PROBE_ENABLED", raising=False)
    options = {"llm_probe_enabled": True} if app_env == "prod" else {}
    settings = make_settings(app_env=app_env, api_prefix="/api/v1", **options)

    response = await post_probe(settings, "Bonjour")

    assert response.status_code == 404
