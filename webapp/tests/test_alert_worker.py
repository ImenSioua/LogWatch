from datetime import datetime, timezone

import pytest
from conftest import FakeCollection, FakeRedis
from test_alert_engine import ScriptedES

from logwatch import alert_worker
from logwatch.alert_worker import check_rule, run_cycle, run_forever

NOW = datetime(2026, 12, 31, 10, 0, tzinfo=timezone.utc)


def make_rule(rule_id="r1", **changes):
    rule = {"rule_id": rule_id, "name": "Silence", "severity": "High", "window": "5m", "es_query": "",
            "condition": {"type": "absence"}, "cooldown_minutes": 30, "enabled": True, "channels": []}
    rule.update(changes)
    return rule


@pytest.fixture
def env():
    return FakeCollection(), FakeCollection(), FakeRedis()  # rules, alerts, redis


def test_triggered_rule_creates_an_open_alert_and_a_cooldown(env):
    _, alerts, redis = env
    assert check_rule(make_rule(), alerts, redis, ScriptedES([0]), NOW) == "triggered"
    alert = alerts.docs[0]
    assert alert["status"] == "open" and alert["level"] == 1 and alert["severity"] == "High"
    assert alert["rule_id"] == "r1" and alert["value"] == 0 and alert["occurrences"] == 1
    assert alert["comments"] == [] and alert["resolved_at"] is None and alert["triggered_at"] == NOW
    assert redis.ttls["cooldown:r1"] == 30 * 60


def test_rule_not_triggered_creates_nothing(env):
    _, alerts, redis = env
    assert check_rule(make_rule(), alerts, redis, ScriptedES([12]), NOW) == "ok"
    assert alerts.docs == [] and "cooldown:r1" not in redis.values


def test_cooldown_skips_the_evaluation(env):
    _, alerts, redis = env
    redis.set("cooldown:r1", "1", ex=60)
    es = ScriptedES([0])
    assert check_rule(make_rule(), alerts, redis, es, NOW) == "skipped"
    assert es.calls == [] and alerts.docs == []


def test_silencing_does_not_create_a_second_alert_for_the_same_incident(env):
    _, alerts, redis = env
    es = ScriptedES([0])
    check_rule(make_rule(), alerts, redis, es, NOW)
    redis.values.clear()  # le cooldown est termine, mais l'incident est toujours ouvert
    later = datetime(2026, 12, 31, 10, 40, tzinfo=timezone.utc)
    assert check_rule(make_rule(), alerts, redis, es, later) == "silenced"
    assert len(alerts.docs) == 1
    assert alerts.docs[0]["occurrences"] == 2 and alerts.docs[0]["last_seen_at"] == later


@pytest.mark.parametrize("status", ["open", "acknowledged", "snoozed"])
def test_unfinished_incident_silences_the_rule(env, status):
    _, alerts, redis = env
    alerts.insert_one({"alert_id": "a1", "rule_id": "r1", "status": status})
    assert check_rule(make_rule(), alerts, redis, ScriptedES([0]), NOW) == "silenced"
    assert len(alerts.docs) == 1


def test_resolved_incident_allows_a_new_alert(env):
    _, alerts, redis = env
    alerts.insert_one({"alert_id": "a1", "rule_id": "r1", "status": "resolved"})
    assert check_rule(make_rule(), alerts, redis, ScriptedES([0]), NOW) == "triggered"
    assert len(alerts.docs) == 2


def test_zero_cooldown_sets_no_pause(env):
    _, alerts, redis = env
    check_rule(make_rule(cooldown_minutes=0), alerts, redis, ScriptedES([0]), NOW)
    assert "cooldown:r1" not in redis.values


def test_other_rules_have_their_own_incident_and_cooldown(env):
    _, alerts, redis = env
    check_rule(make_rule("r1"), alerts, redis, ScriptedES([0]), NOW)
    assert check_rule(make_rule("r2"), alerts, redis, ScriptedES([0]), NOW) == "triggered"


def test_cycle_only_checks_enabled_rules_and_survives_errors(env):
    rules, alerts, redis = env
    rules.insert_one(make_rule("r1"))
    rules.insert_one(make_rule("r2", enabled=False))
    rules.insert_one(make_rule("r3", es_query="level:("))
    rules.insert_one(make_rule("r4"))
    es = ScriptedES([0])
    es.validate_query = lambda index, query, allow_no_indices=False: {"valid": "level:(" not in str(query)}
    counts = run_cycle(rules, alerts, redis, es, NOW)
    assert counts == {"triggered": 2, "silenced": 0, "ok": 0, "skipped": 0, "error": 1}
    assert {a["rule_id"] for a in alerts.docs} == {"r1", "r4"}


def test_cycle_counts_elasticsearch_failures(env):
    rules, alerts, redis = env
    rules.insert_one(make_rule())
    es = ScriptedES([0])
    es.fail = RuntimeError("Elasticsearch arrete")
    assert run_cycle(rules, alerts, redis, es, NOW)["error"] == 1


def test_run_forever_loops_and_survives_a_broken_cycle(env, tmp_path):
    rules, alerts, redis = env
    rules.insert_one(make_rule())
    cfg = {"ALERT_CHECK_INTERVAL_S": 10, "SEARCH_TIMEOUT_S": 5, "WORKER_HEARTBEAT_FILE": str(tmp_path / "alive")}
    sleeps = []
    state = {"stop": False}

    def sleep(seconds):
        sleeps.append(seconds)
        if len(sleeps) == 4:  # deux cycles complets de 2 pauses de 5 s
            state["stop"] = True

    redis.fail_all = None
    run_forever(cfg, rules, alerts, redis, ScriptedES([0]), stop=lambda: state["stop"], sleep=sleep)
    assert sleeps == [5, 5, 5, 5] and len(alerts.docs) == 1
    assert (tmp_path / "alive").exists()


def test_run_forever_does_not_crash_when_redis_is_down(env, tmp_path):
    rules, alerts, redis = env
    rules.insert_one(make_rule())
    redis.fail_all = ConnectionError("redis arrete")
    cfg = {"ALERT_CHECK_INTERVAL_S": 5, "SEARCH_TIMEOUT_S": 5, "WORKER_HEARTBEAT_FILE": str(tmp_path / "alive")}
    calls = []
    run_forever(cfg, rules, alerts, redis, ScriptedES([0]), stop=lambda: len(calls) >= 1,
                sleep=lambda s: calls.append(s))
    assert alerts.docs == []


def test_module_exposes_cooldown_key_format():
    assert alert_worker.cooldown_key("abc") == "cooldown:abc"
