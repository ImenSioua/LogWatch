import sys
from pathlib import Path
from types import SimpleNamespace

from pymongo.errors import DuplicateKeyError

sys.path.insert(0, str(Path(__file__).resolve().parents[1]))


def _matches(doc, flt):
    for key, cond in flt.items():
        value = doc.get(key)
        if isinstance(cond, dict):
            if "$gte" in cond and not (value is not None and value >= cond["$gte"]):
                return False
            if "$lte" in cond and not (value is not None and value <= cond["$lte"]):
                return False
            if "$lt" in cond and not (value is not None and value < cond["$lt"]):
                return False
            if "$in" in cond and value not in cond["$in"]:
                return False
        elif value != cond:
            return False
    return True


class FakeCursor(list):
    """Resultat de find() : une liste avec sort/skip/limit comme un curseur MongoDB."""

    def sort(self, key, direction=1):
        keys = key if isinstance(key, list) else [(key, direction)]
        result = list(self)
        for field, way in reversed(keys):
            result.sort(key=lambda d, f=field: (d.get(f) is None, d.get(f)), reverse=(way == -1))
        return FakeCursor(result)

    def skip(self, n):
        return FakeCursor(self[n:])

    def limit(self, n):
        return FakeCursor(self[:n])


class FakeCollection:
    """Collection MongoDB en memoire (les tests n'ont besoin d'aucun service)."""

    def __init__(self):
        self.docs = []
        self.indexes = []
        self.unique = []  # champs avec index unique
        self.fail = None  # exception a lever a l'insertion

    def insert_one(self, doc):
        if self.fail:
            raise self.fail
        for field in self.unique:
            if any(d.get(field) == doc.get(field) for d in self.docs):
                raise DuplicateKeyError(f"doublon sur {field}")
        self.docs.append(dict(doc))

    def update_one(self, flt, update):
        for d in self.docs:
            if _matches(d, flt):
                d.update(update.get("$set", {}))
                for field, item in update.get("$push", {}).items():
                    d.setdefault(field, []).append(item)
                return SimpleNamespace(modified_count=1, matched_count=1)
        return SimpleNamespace(modified_count=0, matched_count=0)

    def delete_one(self, flt):
        for i, d in enumerate(self.docs):
            if _matches(d, flt):
                del self.docs[i]
                return SimpleNamespace(deleted_count=1)
        return SimpleNamespace(deleted_count=0)

    def find(self, flt, projection=None):
        return FakeCursor(d for d in self.docs if _matches(d, flt))

    def count_documents(self, flt):
        return len([d for d in self.docs if _matches(d, flt)])

    def find_one(self, flt):
        for d in self.docs:
            if _matches(d, flt):
                return d
        return None

    def create_index(self, key, **kwargs):
        self.indexes.append((key, kwargs))
        if kwargs.get("unique") and isinstance(key, str):
            self.unique.append(key)


class FakeRedis:
    def __init__(self):
        self.queues = {}
        self.hashes = {}
        self.sets = {}
        self.values = {}
        self.ttls = {}
        self.fail = None      # echec de lpush uniquement (file d'attente)
        self.fail_all = None  # echec de toutes les commandes (Redis arrete)

    def _check(self):
        if self.fail_all:
            raise self.fail_all

    def hset(self, key, mapping):
        self._check()
        self.hashes.setdefault(key, {}).update(mapping)

    def hgetall(self, key):
        self._check()
        return dict(self.hashes.get(key, {}))

    def sadd(self, key, member):
        self._check()
        self.sets.setdefault(key, set()).add(member)

    def smembers(self, key):
        self._check()
        return set(self.sets.get(key, set()))

    def expire(self, key, seconds):
        self._check()
        self.ttls[key] = seconds

    def delete(self, key):
        self._check()
        self.hashes.pop(key, None)
        self.sets.pop(key, None)
        self.values.pop(key, None)
        self.ttls.pop(key, None)

    def get(self, key):
        self._check()
        return self.values.get(key)

    def set(self, key, value, ex=None):
        self._check()
        self.values[key] = value
        if ex is not None:
            self.ttls[key] = ex

    def exists(self, key):
        self._check()
        return int(key in self.values or key in self.hashes)

    def setex(self, key, seconds, value):
        self._check()
        self.values[key] = value
        self.ttls[key] = seconds

    def incr(self, key):
        self._check()
        self.values[key] = str(int(self.values.get(key, 0)) + 1)
        return int(self.values[key])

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
    app.extensions["users_collection"] = FakeCollection()
    app.extensions["alert_rules_collection"] = FakeCollection()
    app.extensions["alerts_collection"] = FakeCollection()
    return app.extensions["files_collection"], app.extensions["redis"]


def login_as(client, app, role="devops", user_id="u_test", username="testeur"):
    """Ouvre une session directement dans le Redis factice et pose le cookie (sans passer par /login)."""
    sid = "s" * 32
    app.extensions["redis"].hset(f"session:{sid}", {
        "user_id": user_id, "username": username, "role": role, "created_at": "2026-12-27T10:00:00+00:00"})
    client.set_cookie("logwatch_sid", sid)
    return sid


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

    def __init__(self, hits=None, total=None, aggregations=None):
        self.aggregations = aggregations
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
        body = {"took": 7, "hits": {"total": {"value": self.total, "relation": "eq"}, "hits": self.hits}}
        if self.aggregations is not None:
            body["aggregations"] = self.aggregations
        return body


def make_hit(i, level="INFO", service="api"):
    return {"_id": f"id{i}", "_source": {"@timestamp": f"2026-12-26T10:00:{i:02d}Z", "level": level,
                                          "service": service, "message": f"message {i}"}}
