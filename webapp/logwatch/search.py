"""Route GET /search (LW-54) : recherche de logs avec Query DSL, filtres, tri et pagination."""
import csv
import hashlib
import io
import json
import logging
import time
from datetime import datetime, timezone

from elasticsearch import ApiError, TransportError
from flask import Blueprint, current_app, g, jsonify, request
from redis.exceptions import RedisError

from . import storage
from .auth import SEARCH_ROLES, role_required
from .clients import get_es

bp = Blueprint("search", __name__)
log = logging.getLogger("logwatch.search")

LOGS_INDEX = "logs-saas-*"
LEVELS = ("DEBUG", "INFO", "WARNING", "ERROR", "CRITICAL")
# parametre `sort` (colonnes du tableau) -> champ Elasticsearch
SORT_FIELDS = {"date": ("@timestamp", "date"), "level": ("level", "keyword"), "service": ("service", "keyword")}
FREE_TEXT_FIELDS = ["message", "sql_query", "service", "endpoint", "feature", "user_id", "trace_id"]
RESULT_FIELDS = ["@timestamp", "level", "service", "message"]
MAX_QUERY_LENGTH = 500


class SearchParamError(Exception):
    def __init__(self, code, message):
        super().__init__(message)
        self.code = code
        self.message = message


def _split(value):
    """'ERROR,CRITICAL' -> ['ERROR', 'CRITICAL'] ; valeurs vides ignorees."""
    return [v.strip() for v in value.split(",") if v.strip()]


def _parse_date(name, value):
    try:
        datetime.fromisoformat(value.replace("Z", "+00:00"))
    except ValueError:
        raise SearchParamError(
            "invalid_date", f"Parametre {name} invalide : utilisez AAAA-MM-JJ ou une date ISO 8601."
        ) from None
    return value


def _parse_page(args, cfg):
    raw = args.get("page", "1")
    if not raw.isdigit() or int(raw) < 1:
        raise SearchParamError("invalid_page", "Parametre page invalide : entier superieur ou egal a 1.")
    page = int(raw)
    if page * cfg["SEARCH_PAGE_SIZE"] > cfg["SEARCH_MAX_RESULT_WINDOW"]:
        raise SearchParamError(
            "page_too_deep", "Page trop lointaine : affinez la recherche avec des filtres (niveau, service, dates).")
    return page


def parse_params(args, cfg):
    """Valide la query string. Retourne un dict de criteres ; leve SearchParamError."""
    q = args.get("q", "").strip()
    if len(q) > MAX_QUERY_LENGTH:
        raise SearchParamError("query_too_long", f"Texte de recherche trop long (max {MAX_QUERY_LENGTH} caracteres).")

    levels = [v.upper() for v in _split(",".join(args.getlist("level")))]
    bad = [v for v in levels if v not in LEVELS]
    if bad:
        raise SearchParamError("invalid_level", f"Niveau invalide : {bad[0]}. Valeurs : {', '.join(LEVELS)}.")

    services = _split(",".join(args.getlist("service")))
    date_from = _parse_date("date_from", args["date_from"]) if args.get("date_from") else None
    date_to = _parse_date("date_to", args["date_to"]) if args.get("date_to") else None

    sort = args.get("sort", "date")
    if sort not in SORT_FIELDS:
        raise SearchParamError("invalid_sort", f"Tri invalide : {sort}. Valeurs : {', '.join(SORT_FIELDS)}.")
    order = args.get("order", "desc").lower()
    if order not in ("asc", "desc"):
        raise SearchParamError("invalid_order", "Ordre invalide : asc ou desc.")

    return {"q": q, "levels": levels, "services": services, "date_from": date_from, "date_to": date_to,
            "sort": sort, "order": order, "page": _parse_page(args, cfg)}


