"""Sondes /health et /health/ready, documentation OpenAPI."""

import os

import httpx
import pytest

from app.services import llm_status
from tests.conftest import build_app, make_settings


def test_health_ok(client):
    r = client.get("/api/v1/health")
    assert r.status_code == 200
    body = r.json()
    assert body["status"] == "ok"
    assert body["version"] == "0.1.0"
    assert body["time"].endswith(("Z", "+00:00"))


def test_ready_without_database_is_503(client):
    r = client.get("/api/v1/health/ready")
    assert r.status_code == 503
    err = r.json()["error"]
    assert err["code"] == "SERVICE_UNAVAILABLE"
    assert err["details"] == {"checks": {"database": "not_configured"}}


def test_ready_unreachable_database_is_503():
    from fastapi.testclient import TestClient

    from app.core import db

    db.get_engine.cache_clear()
    db.get_sessionmaker.cache_clear()
    os.environ["DATABASE_URL"] = "postgresql+asyncpg://u:p@127.0.0.1:1/absente"
    try:
        from app.core.config import get_settings

        get_settings.cache_clear()
        settings = make_settings(database_url=os.environ["DATABASE_URL"], db_ready_timeout_s=1.0)
        with TestClient(build_app(settings)) as c:
            r = c.get("/api/v1/health/ready")
        assert r.status_code == 503
        assert r.json()["error"]["details"] == {"checks": {"database": "unreachable"}}
        assert r.headers["Retry-After"] == "5"
    finally:
        os.environ.pop("DATABASE_URL", None)
        get_settings.cache_clear()
        db.get_engine.cache_clear()
        db.get_sessionmaker.cache_clear()


@pytest.mark.db
def test_ready_with_real_database():
    url = os.environ.get("TEST_DATABASE_URL")
    if not url:
        pytest.skip("TEST_DATABASE_URL non définie")
    from fastapi.testclient import TestClient

    from app.core import db
    from app.core.config import get_settings

    os.environ["DATABASE_URL"] = url
    get_settings.cache_clear()
    db.get_engine.cache_clear()
    db.get_sessionmaker.cache_clear()
    try:
        with TestClient(build_app(make_settings(database_url=url))) as c:
            r = c.get("/api/v1/health/ready")
        assert r.status_code == 200, r.text
        assert r.json() == {"status": "ok", "checks": {"database": "ok"}}
    finally:
        os.environ.pop("DATABASE_URL", None)
        get_settings.cache_clear()
        db.get_engine.cache_clear()
        db.get_sessionmaker.cache_clear()


def test_openapi_in_french(client):
    r = client.get("/api/v1/openapi.json")
    assert r.status_code == 200
    spec = r.json()
    assert spec["info"]["title"] == "SmartCampus AI — API"
    assert "Format d'erreur unique" in spec["info"]["description"]
    assert "/api/v1/health" in spec["paths"]
    assert "ErrorResponse" in spec["components"]["schemas"]
    assert client.get("/docs").status_code == 200


@pytest.mark.parametrize(
    ("status", "body", "expected"),
    [
        (200, {"data": [{"id": "qwen3-14b"}]}, "ok"),
        (200, {"data": []}, "down"),
        (200, ["inattendu"], "down"),
        (404, {}, "down"),
    ],
)
async def test_etat_du_modele(status, body, expected):
    seen = []

    def handler(request: httpx.Request) -> httpx.Response:
        seen.append(str(request.url))
        return httpx.Response(status, json=body)

    settings = make_settings(llm_base_url="https://llm.example/v1", llm_model="qwen3-14b")
    async with httpx.AsyncClient(transport=httpx.MockTransport(handler)) as client:
        assert await llm_status.check(settings, client) == expected
    assert seen == ["https://llm.example/v1/models"]


async def test_etat_du_modele_injoignable():
    def handler(request: httpx.Request) -> httpx.Response:
        raise httpx.ConnectError("refusé", request=request)

    settings = make_settings(llm_base_url="https://llm.example/v1", llm_model="qwen3-14b")
    async with httpx.AsyncClient(transport=httpx.MockTransport(handler)) as client:
        assert await llm_status.check(settings, client) == "down"


async def test_un_seul_appel_au_modele_par_periode(monkeypatch):
    calls = []

    async def fake(settings, client):
        calls.append(1)
        return "ok"

    monkeypatch.setattr(llm_status, "_cache", None)
    monkeypatch.setattr(llm_status, "check", fake)
    settings = make_settings(llm_base_url="https://llm.example/v1", llm_model="qwen3-14b")
    assert [await llm_status.current(settings) for _ in range(3)] == ["ok"] * 3
    assert len(calls) == 1


def test_health_llm_est_public(client, monkeypatch):
    monkeypatch.setattr(llm_status, "_cache", None)
    r = client.get("/api/v1/health/llm")
    assert r.status_code == 200 and r.json() == {"status": "not_configured"}
