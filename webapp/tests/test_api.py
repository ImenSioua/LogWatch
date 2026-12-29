from datetime import datetime, timezone

import pytest
from conftest import FakeCollection, FakeRedis, FakeSearchES, login_as, make_hit
from elasticsearch import ConnectionError as EsConnectionError
from pymongo.errors import ServerSelectionTimeoutError

from logwatch import create_app

STATS_AGGS = {
    "today": {"doc_count": 12},
    "errors": {"doc_count": 134},
    "by_level": {"buckets": [{"key": "INFO", "doc_count": 600}, {"key": "ERROR", "doc_count": 120},
                             {"key": "CRITICAL", "doc_count": 14}]},
    "recent": {"doc_count": 40, "per_day": {"buckets": [
        {"key_as_string": "2026-12-26", "doc_count": 25}, {"key_as_string": "2026-12-27", "doc_count": 12}]}},
}


def utc(day, hour=10):
    return datetime(2026, 12, day, hour, tzinfo=timezone.utc)


def file_doc(name, day, status="indexed", size=1000, logs=5):
    return {"file_id": f"id-{name}", "original_name": name, "file_type": "csv", "size_bytes": size,
            "rows_total": logs, "status": status, "logs_count": logs, "error_message": None,
            "uploaded_by": "u_test", "uploaded_at": utc(day)}


@pytest.fixture
def app():
    app = create_app({"TESTING": True, "SECRET_KEY": "t", "WTF_CSRF_ENABLED": False}, run_startup_checks=False)
    app.es = FakeSearchES([make_hit(1, "ERROR", "api"), make_hit(2)], total=120, aggregations=STATS_AGGS)
    app.extensions["es"] = app.es
    app.extensions["redis"] = FakeRedis()
    app.files = FakeCollection()
    app.extensions["files_collection"] = app.files
    app.history = FakeCollection()
    app.extensions["search_history_collection"] = app.history
    return app


@pytest.fixture
def client(app):
    client = app.test_client()
    login_as(client, app, role="analyste")  # tous les roles ont acces en lecture
    return client


# ---------- acces ----------

@pytest.mark.parametrize("path", ["/api/v1/logs", "/api/v1/logs/abc", "/api/v1/files", "/api/v1/stats", "/api/v1/services"])
def test_api_requires_login(app, path):
    r = app.test_client().get(path)
    assert r.status_code == 401 and r.get_json()["error"] == "not_authenticated"


# ---------- /api/v1/logs ----------

def test_logs_list_is_paginated_like_search(client, app):
    r = client.get("/api/v1/logs?level=ERROR&page=2")
    body = r.get_json()
    assert r.status_code == 200
    assert body["total"] == 120 and body["page"] == 2 and body["page_size"] == 50 and body["pages"] == 3
    assert body["results"][0] == {"id": "id1", "timestamp": "2026-12-26T10:00:01Z", "level": "ERROR",
                                  "service": "api", "message": "message 1"}
    assert app.es.calls[0]["from_"] == 50 and app.history.docs == []  # pas d'historique via l'API


def test_logs_list_rejects_bad_params(client):
    r = client.get("/api/v1/logs?level=FATAL")
    assert r.status_code == 400 and r.get_json()["error"] == "invalid_level"


def test_logs_list_when_elasticsearch_down(client, app):
    app.es.fail = EsConnectionError("down")
    r = client.get("/api/v1/logs")
    assert r.status_code == 503 and r.get_json()["error"] == "service_unavailable"


# ---------- /api/v1/logs/<id> ----------

def test_log_detail(client, app):
    hit = make_hit(1, "ERROR", "api")
    hit["_index"] = "logs-saas-2026.12.26"
    hit["_source"]["file_id"] = "abc"
    app.es.hits = [hit]
    r = client.get("/api/v1/logs/id1")
    body = r.get_json()
    assert r.status_code == 200 and body["id"] == "id1" and body["index"] == "logs-saas-2026.12.26"
    assert body["log"]["message"] == "message 1" and body["log"]["file_id"] == "abc"
    assert app.es.calls[0]["query"] == {"ids": {"values": ["id1"]}}


def test_log_detail_not_found(client, app):
    app.es.hits = []
    r = client.get("/api/v1/logs/inconnu")
    assert r.status_code == 404 and r.get_json()["error"] == "log_not_found"


@pytest.mark.parametrize("log_id", ["a b", "x" * 200, "a%2Fb<script>"])
def test_log_detail_refuses_malformed_id(client, app, log_id):
    assert client.get(f"/api/v1/logs/{log_id}").status_code == 404
    assert app.es.calls == []  # Elasticsearch n'est meme pas interroge


def test_log_detail_when_elasticsearch_down(client, app):
    app.es.fail = EsConnectionError("down")
    assert client.get("/api/v1/logs/id1").status_code == 503


# ---------- /api/v1/files ----------

