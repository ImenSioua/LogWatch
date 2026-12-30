"""Tests de la limitation de debit (LW-101)."""
import pytest
from conftest import FakeCollection, FakeRedis, FakeSearchES, login_as, make_hit
from redis.exceptions import ConnectionError as RedisConnectionError

from logwatch import create_app


@pytest.fixture
def app():
    app = create_app({"TESTING": True, "SECRET_KEY": "t", "WTF_CSRF_ENABLED": False, "RATE_LIMIT_PER_MIN": 3},
                     run_startup_checks=False)
    app.es = FakeSearchES([make_hit(1)], total=1)
    app.extensions["es"] = app.es
    app.extensions["redis"] = FakeRedis()
    app.extensions["files_collection"] = FakeCollection()
    app.extensions["search_history_collection"] = FakeCollection()
    return app


@pytest.fixture
def client(app):
    client = app.test_client()
    login_as(client, app)
    return client


def test_requests_under_the_limit_pass_with_headers(client):
    resp = client.get("/api/v1/files")
    assert resp.status_code == 200
    assert resp.headers["X-RateLimit-Limit"] == "3"
    assert resp.headers["X-RateLimit-Remaining"] == "2"


def test_request_over_the_limit_gets_429(client):
    for _ in range(3):
        assert client.get("/api/v1/files").status_code == 200
    resp = client.get("/api/v1/files")
    assert resp.status_code == 429
    assert resp.get_json()["error"] == "rate_limited"
    assert 1 <= int(resp.headers["Retry-After"]) <= 60
    assert resp.headers["X-RateLimit-Remaining"] == "0"


def test_limit_is_shared_by_all_api_routes(client):
    client.get("/api/v1/files")
    client.get("/search?q=a")
    client.get("/api/v1/files")
    assert client.get("/search?q=a").status_code == 429


def test_each_user_has_its_own_counter(app, client):
    for _ in range(4):
        client.get("/api/v1/files")
    other = app.test_client()
    other.set_cookie("logwatch_sid", "t" * 32)
    assert other.get("/api/v1/files").status_code in (200, 401)  # pas 429 : compteur separe


def test_pages_docs_and_health_are_not_limited(client):
    for _ in range(6):
        assert client.get("/health").status_code == 200
        assert client.get("/api/openapi.json").status_code == 200
        assert client.get("/api/docs").status_code == 200


def test_disabled_when_limit_is_zero(app, client):
    app.config["RATE_LIMIT_PER_MIN"] = 0
    for _ in range(6):
        assert client.get("/api/v1/files").status_code == 200


def test_requests_pass_when_redis_counter_fails(app, client):
    def broken(key):
        raise RedisConnectionError("redis indisponible")

    app.extensions["redis"].incr = broken
    for _ in range(5):
        assert client.get("/api/v1/files").status_code == 200
