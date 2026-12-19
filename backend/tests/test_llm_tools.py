"""Tests de `generate_with_tools` (SA-62) avec un fournisseur simulé."""

import asyncio
import json
from typing import Any

import httpx
import pytest

from app.agents.llm import generate_with_tools
from app.core.config import Settings
from app.core.errors import AppError, ErrorCode
from tests.conftest import make_settings

PROVIDER_URL = "https://provider.example/v1"
PROVIDER_MODEL = "test-model"
TOOLS = [
    {
        "type": "function",
        "function": {
            "name": "get_fees",
            "description": "Frais officiels.",
            "parameters": {"type": "object", "properties": {"academic_year": {"type": "string"}}},
        },
    }
]
MESSAGES = [{"role": "user", "content": "Combien coûte la 1re année ?"}]


def settings(**overrides: Any) -> Settings:
    values: dict[str, Any] = {
        "llm_base_url": PROVIDER_URL,
        "llm_model": PROVIDER_MODEL,
        "llm_timeout_s": 0.5,
    }
    values.update(overrides)
    return make_settings(**values)


def completion(message: dict[str, Any], **extra: Any) -> dict[str, Any]:
    return {
        "choices": [{"message": message, "finish_reason": extra.pop("finish", "stop")}],
        **extra,
    }


async def call(
    handler: Any, *, config: Settings | None = None, tools: list[dict[str, Any]] | None = None
) -> Any:
    transport = httpx.MockTransport(handler)
    async with httpx.AsyncClient(transport=transport) as client:
        return await generate_with_tools(
            config or settings(), MESSAGES, TOOLS if tools is None else tools, client
        )


async def test_sends_tools_and_parses_tool_calls() -> None:
    seen: dict[str, Any] = {}

    def handler(request: httpx.Request) -> httpx.Response:
        seen.update(json.loads(request.content))
        seen["url"] = str(request.url)
        seen["auth"] = request.headers.get("Authorization")
        return httpx.Response(
            200,
            json=completion(
                {
                    "content": None,
                    "tool_calls": [
                        {
                            "id": "call_a",
                            "type": "function",
                            "function": {
                                "name": "get_fees",
                                "arguments": '{"academic_year": "2026-2027"}',
                            },
                        }
                    ],
                },
                finish="tool_calls",
                usage={"prompt_tokens": 120, "completion_tokens": 18},
            ),
        )

    turn = await call(handler)

    assert seen["url"] == f"{PROVIDER_URL}/chat/completions"
    assert seen["model"] == PROVIDER_MODEL
    assert seen["tools"] == TOOLS
    assert seen["tool_choice"] == "auto"
    assert seen["stream"] is False
    assert seen["auth"] is None
    assert turn.content is None
    assert [(c.id, c.name, c.arguments) for c in turn.tool_calls] == [
        ("call_a", "get_fees", '{"academic_year": "2026-2027"}')
    ]
    assert turn.finish_reason == "tool_calls"
    assert (turn.model, turn.tokens_in, turn.tokens_out) == (PROVIDER_MODEL, 120, 18)


async def test_text_answer_without_tools_in_request() -> None:
    seen: dict[str, Any] = {}

    def handler(request: httpx.Request) -> httpx.Response:
        seen.update(json.loads(request.content))
        return httpx.Response(200, json=completion({"content": "Bonjour !"}))

    turn = await call(handler, tools=[])

    assert "tools" not in seen and "tool_choice" not in seen
    assert turn.content == "Bonjour !"
    assert turn.tool_calls == []
    assert turn.tokens_in is None


async def test_think_block_is_removed() -> None:
    def handler(request: httpx.Request) -> httpx.Response:
        return httpx.Response(
            200, json=completion({"content": "<think>je réfléchis</think>\n\nBonjour !"})
        )

    assert (await call(handler)).content == "Bonjour !"


async def test_arguments_given_as_object_are_serialized() -> None:
    def handler(request: httpx.Request) -> httpx.Response:
        return httpx.Response(
            200,
            json=completion(
                {
                    "content": "",
                    "tool_calls": [
                        {"function": {"name": "get_fees", "arguments": {"academic_year": "x"}}}
                    ],
                }
            ),
        )

    turn = await call(handler)
    assert turn.tool_calls[0].id == "call_0"
    assert json.loads(turn.tool_calls[0].arguments) == {"academic_year": "x"}


async def test_api_key_is_sent_as_bearer() -> None:
    seen: dict[str, Any] = {}

    def handler(request: httpx.Request) -> httpx.Response:
        seen["auth"] = request.headers.get("Authorization")
        return httpx.Response(200, json=completion({"content": "ok"}))

    await call(handler, config=settings(llm_api_key="secret-key"))
    assert seen["auth"] == "Bearer secret-key"


@pytest.mark.parametrize(
    "body",
    [
        completion({"content": "   "}),
        completion({"content": None, "tool_calls": []}),
        completion({"content": None, "tool_calls": [{"function": {"name": ""}}]}),
        completion({"content": None, "tool_calls": "get_fees"}),
        {"choices": []},
        {"unexpected": True},
    ],
)
async def test_unusable_answer_is_llm_unavailable(body: dict[str, Any]) -> None:
    def handler(request: httpx.Request) -> httpx.Response:
        return httpx.Response(200, json=body)

    with pytest.raises(AppError) as exc:
        await call(handler)
    assert exc.value.code == ErrorCode.LLM_UNAVAILABLE


async def test_http_error_is_llm_unavailable() -> None:
    def handler(request: httpx.Request) -> httpx.Response:
        return httpx.Response(500, json={"error": "boom"})

    with pytest.raises(AppError) as exc:
        await call(handler)
    assert exc.value.code == ErrorCode.LLM_UNAVAILABLE


async def test_slow_provider_is_llm_timeout() -> None:
    async def handler(request: httpx.Request) -> httpx.Response:
        await asyncio.sleep(1)
        return httpx.Response(200, json=completion({"content": "trop tard"}))

    with pytest.raises(AppError) as exc:
        await call(handler, config=settings(llm_timeout_s=0.05))
    assert exc.value.code == ErrorCode.LLM_TIMEOUT


async def test_missing_configuration_is_llm_unavailable() -> None:
    def handler(request: httpx.Request) -> httpx.Response:
        pytest.fail("Le fournisseur ne devait pas être appelé.")

    with pytest.raises(AppError) as exc:
        await call(handler, config=make_settings(llm_base_url=None, llm_model=None))
    assert exc.value.code == ErrorCode.LLM_UNAVAILABLE
