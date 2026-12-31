import pytest
from conftest import attach_fakes, login_as

from logwatch import create_app
from logwatch.alert_rules import RuleError, validate_rule
from logwatch.storage import ensure_alert_rules_indexes, ensure_alerts_indexes

RULE = {"name": "Temps de reponse eleve", "description": "Reponse > 3 s",
        "condition": {"type": "threshold", "agg": "avg", "field": "response_time_ms",
                      "operator": ">", "threshold": 3000},
        "window": "5m", "severity": "High", "cooldown_minutes": 15, "channels": ["email", "webhook"]}


@pytest.fixture
def app(tmp_path):
    app = create_app({"TESTING": True, "SECRET_KEY": "t", "WTF_CSRF_ENABLED": False,
                      "UPLOAD_DIR": str(tmp_path / "up")}, run_startup_checks=False)
    attach_fakes(app)
    app.rules = app.extensions["alert_rules_collection"]
    return app


def client_as(app, role):
    client = app.test_client()
    login_as(client, app, role=role)
    return client


def create(client, **changes):
    return client.post("/api/v1/alert-rules", json={**RULE, **changes})


def bad_condition(**cond):
    return {"condition": cond}


def test_devops_creates_a_valid_rule(app):
    res = create(client_as(app, "devops"))
    assert res.status_code == 201
    body = res.get_json()
    assert body["name"] == RULE["name"] and body["severity"] == "High" and body["window"] == "5m"
    assert body["enabled"] is True and body["created_by"] == "testeur" and len(body["rule_id"]) == 32
    assert app.rules.docs[0]["rule_id"] == body["rule_id"]


def test_defaults_are_applied(app):
    minimal = {"name": "Erreurs", "condition": {"type": "absence"}, "window": "1h", "severity": "Low"}
    body = client_as(app, "admin").post("/api/v1/alert-rules", json=minimal).get_json()
    assert body["cooldown_minutes"] == 30 and body["channels"] == [] and body["enabled"] is True


@pytest.mark.parametrize("cond", [
    {"type": "pattern", "pattern": "timeout|refused", "min_matches": 5},
    {"type": "absence"},
    {"type": "anomaly", "factor": 4},
    {"type": "threshold", "agg": "count", "operator": ">=", "threshold": 10},
])
def test_all_condition_types_are_accepted(app, cond):
    assert create(client_as(app, "devops"), condition=cond).status_code == 201


@pytest.mark.parametrize("changes", [
    {"name": "ab"}, {"name": ""}, {"name": 5}, {"window": "10m"}, {"window": None},
    {"severity": "Urgent"}, {"severity": "low"}, {"cooldown_minutes": -1}, {"cooldown_minutes": 1441},
    {"cooldown_minutes": "5"}, {"channels": ["sms"]}, {"channels": "email"}, {"enabled": "oui"},
    {"es_query": "x" * 501}, {"description": "x" * 501},
    bad_condition(type="magic"), bad_condition(type="threshold", threshold="3"),
    bad_condition(type="threshold", agg="avg", field="message", threshold=1),
    bad_condition(type="threshold", agg="avg", threshold=1),
    bad_condition(type="threshold", operator="!=", threshold=1),
    bad_condition(type="threshold", agg="median", threshold=1),
    bad_condition(type="pattern"), bad_condition(type="pattern", pattern="x" * 201),
    bad_condition(type="pattern", pattern="a", min_matches=0),
    bad_condition(type="anomaly", factor=1), bad_condition(type="anomaly", factor=True),
    {"condition": "x"}, {"condition": None},
])
def test_invalid_rules_are_rejected(app, changes):
    res = create(client_as(app, "devops"), **changes)
    assert res.status_code == 400 and res.get_json()["error"] == "invalid_rule"
    assert app.rules.docs == []


def test_analyste_can_read_but_not_write(app):
    admin = client_as(app, "admin")
    rule_id = create(admin).get_json()["rule_id"]
    analyste = client_as(app, "analyste")
    assert analyste.get("/api/v1/alert-rules").status_code == 200
    assert analyste.get(f"/api/v1/alert-rules/{rule_id}").status_code == 200
    assert create(analyste).status_code == 403
    assert analyste.patch(f"/api/v1/alert-rules/{rule_id}", json={"enabled": False}).status_code == 403
    assert analyste.delete(f"/api/v1/alert-rules/{rule_id}").status_code == 403


def test_anonymous_gets_401(app):
    client = app.test_client()
    assert client.get("/api/v1/alert-rules").status_code == 401
    assert client.post("/api/v1/alert-rules", json=RULE).status_code == 401


def test_list_is_newest_first(app):
    client = client_as(app, "devops")
    create(client, name="Premiere")
    create(client, name="Seconde")
    names = [r["name"] for r in client.get("/api/v1/alert-rules").get_json()["rules"]]
    assert names == ["Seconde", "Premiere"]


def test_get_unknown_rule_is_404(app):
    res = client_as(app, "devops").get("/api/v1/alert-rules/inconnue")
    assert res.status_code == 404 and res.get_json()["error"] == "rule_not_found"


def test_patch_changes_fields_and_keeps_the_rest(app):
    client = client_as(app, "devops")
    rule_id = create(client).get_json()["rule_id"]
    res = client.patch(f"/api/v1/alert-rules/{rule_id}", json={"enabled": False, "severity": "Critical"})
    body = res.get_json()
    assert res.status_code == 200 and body["enabled"] is False and body["severity"] == "Critical"
    assert body["name"] == RULE["name"] and body["rule_id"] == rule_id and body["created_by"] == "testeur"
    assert app.rules.docs[0]["severity"] == "Critical"


def test_patch_rejects_invalid_and_unknown(app):
    client = client_as(app, "devops")
    rule_id = create(client).get_json()["rule_id"]
    assert client.patch(f"/api/v1/alert-rules/{rule_id}", json={"window": "2h"}).status_code == 400
    assert app.rules.docs[0]["window"] == "5m"
    assert client.patch("/api/v1/alert-rules/inconnue", json={"enabled": False}).status_code == 404


def test_delete(app):
    client = client_as(app, "devops")
    rule_id = create(client).get_json()["rule_id"]
    assert client.delete(f"/api/v1/alert-rules/{rule_id}").status_code == 200
    assert app.rules.docs == []
    assert client.delete(f"/api/v1/alert-rules/{rule_id}").status_code == 404


def test_mongo_down_gives_503(app):
    from pymongo.errors import ServerSelectionTimeoutError
    app.rules.fail = ServerSelectionTimeoutError("down")
    assert create(client_as(app, "devops")).status_code == 503


def test_indexes_are_created():
    from conftest import FakeCollection
    rules, alerts = FakeCollection(), FakeCollection()
    ensure_alert_rules_indexes(rules)
    ensure_alerts_indexes(alerts)
    assert ("rule_id", {"unique": True}) in rules.indexes
    assert {k for k, _ in alerts.indexes} == {"status", "rule_id"}


def test_validate_rule_strips_and_orders_channels():
    doc = validate_rule({**RULE, "name": "  Nom ok  ", "channels": ["webhook", "email", "email"]})
    assert doc["name"] == "Nom ok" and doc["channels"] == ["email", "webhook"]
    with pytest.raises(RuleError):
        validate_rule({})


def test_swagger_documents_alert_rules(app):
    spec = app.test_client().get("/api/openapi.json").get_json()
    assert "/api/v1/alert-rules" in spec["paths"] and "/api/v1/alert-rules/{rule_id}" in spec["paths"]
    assert "AlertRule" in spec["components"]["schemas"]
