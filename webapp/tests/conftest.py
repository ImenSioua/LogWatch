import sys
from pathlib import Path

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
                return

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


def attach_fakes(app):
    app.extensions["files_collection"] = FakeCollection()
    app.extensions["redis"] = FakeRedis()
    return app.extensions["files_collection"], app.extensions["redis"]
