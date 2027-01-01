from datetime import datetime, timedelta, timezone

import pytest
from conftest import attach_fakes, login_as

from logwatch import create_app
from logwatch.alert_worker import unsnooze_expired

T0 = datetime(2026, 12, 31, 9, 0, tzinfo=timezone.utc)


def make_alert(alert_id="a1", status="open", rule_id="r1", minutes_ago=0, **extra):
    return {"alert_id": alert_id, "rule_id": rule_id, "rule_name": "Erreurs", "severity": "High",
            "status": status, "level": 1, "value": 4, "message": "m", "occurrences": 1,
            "triggered_at": T0 - timedelta(minutes=minutes_ago), "last_seen_at": T0,
            "acknowledged_by": None, "acknowledged_at": None, "resolved_at": None,
            "snoozed_until": None, "comments": [], "notifications": [], **extra}


@pytest.fixture
def app(tmp_path):
    app = create_app({"TESTING": True, "SECRET_KEY": "t", "WTF_CSRF_ENABLED": False,
                      "UPLOAD_DIR": str(tmp_path / "up")}, run_startup_checks=False)
    attach_fakes(app)
    app.alerts = app.extensions["alerts_collection"]
    return app


def client_as(app, role="devops"):
    client = app.test_client()
    login_as(client, app, role=role)
    return client


def test_list_filters_by_status_and_sorts_newest_first(app):
    for i, status in enumerate(["open", "acknowledged", "snoozed", "resolved", "open"]):
        app.alerts.insert_one(make_alert(f"a{i}", status, minutes_ago=i))
    client = client_as(app, "analyste")
    body = client.get("/api/v1/alerts").get_json()
    assert body["total"] == 5 and [a["alert_id"] for a in body["alerts"]] == ["a0", "a1", "a2", "a3", "a4"]
    active = client.get("/api/v1/alerts?status=active").get_json()
    assert active["total"] == 4 and all(a["status"] != "resolved" for a in active["alerts"])
    assert client.get("/api/v1/alerts?status=resolved").get_json()["total"] == 1
    assert client.get("/api/v1/alerts?status=open").get_json()["total"] == 2
    assert client.get("/api/v1/alerts?page_size=2&page=2").get_json()["alerts"][0]["alert_id"] == "a2"


@pytest.mark.parametrize("query", ["status=bad", "page=x", "page_size=y"])
def test_list_rejects_bad_parameters(app, query):
    assert client_as(app).get(f"/api/v1/alerts?{query}").status_code == 400


def test_dates_are_serialized_and_detail_works(app):
    app.alerts.insert_one(make_alert())
    client = client_as(app, "analyste")
    body = client.get("/api/v1/alerts/a1").get_json()
    assert body["triggered_at"].startswith("2026-12-31T09:00") and "_id" not in body
    assert client.get("/api/v1/alerts/zzz").status_code == 404


def test_anonymous_gets_401(app):
    assert app.test_client().get("/api/v1/alerts").status_code == 401


def test_acknowledge(app):
    app.alerts.insert_one(make_alert())
    res = client_as(app).post("/api/v1/alerts/a1/acknowledge")
    body = res.get_json()
    assert res.status_code == 200 and body["status"] == "acknowledged"
    assert body["acknowledged_by"] == "testeur" and body["acknowledged_at"]
    assert client_as(app).post("/api/v1/alerts/a1/acknowledge").status_code == 409  # deja vue


def test_resolve_from_any_active_status_then_final(app):
    for i, status in enumerate(["open", "acknowledged", "snoozed"]):
        app.alerts.insert_one(make_alert(f"a{i}", status))
    client = client_as(app)
    for i in range(3):
        body = client.post(f"/api/v1/alerts/a{i}/resolve").get_json()
        assert body["status"] == "resolved" and body["resolved_at"] and body["snoozed_until"] is None
    res = client.post("/api/v1/alerts/a0/resolve")
    assert res.status_code == 409 and res.get_json()["error"] == "invalid_transition"
    assert client.post("/api/v1/alerts/a0/snooze").status_code == 409
    assert client.post("/api/v1/alerts/a0/acknowledge").status_code == 409


def test_snooze_default_and_custom_duration(app):
    app.alerts.insert_one(make_alert("a1"))
    app.alerts.insert_one(make_alert("a2"))
    client = client_as(app)
    before = datetime.now(timezone.utc)
    body = client.post("/api/v1/alerts/a1/snooze").get_json()
    until = datetime.fromisoformat(body["snoozed_until"])
    assert body["status"] == "snoozed" and timedelta(minutes=59) < until - before < timedelta(minutes=61)
    body = client.post("/api/v1/alerts/a2/snooze", json={"minutes": 15}).get_json()
    assert timedelta(minutes=14) < datetime.fromisoformat(body["snoozed_until"]) - before < timedelta(minutes=16)


@pytest.mark.parametrize("minutes", [0, 4, 1441, "10", 1.5, True, None])
def test_snooze_rejects_bad_duration(app, minutes):
    app.alerts.insert_one(make_alert())
    res = client_as(app).post("/api/v1/alerts/a1/snooze", json={"minutes": minutes})
    assert res.status_code == 400 and res.get_json()["error"] == "invalid_snooze"
    assert app.alerts.docs[0]["status"] == "open"


