"""Tests de la documentation Swagger / OpenAPI (LW-102)."""
import pytest

from logwatch import create_app
from logwatch.openapi import SPEC


@pytest.fixture
def app():
    return create_app({"TESTING": True, "SECRET_KEY": "t", "WTF_CSRF_ENABLED": False}, run_startup_checks=False)


@pytest.fixture
def client(app):
    return app.test_client()  # pas de connexion : la documentation est publique


def test_openapi_json_is_public_and_valid_shape(client):
    resp = client.get("/api/openapi.json")
    assert resp.status_code == 200
    data = resp.get_json()
    assert data["openapi"].startswith("3.")
    assert data["info"]["title"] == "LogWatch API"


def test_spec_documents_every_api_route(app, client):
    documented = set(client.get("/api/openapi.json").get_json()["paths"])
    for rule in app.url_map.iter_rules():
        if rule.rule.startswith("/api/v1"):
            assert rule.rule.replace("<log_id>", "{id}") in documented, rule.rule
    for path in ("/login", "/logout", "/me", "/csrf-token"):
        assert path in documented


def test_every_operation_has_responses_and_tag():
    for path, methods in SPEC["paths"].items():
        for method, op in methods.items():
            assert op["responses"], f"{method} {path}"
            assert op["tags"], f"{method} {path}"


def test_refs_point_to_existing_schemas():
    import json
    refs = {part.split('"')[0] for part in json.dumps(SPEC).split('"#/components/schemas/')[1:]}
    assert refs <= set(SPEC["components"]["schemas"])


def test_swagger_page_and_assets(client):
    page = client.get("/api/docs")
    assert page.status_code == 200
    assert b"swagger-ui-bundle.js" in page.data
    assert "text/html" in page.content_type
    assert client.get("/api/docs/init.js").status_code == 200
    assert client.get("/api/docs/swagger-ui.css").status_code == 200
    assert client.get("/api/docs/swagger-ui-bundle.js").status_code == 200


def test_swagger_asset_whitelist(client):
    assert client.get("/api/docs/index.html").status_code == 404
    assert client.get("/api/docs/swagger-ui-bundle.js.map").status_code == 404
    assert client.get("/api/docs/..%2f__init__.py").status_code == 404
