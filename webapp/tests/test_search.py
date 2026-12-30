import pytest
from conftest import FakeCollection, FakeRedis, FakeSearchES, login_as, make_hit
from elasticsearch import ApiError, ConnectionError as EsConnectionError
from werkzeug.datastructures import MultiDict

from logwatch import create_app
from logwatch.search import SearchParamError, build_query, build_sort, parse_params

CFG = {"SEARCH_PAGE_SIZE": 50, "SEARCH_MAX_RESULT_WINDOW": 10000}


def criteria(**args):
    return parse_params(MultiDict(args), CFG)


@pytest.fixture
def app():
    app = create_app({"TESTING": True, "SECRET_KEY": "t"}, run_startup_checks=False)
    app.es = FakeSearchES([make_hit(1, "ERROR", "api"), make_hit(2)], total=120)
    app.extensions["es"] = app.es
    app.history = FakeCollection()
    app.extensions["search_history_collection"] = app.history
    app.extensions["redis"] = FakeRedis()
    return app


@pytest.fixture
def client(app):
    client = app.test_client()
    login_as(client, app)
    return client


# ---------- parametres ----------

def test_defaults():
    c = criteria()
    assert c == {"q": "", "levels": [], "services": [], "date_from": None, "date_to": None,
                 "sort": "date", "order": "desc", "page": 1}


def test_levels_are_uppercased_and_can_be_combined():
    assert criteria(level="error,critical")["levels"] == ["ERROR", "CRITICAL"]
    md = MultiDict([("level", "ERROR"), ("level", "warning")])
    assert parse_params(md, CFG)["levels"] == ["ERROR", "WARNING"]


@pytest.mark.parametrize("args,code", [
    ({"level": "FATAL"}, "invalid_level"),
    ({"date_from": "hier"}, "invalid_date"),
    ({"date_to": "2026-13-45"}, "invalid_date"),
    ({"sort": "message"}, "invalid_sort"),
    ({"order": "up"}, "invalid_order"),
    ({"page": "0"}, "invalid_page"),
    ({"page": "abc"}, "invalid_page"),
    ({"page": "-1"}, "invalid_page"),
    ({"page": "201"}, "page_too_deep"),
    ({"q": "x" * 501}, "query_too_long"),
])
def test_invalid_params(args, code):
    with pytest.raises(SearchParamError) as exc:
        criteria(**args)
    assert exc.value.code == code


def test_last_allowed_page():
    assert criteria(page="200")["page"] == 200


# ---------- Query DSL ----------

def test_no_criteria_is_match_all():
    assert build_query(criteria()) == {"match_all": {}}


def test_free_text_filters_and_dates():
    q = build_query(criteria(q="timeout", level="ERROR,CRITICAL", service="api,db",
                             date_from="2026-10-01", date_to="2026-10-30"))
    must, flt = q["bool"]["must"], q["bool"]["filter"]
    assert must[0]["simple_query_string"]["query"] == "timeout"
    assert must[0]["simple_query_string"]["default_operator"] == "and"
    assert {"terms": {"level": ["ERROR", "CRITICAL"]}} in flt
    assert {"terms": {"service": ["api", "db"]}} in flt
    # date_to sans heure : toute la journee du 30 est incluse
    assert {"range": {"@timestamp": {"gte": "2026-10-01", "lte": "2026-10-30||/d"}}} in flt


def test_date_to_with_time_is_kept_as_is():
    q = build_query(criteria(date_to="2026-10-30T12:00:00Z"))
    assert q["bool"]["filter"][0]["range"]["@timestamp"]["lte"] == "2026-10-30T12:00:00Z"


def test_sort_by_date_and_by_column_with_tiebreaker():
    assert build_sort(criteria()) == [{"@timestamp": {"order": "desc", "unmapped_type": "date"}}]
    s = build_sort(criteria(sort="level", order="asc"))
    assert s[0] == {"level": {"order": "asc", "unmapped_type": "keyword"}}
    assert s[1] == {"@timestamp": {"order": "desc", "unmapped_type": "date"}}


# ---------- route ----------

def test_route_returns_paginated_json(client, app):
    r = client.get("/search?q=timeout&level=ERROR&page=2&sort=service&order=asc")
    assert r.status_code == 200
    body = r.get_json()
    assert body["total"] == 120 and body["page"] == 2 and body["page_size"] == 50
    assert body["pages"] == 3 and body["sort"] == "service" and body["order"] == "asc"
    assert body["results"][0] == {"id": "id1", "timestamp": "2026-12-26T10:00:01Z", "level": "ERROR",
                                  "service": "api", "message": "message 1"}
    call = app.es.calls[0]
    assert call["index"] == "logs-saas-*" and call["from_"] == 50 and call["size"] == 50
    assert call["track_total_hits"] is True
    assert app.es.timeout == 10


def test_route_without_params_lists_latest_first(client, app):
    assert client.get("/search").status_code == 200
    call = app.es.calls[0]
    assert call["query"] == {"match_all": {}} and call["from_"] == 0


def test_route_no_results(client, app):
    app.es.hits, app.es.total = [], 0
    body = client.get("/search?q=introuvable").get_json()
    assert body["total"] == 0 and body["pages"] == 0 and body["results"] == []


def test_route_bad_param_is_400_with_clear_message(client, app):
    r = client.get("/search?level=FATAL")
    assert r.status_code == 400
    assert r.get_json()["error"] == "invalid_level" and "FATAL" in r.get_json()["message"]
    assert app.es.calls == []  # Elasticsearch n'est pas interroge


