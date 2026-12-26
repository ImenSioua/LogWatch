import json

import pytest
from conftest import FakeCollection, FakeES, FakeRedis
from logwatch import storage, worker

CFG = {"INGESTION_TIMEOUT_S": 60, "INGESTION_POLL_S": 2, "INGESTION_STABLE_S": 10,
       "WORKER_HEARTBEAT_FILE": ""}


@pytest.fixture(autouse=True)
def heartbeat_in_tmp(tmp_path, monkeypatch):
    # le signal de vie est ecrit dans le dossier temporaire du test, jamais dans un dossier public
    monkeypatch.setitem(CFG, "WORKER_HEARTBEAT_FILE", str(tmp_path / "worker_alive"))


class Clock:
    """Horloge simulee : sleep() fait avancer le temps, aucun vrai delai dans les tests."""

    def __init__(self):
        self.t = 0.0

    def __call__(self):
        return self.t

    def sleep(self, seconds):
        self.t += seconds


def make_files(rows_total=5, status="pending"):
    files = FakeCollection()
    files.docs.append({"file_id": "f1", "file_type": "csv", "rows_total": rows_total,
                       "status": status, "logs_count": 0, "error_message": None})
    return files


def run_job(files, es, job=None):
    clock = Clock()
    done = worker.process_job(job or {"file_id": "f1"}, files, es, CFG,
                              sleep=clock.sleep, clock=clock)
    return done, files.docs[0]


def test_all_rows_indexed():
    done, doc = run_job(make_files(), FakeES([(0, 0), (3, 0), (5, 0)]))
    assert done and doc["status"] == "indexed" and doc["logs_count"] == 5
    assert doc["error_message"] is None


def test_some_rows_rejected_still_indexed_with_note():
    done, doc = run_job(make_files(), FakeES([(4, 1)]))
    assert doc["status"] == "indexed" and doc["logs_count"] == 4
    assert "1 ligne(s) rejetee(s)" in doc["error_message"]


def test_all_rows_rejected_is_failed():
    done, doc = run_job(make_files(), FakeES([(0, 5)]))
    assert doc["status"] == "failed" and doc["logs_count"] == 0
    assert "Aucune ligne valide" in doc["error_message"]


def test_timeout_without_any_log_is_failed():
    done, doc = run_job(make_files(), FakeES([(0, 0)]))
    assert doc["status"] == "failed" and "Aucun log indexe" in doc["error_message"]


def test_timeout_with_progress_stuck_is_indexed_when_count_stable():
    # 4 lignes sur 5 et plus rien ne bouge : doublon dedoublonne par Logstash
    done, doc = run_job(make_files(), FakeES([(4, 0)]))
    assert doc["status"] == "indexed" and doc["logs_count"] == 4
    assert "1 ligne(s) non retrouvee(s)" in doc["error_message"]


def test_slow_ingestion_hits_timeout_and_fails():
    # le comptage progresse sans cesse mais n'atteint jamais 5000 : delai depasse
    script = [(i, 0) for i in range(1, 200)]
    files = make_files(rows_total=5000)
    done, doc = run_job(files, FakeES(script))
    assert doc["status"] == "failed" and "Delai depasse" in doc["error_message"]
    assert doc["logs_count"] > 0


def test_status_goes_through_ingesting():
    files = make_files()
    seen = []

    class SpyES(FakeES):
        def count(self, index, query, **kwargs):
            seen.append(files.docs[0]["status"])
            return super().count(index, query, **kwargs)

    run_job(files, SpyES([(5, 0)]))
    assert set(seen) == {"ingesting"}
    assert files.docs[0]["status"] == "indexed"


def test_job_ignored_if_not_pending():
    files = make_files(status="indexed")
    done, doc = run_job(files, FakeES([(5, 0)]))
    assert done is False and doc["status"] == "indexed"


def test_unknown_file_or_bad_job_is_ignored():
    files = make_files()
    assert run_job(files, FakeES([(5, 0)]), {"file_id": "inconnu"})[0] is False
    assert run_job(files, FakeES([(5, 0)]), {"x": 1})[0] is False
    assert files.docs[0]["status"] == "pending"


def test_elasticsearch_error_marks_file_failed():
    es = FakeES([(5, 0)])
    es.fail = RuntimeError("es down")
    done, doc = run_job(make_files(), es)
    assert done and doc["status"] == "failed" and "Suivi impossible" in doc["error_message"]


def test_recover_interrupted_requeues_ingesting_files():
    files = make_files(status="ingesting")
    redis = FakeRedis()
    assert worker.recover_interrupted(files, redis) == 1
    assert files.docs[0]["status"] == "pending"
    job = json.loads(redis.queues[storage.QUEUE_INGESTION][0])
    assert job["file_id"] == "f1" and job["rows"] == 5


def test_run_forever_consumes_queue_and_survives_bad_jobs():
    files = make_files()
    redis = FakeRedis()
    redis.lpush(storage.QUEUE_INGESTION, "pas du json")
    redis.lpush(storage.QUEUE_INGESTION, json.dumps({"file_id": "f1"}))
    clock = Clock()
    rounds = []

    def stop():
        rounds.append(1)
        return len(rounds) > 4  # 2 jobs + sortie

    worker.run_forever(CFG, files, redis, FakeES([(5, 0)]), stop=stop,
                       sleep=clock.sleep, clock=clock)
    assert files.docs[0]["status"] == "indexed" and files.docs[0]["logs_count"] == 5
    assert redis.queues[storage.QUEUE_INGESTION] == []


def test_run_forever_requeues_job_when_mongodb_fails():
    files = make_files()
    redis = FakeRedis()
    redis.lpush(storage.QUEUE_INGESTION, json.dumps({"file_id": "f1"}))
    original = files.find_one
    calls = {"n": 0}

    def flaky(flt):
        calls["n"] += 1
        if calls["n"] == 1:
            raise RuntimeError("mongo down")
        return original(flt)

    files.find_one = flaky
    clock = Clock()
    rounds = []

    def stop():
        rounds.append(1)
        return len(rounds) > 3

    worker.run_forever(CFG, files, redis, FakeES([(5, 0)]), stop=stop,
                       sleep=clock.sleep, clock=clock)
    assert files.docs[0]["status"] == "indexed"  # le job a ete remis en file puis traite