@pytest.fixture
def files(app):
    app.files.docs += [file_doc("a.csv", 20, size=300), file_doc("b.json", 22, "failed", 100, 0),
                       file_doc("c.csv", 24, "indexed", 200, 9), file_doc("d.csv", 26, "pending", 50, 0)]
    return app.files


def names(response):
    return [f["original_name"] for f in response.get_json()["files"]]


def test_files_default_is_newest_first(client, files):
    r = client.get("/api/v1/files")
    body = r.get_json()
    assert r.status_code == 200 and names(r) == ["d.csv", "c.csv", "b.json", "a.csv"]
    assert body["total"] == 4 and body["page"] == 1 and body["page_size"] == 20 and body["pages"] == 1
    first = body["files"][0]
    assert first["uploaded_at"] == "2026-12-26T10:00:00+00:00"
    assert set(first) >= {"file_id", "original_name", "size_bytes", "status", "logs_count", "uploaded_at"}


def test_files_pagination(client, files):
    r = client.get("/api/v1/files?page_size=3&page=2")
    assert names(r) == ["a.csv"] and r.get_json()["pages"] == 2


@pytest.mark.parametrize("query,expected", [
    ("sort=name&order=asc", ["a.csv", "b.json", "c.csv", "d.csv"]),
    ("sort=size&order=desc", ["a.csv", "c.csv", "b.json", "d.csv"]),
    ("sort=logs&order=desc", ["c.csv", "a.csv", "d.csv", "b.json"]),  # egalite : plus recent d'abord
    ("sort=date&order=asc", ["a.csv", "b.json", "c.csv", "d.csv"]),
])
def test_files_sorting(client, files, query, expected):
    assert names(client.get(f"/api/v1/files?{query}")) == expected


def test_files_filter_by_status(client, files):
    assert names(client.get("/api/v1/files?status=failed")) == ["b.json"]
    assert client.get("/api/v1/files?status=failed").get_json()["total"] == 1


def test_files_filter_by_dates(client, files):
    assert names(client.get("/api/v1/files?date_from=2026-12-22&date_to=2026-12-24")) == ["c.csv", "b.json"]
    # date_to sans heure : inclut toute la journee
    assert names(client.get("/api/v1/files?date_to=2026-12-20")) == ["a.csv"]


@pytest.mark.parametrize("query,code", [
    ("status=done", "invalid_status"), ("sort=color", "invalid_sort"), ("order=up", "invalid_order"),
    ("page=0", "invalid_page"), ("page=abc", "invalid_page"), ("page_size=101", "invalid_page_size"),
    ("date_from=hier", "invalid_date"),
])
def test_files_rejects_bad_params(client, query, code):
    r = client.get(f"/api/v1/files?{query}")
    assert r.status_code == 400 and r.get_json()["error"] == code


def test_files_when_mongo_down(client, app):
    class Broken:
        def count_documents(self, _flt):
            raise ServerSelectionTimeoutError("down")

    app.extensions["files_collection"] = Broken()
    r = client.get("/api/v1/files")
    assert r.status_code == 503 and r.get_json()["error"] == "service_unavailable"


# ---------- /api/v1/stats ----------

def test_stats(client, app, files):
    r = client.get("/api/v1/stats")
    body = r.get_json()
    assert r.status_code == 200
    assert body["total_logs"] == 120 and body["logs_today"] == 12 and body["error_logs"] == 134
    assert body["files_uploaded"] == 4
    assert body["logs_by_level"] == {"INFO": 600, "ERROR": 120, "CRITICAL": 14}
    assert body["logs_per_day"] == [{"date": "2026-12-26", "count": 25}, {"date": "2026-12-27", "count": 12}]
    assert body["generated_at"]
    call = app.es.calls[0]
    assert call["size"] == 0 and call["track_total_hits"] is True and call["index"] == "logs-saas-*"
    assert call["aggs"]["errors"] == {"filter": {"terms": {"level": ["ERROR", "CRITICAL"]}}}
    assert call["aggs"]["today"]["filter"]["range"]["@timestamp"] == {"gte": "now/d"}


def test_stats_when_elasticsearch_down(client, app):
    app.es.fail = EsConnectionError("down")
    assert client.get("/api/v1/stats").status_code == 503


def test_stats_when_mongo_down(client, app):
    class Broken:
        def count_documents(self, _flt):
            raise ServerSelectionTimeoutError("down")

    app.extensions["files_collection"] = Broken()
    assert client.get("/api/v1/stats").status_code == 503


# ---------- /api/v1/services ----------

def test_services_sorted_list(client, app):
    app.es.aggregations = {"services": {"buckets": [{"key": "redis", "doc_count": 3}, {"key": "api", "doc_count": 9}]}}
    r = client.get("/api/v1/services")
    assert r.status_code == 200
    assert r.get_json() == {"services": ["api", "redis"]}
    call = app.es.calls[0]
    assert call["size"] == 0 and call["aggs"]["services"]["terms"]["field"] == "service"


def test_services_when_elasticsearch_down(client, app):
    app.es.fail = EsConnectionError("down")
    assert client.get("/api/v1/services").status_code == 503
