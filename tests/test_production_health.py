"""Tests for production health checks and startup environment validation."""

from __future__ import annotations

import pytest
from fastapi.testclient import TestClient

import app.api as api_module
from app.api import app, validate_startup_environment
from app.config import ClientConfigurationError

client = TestClient(app)


def test_health_with_database_and_config_states(monkeypatch):
    monkeypatch.setenv("DATABASE_URL", "postgresql://res_user:secret@db:5432/res_agent")
    monkeypatch.setattr(api_module, "check_database_health", lambda: (True, "connected"))

    ok = client.get("/health")
    assert ok.status_code == 200
    assert ok.json()["status"] == "healthy"
    assert ok.json()["database"] == "connected"

    monkeypatch.setattr(api_module, "check_database_health", lambda: (False, "disconnected"))
    down = client.get("/health")
    assert down.status_code == 503
    assert down.json()["status"] == "unhealthy"
    assert down.json()["database"] == "disconnected"

    monkeypatch.setattr(api_module, "check_database_health", lambda: (True, "connected"))
    monkeypatch.setattr(
        api_module,
        "get_client_config",
        lambda: (_ for _ in ()).throw(ClientConfigurationError("bad yaml")),
    )
    bad_cfg = client.get("/health")
    assert bad_cfg.status_code == 503
    assert bad_cfg.json()["config"] == "error"


def test_startup_validation_requires_database_url_in_production(monkeypatch):
    monkeypatch.setenv("APP_ENV", "production")
    monkeypatch.delenv("DATABASE_URL", raising=False)
    with pytest.raises(RuntimeError, match="DATABASE_URL"):
        validate_startup_environment()


@pytest.mark.anyio
async def test_production_lifespan_fails_fast_when_db_init_fails(monkeypatch):
    monkeypatch.setenv("APP_ENV", "production")
    monkeypatch.setenv("DATABASE_URL", "postgresql://res_user:secret@db:5432/res_agent")
    monkeypatch.setattr(api_module, "wait_for_db", lambda **_kw: True)
    monkeypatch.setattr(
        api_module,
        "init_schema_and_seed",
        lambda: (_ for _ in ()).throw(RuntimeError("schema failure")),
    )

    with pytest.raises(RuntimeError, match="schema failure"):
        async with api_module.lifespan(app):
            pass