def test_route_elasticsearch_down_is_503(client, app):
    app.es.fail = EsConnectionError("es down")
    r = client.get("/search?q=x")
    assert r.status_code == 503 and r.get_json()["error"] == "search_unavailable"


def test_route_elasticsearch_api_error_is_503(client, app):
    class Meta:
        status = 500
    app.es.fail = ApiError("boom", Meta(), {"error": "boom"})
    assert client.get("/search").status_code == 503


def test_search_is_get_only(client):
    assert client.post("/search").status_code in (400, 405)


# ---------- historique des recherches (LW-57) ----------

def test_search_is_saved_in_history(client, app):
    client.get("/search?q=timeout&level=ERROR,CRITICAL&service=api&date_from=2026-10-01&date_to=2026-10-30")
    assert len(app.history.docs) == 1
    doc = app.history.docs[0]
    assert doc["query_text"] == "timeout"
    assert doc["filters"] == {"level": ["ERROR", "CRITICAL"], "service": ["api"],
                              "date_from": "2026-10-01", "date_to": "2026-10-30"}
    assert doc["results_count"] == 120 and doc["user_id"] == "u_test"
    assert isinstance(doc["duration_ms"], int) and doc["executed_at"] is not None


def test_search_without_criteria_is_saved_too(client, app):
    client.get("/search")
    assert app.history.docs[0]["query_text"] == "" and app.history.docs[0]["filters"]["level"] == []


def test_next_pages_are_not_saved_again(client, app):
    client.get("/search?q=x")
    client.get("/search?q=x&page=2")
    client.get("/search?q=x&page=3")
    assert len(app.history.docs) == 1


def test_sort_change_is_not_saved_again(client, app):
    client.get("/search?q=x")
    client.get("/search?q=x&sort=level&order=asc")
    client.get("/search?q=x&order=asc")
    assert len(app.history.docs) == 1


def test_refused_or_failed_search_is_not_saved(client, app):
    client.get("/search?level=FATAL")
    app.es.fail = EsConnectionError("es down")
    client.get("/search?q=x")
    assert app.history.docs == []


def test_mongodb_failure_does_not_break_search(client, app):
    app.history.fail = RuntimeError("mongo down")
    r = client.get("/search?q=x")
    assert r.status_code == 200 and r.get_json()["total"] == 120


def test_search_history_index():
    from logwatch.storage import ensure_search_history_indexes
    col = FakeCollection()
    ensure_search_history_indexes(col)
    assert col.indexes[0][0] == [("user_id", 1), ("executed_at", -1)]


def test_search_requires_login(app):
    r = app.test_client().get("/search?q=timeout")
    assert r.status_code == 401
    assert r.get_json()["error"] == "not_authenticated"
    assert app.es.calls == [] and app.history.docs == []


# ---------- cache Redis (LW-98, LW-100) ----------

def test_second_identical_search_is_served_from_cache(app, client):
    first = client.get("/search?q=timeout&level=ERROR")
    second = client.get("/search?q=timeout&level=ERROR")
    assert first.headers["X-Cache"] == "MISS"
    assert second.headers["X-Cache"] == "HIT"
    assert second.get_json() == first.get_json()
    assert len(app.es.calls) == 1


def test_cache_key_and_ttl(app, client):
    client.get("/search?q=timeout")
    keys = [k for k in app.extensions["redis"].values if k.startswith("cache:search:")]
    assert len(keys) == 1
    assert len(keys[0]) == len("cache:search:") + 40  # sha1 en hexadecimal
    assert app.extensions["redis"].ttls[keys[0]] == 60


def test_different_criteria_use_different_cache_entries(app, client):
    client.get("/search?q=timeout")
    client.get("/search?q=timeout&page=2")
    client.get("/search?q=autre")
    assert len(app.es.calls) == 3


def test_cache_also_used_by_api_v1_logs(app, client):
    assert client.get("/api/v1/logs?q=x").headers["X-Cache"] == "MISS"
    assert client.get("/api/v1/logs?q=x").headers["X-Cache"] == "HIT"
    assert client.get("/search?q=x").headers["X-Cache"] == "HIT"  # meme cle pour les deux routes


def test_search_still_works_when_cache_commands_fail(app, client):
    from redis.exceptions import ConnectionError as RedisConnectionError

    def broken(*args, **kwargs):
        raise RedisConnectionError("cache indisponible")

    redis = app.extensions["redis"]
    redis.setex = broken
    original_get = redis.get

    def get(key):
        if key.startswith("cache:"):
            raise RedisConnectionError("cache indisponible")
        return original_get(key)  # la session reste lisible

    redis.get = get
    resp = client.get("/search?q=timeout")
    assert resp.status_code == 200
    assert resp.headers["X-Cache"] == "MISS"
    assert resp.get_json()["total"] == 120


def test_cache_disabled_when_ttl_is_zero(app, client):
    app.config["SEARCH_CACHE_TTL_S"] = 0
    client.get("/search?q=timeout")
    client.get("/search?q=timeout")
    assert len(app.es.calls) == 2


def test_corrupted_cache_entry_is_ignored(app, client):
    client.get("/search?q=timeout")
    key = next(k for k in app.extensions["redis"].values if k.startswith("cache:search:"))
    app.extensions["redis"].values[key] = "pas du json"
    resp = client.get("/search?q=timeout")
    assert resp.status_code == 200
    assert resp.headers["X-Cache"] == "MISS"
