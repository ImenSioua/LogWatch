import pytest
from conftest import attach_fakes, login_as
from elasticsearch import ApiError, BadRequestError, ConnectionError as EsConnectionError

from logwatch import create_app
from logwatch.alert_engine import evaluate_rule

RULE = {"name": "Reponse lente", "window": "5m", "severity": "High", "es_query": "",
        "condition": {"type": "threshold", "agg": "avg", "field": "response_time_ms",
                      "operator": ">", "threshold": 3000}}


class ScriptedES:
    """Elasticsearch factice : renvoie des totaux dans l'ordre et memorise les requetes."""

    def __init__(self, totals=(0,), agg_value=None, hits=()):
        self.totals = list(totals)
        self.agg_value = agg_value
        self.hits = list(hits)
        self.calls = []
        self.fail = None
        self.valid = True
        self.indices = self

    def validate_query(self, index, query, allow_no_indices=False):
        self.calls.append({"validate": query})
        return {"valid": self.valid}

    def options(self, request_timeout=None):
        return self

    def search(self, **kwargs):
        if self.fail:
            raise self.fail
        self.calls.append(kwargs)
        total = self.totals.pop(0) if len(self.totals) > 1 else self.totals[0]
        resp = {"hits": {"total": {"value": total}, "hits": [{"_source": h} for h in self.hits]}}
        if "aggs" in kwargs:
            resp["aggregations"] = {"v": {"value": self.agg_value}}
        return resp


def rule(**cond):
    return {**RULE, "condition": cond}


def test_numeric_threshold_triggers():
    es = ScriptedES(agg_value=3500.0, hits=[{"message": "lent"}])
    res = evaluate_rule(RULE, es)
    assert res["triggered"] is True and res["value"] == 3500.0 and res["samples"] == [{"message": "lent"}]
    assert "se declencherait" in res["message"]
    query = es.calls[0]
    assert query["aggs"] == {"v": {"avg": {"field": "response_time_ms"}}}
    assert query["query"]["bool"]["filter"][0] == {"range": {"@timestamp": {"gte": "now-5m"}}}


def test_numeric_threshold_not_reached_or_no_data():
    assert evaluate_rule(RULE, ScriptedES(agg_value=100))["triggered"] is False
    res = evaluate_rule(RULE, ScriptedES(agg_value=None))
    assert res["triggered"] is False and "aucune donnee" in res["message"]


@pytest.mark.parametrize("op,total,expected", [(">", 101, True), (">", 100, False), (">=", 100, True),
                                               ("<", 5, True), ("<=", 6, False), ("==", 6, True)])
def test_count_threshold_operators(op, total, expected):
    threshold = {">": 100, ">=": 100, "<": 10, "<=": 5, "==": 6}[op]
    res = evaluate_rule(rule(type="threshold", agg="count", operator=op, threshold=threshold), ScriptedES([total]))
    assert res["triggered"] is expected


def test_pattern_uses_regexp_and_min_matches():
    es = ScriptedES([3])
    res = evaluate_rule(rule(type="pattern", pattern="timeout|refused", min_matches=3), es)
    assert res["triggered"] is True
    flt = es.calls[-1]["query"]["bool"]["filter"]
    assert flt[1] == {"regexp": {"message.raw": {"value": ".*(timeout|refused).*", "case_insensitive": True}}}
    assert evaluate_rule(rule(type="pattern", pattern="x", min_matches=4), ScriptedES([3]))["triggered"] is False


def test_absence_triggers_only_on_silence():
    assert evaluate_rule(rule(type="absence"), ScriptedES([0]))["triggered"] is True
    assert evaluate_rule(rule(type="absence"), ScriptedES([12]))["triggered"] is False


