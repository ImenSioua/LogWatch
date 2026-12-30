"""Limitation du debit des requetes API avec Redis (LW-101) : fenetre fixe d'une minute."""
import hashlib
import logging
import time

from flask import g, jsonify, request
from redis.exceptions import RedisError

from . import storage

log = logging.getLogger("logwatch.ratelimit")

WINDOW_S = 60
LIMITED_PREFIXES = ("/api/v1", "/search", "/upload", "/users")  # la documentation et les pages ne sont pas limitees


def _is_limited(path):
    return any(path == p or path.startswith(p + "/") for p in LIMITED_PREFIXES)


def _identity():
    """Un utilisateur connecte = sa session ; sinon l'adresse IP (protege aussi les appels sans session)."""
    sid = request.cookies.get("logwatch_sid")
    if sid:
        return "sid:" + hashlib.sha256(sid.encode("utf-8")).hexdigest()[:16]
    return "ip:" + (request.remote_addr or "inconnue")


def init_rate_limit(app):
    @app.before_request
    def check_rate_limit():
        limit = app.config.get("RATE_LIMIT_PER_MIN", 0)
        if limit <= 0 or not _is_limited(request.path):
            return None
        now = int(time.time())
        window = now // WINDOW_S
        retry_after = WINDOW_S - now % WINDOW_S
        key = f"ratelimit:{_identity()}:{window}"
        try:
            redis = storage.redis_client()
            count = int(redis.incr(key))
            if count == 1:
                redis.expire(key, WINDOW_S + 5)
        except RedisError:
            log.warning("Limitation de debit indisponible (Redis), requete acceptee", exc_info=True)
            return None
        g.rate_limit = {"limit": limit, "remaining": max(limit - count, 0), "reset": retry_after}
        if count > limit:
            log.warning("Limite de debit depassee", extra={"context": {"path": request.path, "limit": limit}})
            resp = jsonify({"error": "rate_limited",
                            "message": f"Trop de requetes : maximum {limit} par minute. Reessayez dans {retry_after} s."})
            resp.status_code = 429
            resp.headers["Retry-After"] = str(retry_after)
            return resp
        return None

    @app.after_request
    def add_rate_limit_headers(response):
        info = g.get("rate_limit")
        if info:
            response.headers["X-RateLimit-Limit"] = str(info["limit"])
            response.headers["X-RateLimit-Remaining"] = str(info["remaining"])
            response.headers["X-RateLimit-Reset"] = str(info["reset"])
        return response
