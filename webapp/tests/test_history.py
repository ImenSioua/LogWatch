"""Tests de GET /api/v1/history (LW-94)."""
from datetime import datetime, timezone

import pytest
from conftest import FakeCollection, FakeRedis, FakeSearchES, login_as, make_hit
from pymongo.errors import ServerSelectionTimeoutError

from logwatch import create_app


def entry(user, text, minute):
    return {"user_id": user, "query_text": text,
            "filters": {"level": ["ERROR"], "service": [], "date_from": None, "date_to": None},
            "results_count": 5, "duration_ms": 12,
            "executed_at": datetime(2026, 12, 28, 10, minute, tzinfo=timezone.utc)}


@pytest.fixture
def app():
    app = create_app({"TESTING": True, "SECRET_KEY": "t", "WTF_CSRF_ENABLED": False}, run_startup_checks=False)
    app.es = FakeSearchES([make_hit(1)], total=1)
    app.extensions["es"] = app.es
    app.extensions["redis"] = FakeRedis()
    app.history = FakeCollection()
    app.extensions["search_history_collection"] = app.history
    app.history.docs.extend([entry("u_test", "a", 1), entry("u_test", "b", 2), entry("u_test", "c", 3),
                             entry("autre", "secret", 4)])
    return app


@pytest.fixture
def client(app):
    client = app.test_client()
    login_as(client, app, role="analyste")
    return client


def test_history_requires_login(app):
    assert app.test_client().get("/api/v1/history").status_code == 401


def test_history_only_mine_newest_first(client):
    body = client.get("/api/v1/history").get_json()
    assert body["total"] == 3
    assert [h["query_text"] for h in body["history"]] == ["c", "b", "a"]
    assert body["history"][0]["executed_at"].startswith("2026-12-28T10:03")
    assert body["history"][0]["filters"]["level"] == ["ERROR"]
    assert "user_id" not in body["history"][0]


def test_history_pagination(client):
    body = client.get("/api/v1/history?page=2&page_size=2").get_json()
    assert body["pages"] == 2 and [h["query_text"] for h in body["history"]] == ["a"]


@pytest.mark.parametrize("query", ["page=0", "page_size=0", "page_size=101", "page=x"])
def test_history_invalid_params(client, query):
    r = client.get(f"/api/v1/history?{query}")
    assert r.status_code == 400


def test_history_mongo_down(client, app):
    def boom(*a, **k):
        raise ServerSelectionTimeoutError("down")
    app.history.count_documents = boom
    r = client.get("/api/v1/history")
    assert r.status_code == 503 and r.get_json()["error"] == "service_unavailable"
