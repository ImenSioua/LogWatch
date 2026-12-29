import json
import logging

import pytest

from logwatch import create_app
from logwatch import clients


@pytest.fixture
def client():
    app = create_app({"TESTING": True, "SECRET_KEY": "test"}, run_startup_checks=False)
    return app.test_client()


def test_health(client):
    r = client.get("/health")
    assert r.status_code == 200
    assert r.get_json() == {"status": "ok", "service": "webapp"}


def test_index_redirects_to_login_without_session(client):
    r = client.get("/")
    assert r.status_code == 302 and r.headers["Location"].startswith("/login")


def test_trace_id_generated(client):
    r = client.get("/health")
    assert len(r.headers["X-Trace-Id"]) == 36


def test_trace_id_kept_if_valid(client):
    r = client.get("/health", headers={"X-Trace-Id": "abc-12345678"})
    assert r.headers["X-Trace-Id"] == "abc-12345678"


def test_trace_id_rejected_if_invalid(client):
    r = client.get("/health", headers={"X-Trace-Id": "bad id<script>"})
    assert r.headers["X-Trace-Id"] != "bad id<script>"


def test_404_json(client):
    r = client.get("/nope")
    assert r.status_code == 404
    assert r.get_json()["error"] == "not_found"


def test_405_json(client):
    r = client.post("/health")
    assert r.status_code in (400, 405)  # 400 si CSRF refuse avant


def test_413_json():
    app = create_app({"TESTING": True, "SECRET_KEY": "t", "MAX_CONTENT_LENGTH": 10,
                      "WTF_CSRF_ENABLED": False}, run_startup_checks=False)

    @app.post("/echo")
    def echo():
        from flask import request
        return request.get_data()

    r = app.test_client().post("/echo", data=b"x" * 100)
    assert r.status_code == 413
    assert r.get_json()["error"] == "payload_too_large"


def test_startup_checks_ok_and_failure(monkeypatch, capsys):
    monkeypatch.setattr("logwatch.ensure_all_indexes", lambda: None)
    monkeypatch.setattr("logwatch.check_all", lambda cfg: {
        "redis": {"ok": True, "detail": "PONG"},
        "elasticsearch": {"ok": False, "detail": "ConnectionError"},
        "mongodb": {"ok": True, "detail": "ping"},
    })
    create_app({"TESTING": True, "SECRET_KEY": "t"})  # ne doit pas planter
    msgs = [json.loads(line)["message"] for line in capsys.readouterr().out.splitlines()]
    assert "Connexion redis OK" in msgs
    assert "Connexion elasticsearch impossible" in msgs
    assert "Index MongoDB OK" in msgs


def test_startup_survives_mongodb_index_failure(monkeypatch, capsys):
    monkeypatch.setattr("logwatch.check_all", lambda cfg: {})

    def boom():
        raise RuntimeError("mongo absent")

    monkeypatch.setattr("logwatch.ensure_all_indexes", boom)
    create_app({"TESTING": True, "SECRET_KEY": "t"})  # ne doit pas planter
    msgs = [json.loads(line)["message"] for line in capsys.readouterr().out.splitlines()]
    assert "Creation des index MongoDB impossible" in msgs


def test_check_all_unreachable_never_raises():
    cfg = {"REDIS_HOST": "127.0.0.1", "REDIS_PORT": 1, "REDIS_PASSWORD": "",
           "ELASTICSEARCH_HOST": "http://127.0.0.1:1",
           "MONGO_HOST": "127.0.0.1", "MONGO_PORT": 1, "MONGO_USER": "", "MONGO_PASSWORD": ""}
    res = clients.check_all(cfg)
    assert all(v["ok"] is False for v in res.values())


def test_json_log_format(capsys):
    app = create_app({"TESTING": True, "SECRET_KEY": "t"}, run_startup_checks=False)
    with app.test_request_context("/", headers={"X-Trace-Id": "trace-abcdefgh"}):
        app.preprocess_request()
        logging.getLogger("logwatch").info("hello", extra={"context": {"k": 1}})
    line = capsys.readouterr().out.strip().splitlines()[-1]
    data = json.loads(line)
    assert set(data) >= {"timestamp", "level", "logger", "message", "context", "trace_id"}
    assert data["trace_id"] == "trace-abcdefgh"
    assert data["context"] == {"k": 1}
