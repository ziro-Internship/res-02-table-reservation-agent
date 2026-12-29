"""Day 16 tests for PostgreSQL health check, idempotent seeding, and Docker config."""

from pathlib import Path
from unittest.mock import MagicMock

import yaml
from fastapi.testclient import TestClient

from app import db as db_module
from app.api import app

ROOT = Path(__file__).resolve().parents[1]


def test_health_with_mocked_postgres_connected_and_disconnected(monkeypatch):
    client = TestClient(app)

    monkeypatch.setenv("DATABASE_URL", "postgresql://res_user:secret@db:5432/res_agent")
    monkeypatch.setattr("app.api.check_database_health", lambda: (True, "connected"))
    ok_resp = client.get("/health")
    assert ok_resp.status_code == 200
    assert ok_resp.json() == {
        "status": "healthy",
        "application": "RES-02 Table Reservation Agent",
        "database": "connected",
    }

    monkeypatch.setattr("app.api.check_database_health", lambda: (False, "disconnected"))
    bad_resp = client.get("/health")
    assert bad_resp.status_code == 503
    assert bad_resp.json()["status"] == "unhealthy"
    assert bad_resp.json()["database"] == "disconnected"
    assert "secret" not in bad_resp.text


def test_init_schema_and_seed_idempotent_calls(monkeypatch):
    monkeypatch.setenv("DATABASE_URL", "postgresql://res_user:secret@db:5432/res_agent")

    fake_cursor = MagicMock()
    fake_cursor.rowcount = 1
    fake_conn = MagicMock()
    fake_conn.__enter__.return_value = fake_conn
    fake_conn.cursor.return_value.__enter__.return_value = fake_cursor

    monkeypatch.setattr(db_module.psycopg, "connect", lambda *_args, **_kwargs: fake_conn)

    counts = db_module.init_schema_and_seed()
    assert counts["tables_inserted"] == 50
    assert counts["reservations_inserted"] == 200
    fake_conn.commit.assert_called_once()


def test_dockerignore_excludes_env_and_local_artifacts():
    ignore_lines = {
        line.strip()
        for line in (ROOT / ".dockerignore").read_text(encoding="utf-8").splitlines()
        if line.strip() and not line.strip().startswith("#")
    }
    for required in {".env", ".env.*", ".git/", ".venv/", "__pycache__/", ".pytest_cache/"}:
        assert required in ignore_lines


def test_dockerfile_and_compose_static_configuration():
    dockerfile_text = (ROOT / "Dockerfile").read_text(encoding="utf-8")
    assert "FROM python:3.12-slim" in dockerfile_text
    assert "USER appuser" in dockerfile_text
    assert "EXPOSE 8000" in dockerfile_text
    assert 'CMD ["uvicorn", "app.api:app", "--host", "0.0.0.0", "--port", "8000"]' in dockerfile_text

    compose = yaml.safe_load((ROOT / "docker-compose.yml").read_text(encoding="utf-8"))
    assert set(compose["services"].keys()) == {"db", "web"}
    assert compose["services"]["db"]["image"] == "postgres:15-alpine"
    assert "postgres_data" in compose["volumes"]
    assert compose["services"]["web"]["depends_on"]["db"]["condition"] == "service_healthy"
    assert "@db:5432/" in compose["services"]["web"]["environment"]["DATABASE_URL"]
