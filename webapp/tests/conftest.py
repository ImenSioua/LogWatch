import sys
from pathlib import Path
from types import SimpleNamespace

sys.path.insert(0, str(Path(__file__).resolve().parents[1]))


class FakeCollection:
    """Collection MongoDB en memoire (les tests n'ont besoin d'aucun service)."""

    def __init__(self):
        self.docs = []
        self.indexes = []
        self.fail = None  # exception a lever a l'insertion

    def insert_one(self, doc):
        if self.fail:
            raise self.fail
        self.docs.append(dict(doc))

    def update_one(self, flt, update):
        for d in self.docs:
            if all(d.get(k) == v for k, v in flt.items()):
                d.update(update["$set"])
                return SimpleNamespace(modified_count=1)
        return SimpleNamespace(modified_count=0)

    def find(self, flt):
        return [d for d in self.docs if all(d.get(k) == v for k, v in flt.items())]

    def find_one(self, flt):
        for d in self.docs:
            if all(d.get(k) == v for k, v in flt.items()):
                return d
        return None

    def create_index(self, key, **kwargs):
        self.indexes.append((key, kwargs))


class FakeRedis:
    def __init__(self):
        self.queues = {}
        self.fail = None

    def lpush(self, key, value):
        if self.fail:
            raise self.fail
        self.queues.setdefault(key, []).insert(0, value)

    def rpush(self, key, value):
        self.queues.setdefault(key, []).append(value)

    def brpop(self, key, timeout=0):
        queue = self.queues.get(key) or []
        return (key, queue.pop()) if queue else None


def attach_fakes(app):
    app.extensions["files_collection"] = FakeCollection()
    app.extensions["redis"] = FakeRedis()
    return app.extensions["files_collection"], app.extensions["redis"]


class FakeES:
    """Elasticsearch en memoire : `script` donne, a chaque appel de comptage, (valides, rejetes)."""

    def __init__(self, script):
        self.script = list(script)
        self.calls = 0
        self.fail = None

    def count(self, index, query, **kwargs):
        if self.fail:
            raise self.fail
        step = min(self.calls // 2, len(self.script) - 1)
        valid, rejected = self.script[step]
        result = valid if index.startswith("logs-saas") else rejected
        self.calls += 1
        return {"count": result}


class FakeSearchES:
    """Elasticsearch en memoire pour GET /search : memorise l'appel et renvoie une reponse fixe."""

    def __init__(self, hits=None, total=None):
        self.hits = hits or []
        self.total = len(self.hits) if total is None else total
        self.calls = []
        self.fail = None
        self.timeout = None

    def options(self, request_timeout=None):
        self.timeout = request_timeout
        return self

    def search(self, **kwargs):
        if self.fail:
            raise self.fail
        self.calls.append(kwargs)
        return {"took": 7, "hits": {"total": {"value": self.total, "relation": "eq"}, "hits": self.hits}}


def make_hit(i, level="INFO", service="api"):
    return {"_id": f"id{i}", "_source": {"@timestamp": f"2026-12-26T10:00:{i:02d}Z", "level": level,
                                          "service": service, "message": f"message {i}"}}
