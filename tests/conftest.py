"""Fixtures: cada teste usa um banco SQLite temporário e uma data 'hoje' fixa."""
from datetime import date

import pytest
from fastapi.testclient import TestClient

from app.config import Settings
from app.main import create_app, get_today

FIXED_TODAY = date(2026, 10, 15)


def make_settings(tmp_path, **overrides) -> Settings:
    values = dict(
        db_path=str(tmp_path / "teste.db"),
        rate_read=100_000, rate_write=100_000, rate_heavy=100_000,
        allowed_hosts=("testserver", "localhost", "127.0.0.1"),
    )
    values.update(overrides)
    return Settings(**values)


def build_client(tmp_path, raise_exceptions=True, **overrides):
    app = create_app(make_settings(tmp_path, **overrides))
    app.dependency_overrides[get_today] = lambda: FIXED_TODAY
    return TestClient(app, raise_server_exceptions=raise_exceptions)


@pytest.fixture
def client(tmp_path):
    with build_client(tmp_path) as test_client:
        yield test_client


def conta(**overrides) -> dict:
    data = {
        "name": "Internet residencial", "amount": 109.90, "category": "Serviços",
        "due_date": "2026-11-10", "recurrence": "monthly", "notes": "Plano de fibra",
    }
    data.update(overrides)
    return data