def build_query(criteria):
    """Construit la requete Query DSL (bool : texte libre en 'must', filtres en 'filter')."""
    must, filters = [], []
    if criteria["q"]:
        must.append({"simple_query_string": {
            "query": criteria["q"], "fields": FREE_TEXT_FIELDS, "default_operator": "and", "lenient": True}})
    if criteria["levels"]:
        filters.append({"terms": {"level": criteria["levels"]}})
    if criteria["services"]:
        filters.append({"terms": {"service": criteria["services"]}})
    rng = {}
    if criteria["date_from"]:
        rng["gte"] = criteria["date_from"]
    if criteria["date_to"]:
        # une date seule (AAAA-MM-JJ) couvre toute la journee
        rng["lte"] = criteria["date_to"] + "||/d" if len(criteria["date_to"]) == 10 else criteria["date_to"]
    if rng:
        filters.append({"range": {"@timestamp": rng}})
    if not must and not filters:
        return {"match_all": {}}
    return {"bool": {"must": must, "filter": filters}}


def build_sort(criteria):
    field, mapped_type = SORT_FIELDS[criteria["sort"]]
    sort = [{field: {"order": criteria["order"], "unmapped_type": mapped_type}}]
    if field != "@timestamp":  # departage stable pour la pagination
        sort.append({"@timestamp": {"order": "desc", "unmapped_type": "date"}})
    return sort


def format_hit(hit):
    src = hit.get("_source", {})
    return {"id": hit["_id"], "timestamp": src.get("@timestamp"), "level": src.get("level"),
            "service": src.get("service"), "message": src.get("message")}


def es_client():
    ext = current_app.extensions
    if "es" not in ext:
        ext["es"] = get_es(current_app.config)
    return ext["es"]