def test_acknowledge_wakes_up_a_snoozed_alert(app):
    app.alerts.insert_one(make_alert(status="snoozed", snoozed_until=T0))
    body = client_as(app).post("/api/v1/alerts/a1/acknowledge").get_json()
    assert body["status"] == "acknowledged" and body["snoozed_until"] is None


def test_comments_are_appended_in_order(app):
    app.alerts.insert_one(make_alert())
    client = client_as(app)
    assert client.post("/api/v1/alerts/a1/comments", json={"text": "  Je regarde  "}).status_code == 201
    body = client.post("/api/v1/alerts/a1/comments", json={"text": "Cause trouvee"}).get_json()
    assert [c["text"] for c in body["comments"]] == ["Je regarde", "Cause trouvee"]
    assert body["comments"][0]["username"] == "testeur" and body["comments"][0]["at"]
    assert client.get("/api/v1/alerts/a1").get_json()["comments"][1]["text"] == "Cause trouvee"


@pytest.mark.parametrize("text", ["", "   ", None, 5, "x" * 1001])
def test_invalid_comments_are_rejected(app, text):
    app.alerts.insert_one(make_alert())
    assert client_as(app).post("/api/v1/alerts/a1/comments", json={"text": text}).status_code == 400


def test_unknown_alert_gives_404(app):
    client = client_as(app)
    for action in ("acknowledge", "resolve", "snooze"):
        assert client.post(f"/api/v1/alerts/zzz/{action}").status_code == 404
    assert client.post("/api/v1/alerts/zzz/comments", json={"text": "x"}).status_code == 404


def test_analyste_cannot_act(app):
    app.alerts.insert_one(make_alert())
    client = client_as(app, "analyste")
    for action in ("acknowledge", "resolve", "snooze"):
        assert client.post(f"/api/v1/alerts/a1/{action}").status_code == 403
    assert client.post("/api/v1/alerts/a1/comments", json={"text": "x"}).status_code == 403
    assert app.alerts.docs[0]["status"] == "open"


def test_mongo_down_gives_503(app):
    from pymongo.errors import ServerSelectionTimeoutError

    def boom(*a, **k):
        raise ServerSelectionTimeoutError("down")

    app.alerts.count_documents = boom
    assert client_as(app).get("/api/v1/alerts").status_code == 503


def test_worker_wakes_expired_snoozes_only():
    from conftest import FakeCollection
    alerts = FakeCollection()
    alerts.insert_one(make_alert("expired", "snoozed", snoozed_until=T0 - timedelta(minutes=1)))
    alerts.insert_one(make_alert("running", "snoozed", snoozed_until=T0 + timedelta(minutes=30)))
    alerts.insert_one(make_alert("open1", "open"))
    assert unsnooze_expired(alerts, T0) == 1
    status = {a["alert_id"]: a["status"] for a in alerts.docs}
    assert status == {"expired": "open", "running": "snoozed", "open1": "open"}
    assert alerts.docs[0]["snoozed_until"] is None

    

def test_stats_per_day_top_rules_and_mttr(app):
    now = datetime.now(timezone.utc)
    app.alerts.insert_one(make_alert("a1", "resolved", triggered_at=now - timedelta(hours=3),
                                     resolved_at=now - timedelta(hours=3) + timedelta(minutes=30)))
    app.alerts.insert_one(make_alert("a2", "resolved", triggered_at=now - timedelta(hours=2),
                                     resolved_at=now - timedelta(hours=2) + timedelta(minutes=10)))
    app.alerts.insert_one(make_alert("a3", "open", rule_id="r2", rule_name="Autre", triggered_at=now))
    app.alerts.insert_one(make_alert("old", "resolved", triggered_at=now - timedelta(days=45),
                                     resolved_at=now - timedelta(days=45)))
    body = client_as(app, "analyste").get("/api/v1/alerts/stats").get_json()
    assert body["active"] == 1 and body["total"] == 3 and body["resolved"] == 2  # l'alerte de 45 jours est hors periode
    assert body["mttr_minutes"] == 20.0
    assert len(body["per_day"]) == 14 and sum(d["count"] for d in body["per_day"]) >= 2
    assert body["top_rules"][0] == {"rule_name": "Erreurs", "count": 2}
    assert body["top_rules"][1] == {"rule_name": "Autre", "count": 1}


def test_stats_without_alerts(app):
    body = client_as(app).get("/api/v1/alerts/stats").get_json()
    assert body["total"] == 0 and body["mttr_minutes"] is None and body["top_rules"] == []
    assert app.test_client().get("/api/v1/alerts/stats").status_code == 401


def test_naive_mongo_dates_get_a_utc_offset(app):
    app.alerts.insert_one(make_alert(triggered_at=datetime(2026, 12, 31, 9, 0)))  # MongoDB rend des dates sans fuseau
    body = client_as(app).get("/api/v1/alerts/a1").get_json()
    assert body["triggered_at"] == "2026-12-31T09:00:00+00:00"
