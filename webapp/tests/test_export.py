"""Tests de l'export CSV (LW-82)."""
import csv
import io

import pytest
from conftest import FakeCollection, FakeRedis, FakeSearchES, login_as, make_hit
from elasticsearch import ConnectionError as EsConnectionError

from logwatch import create_app
from logwatch.search import _safe_cell


@pytest.fixture
def app():
    app = create_app({"TESTING": True, "SECRET_KEY": "t"}, run_startup_checks=False)
    hits = [make_hit(1, "ERROR", "api"), make_hit(2, "INFO", "web")]
    hits[1]["_source"]["message"] = '=HYPERLINK("http://x"), "piege"'
    app.es = FakeSearchES(hits, total=120)
    app.extensions["es"] = app.es
    app.history = FakeCollection()
    app.extensions["search_history_collection"] = app.history
    app.extensions["redis"] = FakeRedis()
    return app


@pytest.fixture
def client(app):
    client = app.test_client()
    login_as(client, app, role="analyste")
    return client


def parse(resp):
    text = resp.data.decode("utf-8-sig")
    return list(csv.reader(io.StringIO(text)))


def test_export_requires_login(app):
    assert app.test_client().get("/search/export").status_code == 401


def test_export_csv_content_and_headers(client):
    r = client.get("/search/export?level=ERROR")
    assert r.status_code == 200
    assert r.content_type.startswith("text/csv")
    assert 'attachment; filename="logwatch-logs-' in r.headers["Content-Disposition"]
    assert r.headers["X-Total-Count"] == "120" and r.headers["X-Exported-Count"] == "2"
    rows = parse(r)
    assert rows[0] == ["Date/Heure", "Niveau", "Service", "Message"]
    assert rows[1] == ["2026-12-26T10:00:01Z", "ERROR", "api", "message 1"]
    assert r.data.startswith(b"\xef\xbb\xbf")  # BOM UTF-8


def test_export_neutralises_formulas(client):
    rows = parse(client.get("/search/export"))
    assert rows[2][3].startswith("'=HYPERLINK")


def test_safe_cell():
    assert _safe_cell("=1+1") == "'=1+1" and _safe_cell("@x") == "'@x" and _safe_cell(None) == ""
    assert _safe_cell("normal") == "normal"


def test_export_uses_filters_without_pagination_or_history(client, app):
    client.get("/search/export?level=ERROR&service=api&page=7")
    call = app.es.calls[-1]
    assert call["size"] == 10000 and "from_" not in call
    assert {"terms": {"level": ["ERROR"]}} in call["query"]["bool"]["filter"]
    assert app.history.docs == []  # un export n'est pas une recherche


def test_export_invalid_param(client):
    r = client.get("/search/export?level=NOPE")
    assert r.status_code == 400 and r.get_json()["error"] == "invalid_level"


def test_export_es_down(client, app):
    app.es.fail = EsConnectionError("down")
    r = client.get("/search/export")
    assert r.status_code == 503 and r.get_json()["error"] == "search_unavailable"