def test_anomaly_compares_to_previous_windows():
    es = ScriptedES([60, 60])  # 60 dans la fenetre ; 60 sur 6 fenetres = 10 en moyenne
    res = evaluate_rule(rule(type="anomaly", factor=3), es)
    assert res["triggered"] is True
    assert es.calls[1]["query"]["bool"]["filter"][0]["range"]["@timestamp"] == {"gte": "now-35m", "lt": "now-5m"}
    assert evaluate_rule(rule(type="anomaly", factor=3), ScriptedES([20, 60]))["triggered"] is False
    assert evaluate_rule(rule(type="anomaly", factor=3), ScriptedES([50, 0]))["triggered"] is False  # pas d'historique


def test_es_query_is_added_as_filter():
    es = ScriptedES([0])
    evaluate_rule({**rule(type="absence"), "es_query": "level:ERROR"}, es)
    assert es.calls[-1]["query"]["bool"]["filter"][1]["query_string"]["query"] == "level:ERROR"


def test_invalid_query_is_detected_even_without_recent_logs():
    from logwatch.alert_engine import InvalidQuery
    es = ScriptedES([0])
    es.valid = False
    with pytest.raises(InvalidQuery):
        evaluate_rule({**rule(type="absence"), "es_query": "level:("}, es)
    with pytest.raises(InvalidQuery):
        evaluate_rule(rule(type="pattern", pattern="(", min_matches=1), es)


def test_no_validation_call_without_query_or_pattern():
    es = ScriptedES([5])
    evaluate_rule(rule(type="absence"), es)
    assert all("validate" not in c for c in es.calls)


# ---------- API de test ----------

@pytest.fixture
def app(tmp_path):
    app = create_app({"TESTING": True, "SECRET_KEY": "t", "WTF_CSRF_ENABLED": False,
                      "UPLOAD_DIR": str(tmp_path / "up")}, run_startup_checks=False)
    attach_fakes(app)
    app.extensions["es"] = ScriptedES(agg_value=4000.0)
    return app


def client_as(app, role="devops"):
    client = app.test_client()
    login_as(client, app, role=role)
    return client


DRAFT = {"name": "Reponse lente", "window": "5m", "severity": "High",
         "condition": {"type": "threshold", "agg": "avg", "field": "response_time_ms",
                       "operator": ">", "threshold": 3000}}


def test_draft_rule_can_be_tested_without_saving(app):
    res = client_as(app).post("/api/v1/alert-rules/test", json=DRAFT)
    assert res.status_code == 200 and res.get_json()["triggered"] is True
    assert app.extensions["alert_rules_collection"].docs == []


def test_saved_rule_can_be_tested(app):
    client = client_as(app)
    rule_id = client.post("/api/v1/alert-rules", json=DRAFT).get_json()["rule_id"]
    res = client.post(f"/api/v1/alert-rules/{rule_id}/test")
    assert res.status_code == 200 and res.get_json()["value"] == 4000.0
    assert client.post("/api/v1/alert-rules/inconnue/test").status_code == 404


def test_test_rejects_invalid_draft_and_wrong_role(app):
    assert client_as(app).post("/api/v1/alert-rules/test", json={**DRAFT, "window": "2h"}).status_code == 400
    assert client_as(app, "analyste").post("/api/v1/alert-rules/test", json=DRAFT).status_code == 403
    assert app.test_client().post("/api/v1/alert-rules/test", json=DRAFT).status_code == 401


def test_invalid_query_through_api_gives_400(app):
    app.extensions["es"].valid = False
    res = client_as(app).post("/api/v1/alert-rules/test", json={**DRAFT, "es_query": "level:("})
    assert res.status_code == 400 and res.get_json()["error"] == "invalid_query"


def test_bad_elasticsearch_query_gives_400(app):
    meta = type("M", (), {"status": 400})()
    app.extensions["es"].fail = BadRequestError("bad", meta, {})
    res = client_as(app).post("/api/v1/alert-rules/test", json=DRAFT)
    assert res.status_code == 400 and res.get_json()["error"] == "invalid_query"


def test_elasticsearch_down_gives_503(app):
    app.extensions["es"].fail = EsConnectionError("down")
    res = client_as(app).post("/api/v1/alert-rules/test", json=DRAFT)
    assert res.status_code == 503 and res.get_json()["error"] == "service_unavailable"
    assert ApiError  # import utilise