def run_search(criteria, cfg):
    """Execute la recherche. Retourne le corps de la reponse JSON."""
    size = cfg["SEARCH_PAGE_SIZE"]
    resp = es_client().options(request_timeout=cfg["SEARCH_TIMEOUT_S"]).search(
        index=LOGS_INDEX,
        query=build_query(criteria),
        sort=build_sort(criteria),
        from_=(criteria["page"] - 1) * size,
        size=size,
        track_total_hits=True,
        source_includes=RESULT_FIELDS,
    )
    total = resp["hits"]["total"]["value"]
    return {
        "total": total,
        "page": criteria["page"],
        "page_size": size,
        "pages": -(-total // size),
        "took_ms": resp.get("took"),
        "sort": criteria["sort"],
        "order": criteria["order"],
        "results": [format_hit(h) for h in resp["hits"]["hits"]],
    }


# ---------- Cache Redis des resultats (LW-98, LW-100) ----------

def cache_key(criteria):
    """Cle Redis : cache:search:{sha1 des criteres}. Memes criteres => meme cle."""
    raw = json.dumps(criteria, sort_keys=True, ensure_ascii=False)
    return "cache:search:" + hashlib.sha1(raw.encode("utf-8")).hexdigest()  # NOSONAR : empreinte de cle, pas de securite


def cached_search(criteria, cfg):
    """Retourne (corps, hit). Redis en panne => on interroge Elasticsearch directement (jamais d'erreur)."""
    ttl = cfg.get("SEARCH_CACHE_TTL_S", 0)
    if ttl <= 0:
        return run_search(criteria, cfg), False
    key = cache_key(criteria)
    try:
        raw = storage.redis_client().get(key)
        if raw:
            return json.loads(raw), True
    except (RedisError, ValueError):
        log.warning("Cache de recherche illisible, requete directe", exc_info=True)
    body = run_search(criteria, cfg)
    try:
        storage.redis_client().setex(key, ttl, json.dumps(body))
    except RedisError:
        log.warning("Cache de recherche non ecrit", exc_info=True)
    return body, False


def cache_headers(hit):
    return {"X-Cache": "HIT" if hit else "MISS"}


@bp.get("/search")
@role_required(*SEARCH_ROLES)
def search():
    cfg = current_app.config
    try:
        criteria = parse_params(request.args, cfg)
    except SearchParamError as exc:
        return jsonify({"error": exc.code, "message": exc.message}), 400
    started = time.perf_counter()
    try:
        body, hit = cached_search(criteria, cfg)
    except (ApiError, TransportError):
        log.exception("Recherche impossible", extra={"context": {"criteria": {
            k: v for k, v in criteria.items() if k != "q"}}})
        return jsonify({"error": "search_unavailable",
                        "message": "Recherche temporairement indisponible, reessayez dans un instant."}), 503
    log.info("Recherche", extra={"context": {"total": body["total"], "page": body["page"],
                                             "took_ms": body["took_ms"]}})
    record_search(criteria, body["total"], round((time.perf_counter() - started) * 1000))
    return jsonify(body), 200, cache_headers(hit)


def record_search(criteria, results_count, duration_ms):
    """Historique des recherches (RM6) : une entree par recherche, pas par page consultee ni par tri.
    Un echec de MongoDB ne doit jamais faire echouer la recherche."""
    if criteria["page"] != 1 or criteria["sort"] != "date" or criteria["order"] != "desc":
        return  # ni les pages suivantes, ni un simple changement de tri depuis la page de resultats
    try:
        storage.save_search(criteria, results_count, duration_ms, g.user["user_id"])
    except Exception:  # noqa: BLE001
        log.exception("Historique des recherches non enregistre")


# ---------- GET /search/export (LW-82) : export CSV des resultats ----------

EXPORT_HEADER = ["Date/Heure", "Niveau", "Service", "Message"]
FORMULA_PREFIXES = ("=", "+", "-", "@", "\t", "\r")


def _safe_cell(value):
    """Neutralise l'injection de formules dans Excel/LibreOffice (cellule commencant par = + - @)."""
    text = "" if value is None else str(value)
    return "'" + text if text.startswith(FORMULA_PREFIXES) else text


def build_csv(rows):
    out = io.StringIO()
    writer = csv.writer(out, lineterminator="\r\n")
    writer.writerow(EXPORT_HEADER)
    for row in rows:
        writer.writerow([_safe_cell(row["timestamp"]), _safe_cell(row["level"]),
                         _safe_cell(row["service"]), _safe_cell(row["message"])])
    return out.getvalue()


@bp.get("/search/export")
@role_required(*SEARCH_ROLES)
def export_csv():
    """Meme filtres et tri que /search ; tous les resultats jusqu'a EXPORT_MAX_ROWS ; pas d'historique."""
    cfg = current_app.config
    args = request.args.copy()
    args.pop("page", None)  # l'export ignore la pagination
    try:
        criteria = parse_params(args, cfg)
    except SearchParamError as exc:
        return jsonify({"error": exc.code, "message": exc.message}), 400
    limit = min(cfg["EXPORT_MAX_ROWS"], cfg["SEARCH_MAX_RESULT_WINDOW"])
    try:
        resp = es_client().options(request_timeout=cfg["SEARCH_TIMEOUT_S"]).search(
            index=LOGS_INDEX, query=build_query(criteria), sort=build_sort(criteria),
            size=limit, track_total_hits=True, source_includes=RESULT_FIELDS)
    except (ApiError, TransportError):
        log.exception("Export impossible")
        return jsonify({"error": "search_unavailable",
                        "message": "Export temporairement indisponible, reessayez dans un instant."}), 503
    rows = [format_hit(h) for h in resp["hits"]["hits"]]
    total = resp["hits"]["total"]["value"]
    log.info("Export CSV", extra={"context": {"rows": len(rows), "total": total}})
    stamp = datetime.now(timezone.utc).strftime("%Y%m%d-%H%M%S")
    headers = {"Content-Disposition": f'attachment; filename="logwatch-logs-{stamp}.csv"',
               "X-Total-Count": str(total), "X-Exported-Count": str(len(rows)),
               "Cache-Control": "no-store"}
    # BOM UTF-8 : Excel lit correctement les accents
    return ("\ufeff" + build_csv(rows), 200, {**headers, "Content-Type": "text/csv; charset=utf-8"})
