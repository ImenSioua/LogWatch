"""Connexions aux services (Redis, Elasticsearch, MongoDB) avec timeouts courts (LW-39, LW-56)."""
import redis
from elasticsearch import Elasticsearch
from pymongo import MongoClient

TIMEOUT_S = 3


def get_redis(cfg, socket_timeout=TIMEOUT_S):
    return redis.Redis(
        host=cfg["REDIS_HOST"],
        port=cfg["REDIS_PORT"],
        password=cfg["REDIS_PASSWORD"] or None,
        socket_connect_timeout=TIMEOUT_S,
        socket_timeout=socket_timeout,
        decode_responses=True,
    )


def get_es(cfg):
    return Elasticsearch(
        cfg["ELASTICSEARCH_HOST"],
        request_timeout=TIMEOUT_S,
        max_retries=0,
    )


def get_mongo(cfg):
    kwargs = {
        "host": cfg["MONGO_HOST"],
        "port": cfg["MONGO_PORT"],
        "serverSelectionTimeoutMS": TIMEOUT_S * 1000,
        "connectTimeoutMS": TIMEOUT_S * 1000,
    }
    if cfg["MONGO_USER"]:
        kwargs["username"] = cfg["MONGO_USER"]
        kwargs["password"] = cfg["MONGO_PASSWORD"]
        kwargs["authSource"] = "admin"
    return MongoClient(**kwargs)


def check_redis(cfg):
    try:
        get_redis(cfg).ping()
        return {"ok": True, "detail": "PONG"}
    except Exception as exc:  # noqa: BLE001 - on ne doit jamais faire planter l'app
        return {"ok": False, "detail": type(exc).__name__}


def check_es(cfg):
    try:
        info = get_es(cfg).info()
        return {"ok": True, "detail": info["version"]["number"]}
    except Exception as exc:  # noqa: BLE001
        return {"ok": False, "detail": type(exc).__name__}


def check_mongo(cfg):
    try:
        client = get_mongo(cfg)
        client.admin.command("ping")
        return {"ok": True, "detail": "ping"}
    except Exception as exc:  # noqa: BLE001
        return {"ok": False, "detail": type(exc).__name__}


def check_all(cfg):
    return {
        "redis": check_redis(cfg),
        "elasticsearch": check_es(cfg),
        "mongodb": check_mongo(cfg),
    }
