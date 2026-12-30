"""API REST /api/v1 (LW-62) : logs, detail d'un log, fichiers uploades, statistiques globales."""
import logging
import re
from datetime import datetime, timedelta, timezone

from elasticsearch import ApiError, TransportError
from flask import Blueprint, current_app, g, jsonify, request
from pymongo.errors import PyMongoError

from . import storage
from .auth import SEARCH_ROLES, role_required
from .search import LOGS_INDEX, SearchParamError, cache_headers, cached_search, es_client, parse_params

bp = Blueprint("api", __name__, url_prefix="/api/v1")
log = logging.getLogger("logwatch.api")

LOG_ID_RE = re.compile(r"^[A-Za-z0-9_-]{1,128}$")
STATUSES = (storage.STATUS_PENDING, storage.STATUS_INGESTING, storage.STATUS_INDEXED, storage.STATUS_FAILED)
# parametre `sort` de /files -> champ MongoDB
FILE_SORT_FIELDS = {"name": "original_name", "date": "uploaded_at", "size": "size_bytes",
                    "status": "status", "logs": "logs_count"}
FILE_FIELDS = {"_id": 0, "file_id": 1, "original_name": 1, "file_type": 1, "size_bytes": 1, "rows_total": 1,
               "status": 1, "logs_count": 1, "error_message": 1, "uploaded_by": 1, "uploaded_at": 1}
FILES_PAGE_SIZE = 20
FILES_MAX_PAGE_SIZE = 100
ERROR_LEVELS = ["ERROR", "CRITICAL"]
STATS_DAYS = 7


def _error(code, message, status):
    return jsonify({"error": code, "message": message}), status


def _unavailable():
    return _error("service_unavailable", "Service temporairement indisponible, reessayez dans un instant.", 503)


# ---------- GET /api/v1/logs ----------

@bp.get("/logs")
@role_required(*SEARCH_ROLES)
def list_logs():
    """Liste paginee des logs : memes filtres, tri et pagination que /search (sans historique)."""
    cfg = current_app.config
    try:
        criteria = parse_params(request.args, cfg)
    except SearchParamError as exc:
        return _error(exc.code, exc.message, 400)
    try:
        body, hit = cached_search(criteria, cfg)
        return jsonify(body), 200, cache_headers(hit)
    except (ApiError, TransportError):
        log.exception("Liste des logs impossible")
        return _unavailable()


# ---------- GET /api/v1/logs/<id> ----------

@bp.get("/logs/<log_id>")
@role_required(*SEARCH_ROLES)
def get_log(log_id):
    if not LOG_ID_RE.match(log_id):
        return _error("log_not_found", "Log introuvable.", 404)
    try:
        resp = es_client().options(request_timeout=current_app.config["SEARCH_TIMEOUT_S"]).search(
            index=LOGS_INDEX, size=1, query={"ids": {"values": [log_id]}})
    except (ApiError, TransportError):
        log.exception("Detail du log impossible", extra={"context": {"log_id": log_id}})
        return _unavailable()
    hits = resp["hits"]["hits"]
    if not hits:
        return _error("log_not_found", "Log introuvable.", 404)
    return jsonify({"id": hits[0]["_id"], "index": hits[0]["_index"], "log": hits[0]["_source"]})


# ---------- GET /api/v1/files ----------

def _int_param(name, default, maximum=None):
    raw = request.args.get(name, str(default))
    if not raw.isdigit() or int(raw) < 1 or (maximum and int(raw) > maximum):
        limit = f" entre 1 et {maximum}" if maximum else " superieur ou egal a 1"
        raise SearchParamError(f"invalid_{name}", f"Parametre {name} invalide : entier{limit}.")
    return int(raw)


def _date_bound(name, end_of_day=False):
    raw = request.args.get(name)
    if not raw:
        return None
    try:
        value = datetime.fromisoformat(raw.replace("Z", "+00:00"))
    except ValueError:
        raise SearchParamError(
            "invalid_date", f"Parametre {name} invalide : utilisez AAAA-MM-JJ ou une date ISO 8601.") from None
    if value.tzinfo is None:
        value = value.replace(tzinfo=timezone.utc)
    if end_of_day and len(raw) == 10:  # date seule : inclut toute la journee
        value += timedelta(days=1)
        return {"$lt": value}
    return {"$lte": value} if end_of_day else {"$gte": value}


def parse_files_params():
    status = request.args.get("status")
    if status and status not in STATUSES:
        raise SearchParamError("invalid_status", f"Statut invalide : choisissez parmi {', '.join(STATUSES)}.")
    sort = request.args.get("sort", "date")
    if sort not in FILE_SORT_FIELDS:
        raise SearchParamError("invalid_sort", f"Tri invalide : choisissez parmi {', '.join(FILE_SORT_FIELDS)}.")
    order = request.args.get("order", "desc")
    if order not in ("asc", "desc"):
        raise SearchParamError("invalid_order", "Ordre invalide : asc ou desc.")
    flt = {}
    if status:
        flt["status"] = status
    uploaded = {}
    for bound in (_date_bound("date_from"), _date_bound("date_to", end_of_day=True)):
        uploaded.update(bound or {})
    if uploaded:
        flt["uploaded_at"] = uploaded
    return {"filter": flt, "sort": sort, "order": order,
            "page": _int_param("page", 1), "page_size": _int_param("page_size", FILES_PAGE_SIZE, FILES_MAX_PAGE_SIZE)}


def format_file(doc):
    out = dict(doc)
    if out.get("uploaded_at") is not None:
        out["uploaded_at"] = out["uploaded_at"].isoformat()
    return out


@bp.get("/files")
@role_required(*SEARCH_ROLES)
def list_files():
    """Liste des fichiers uploades : tri, pagination, filtres par statut et par date."""
    try:
        p = parse_files_params()
    except SearchParamError as exc:
        return _error(exc.code, exc.message, 400)
    direction = 1 if p["order"] == "asc" else -1
    sort = [(FILE_SORT_FIELDS[p["sort"]], direction)]
    if p["sort"] != "date":
        sort.append(("uploaded_at", -1))  # departage stable pour la pagination
    try:
        collection = storage.files_collection()
        total = collection.count_documents(p["filter"])
        docs = list(collection.find(p["filter"], FILE_FIELDS).sort(sort)
                    .skip((p["page"] - 1) * p["page_size"]).limit(p["page_size"]))
    except PyMongoError:
        log.exception("Liste des fichiers impossible")
        return _unavailable()
    return jsonify({"total": total, "page": p["page"], "page_size": p["page_size"],
                    "pages": -(-total // p["page_size"]), "sort": p["sort"], "order": p["order"],
                    "files": [format_file(d) for d in docs]})


# ---------- GET /api/v1/stats ----------

def stats_query():
    return {
        "today": {"filter": {"range": {"@timestamp": {"gte": "now/d"}}}},
        "errors": {"filter": {"terms": {"level": ERROR_LEVELS}}},
        "by_level": {"terms": {"field": "level", "size": 10}},
        "recent": {
            "filter": {"range": {"@timestamp": {"gte": f"now-{STATS_DAYS - 1}d/d"}}},
            "aggs": {"per_day": {"date_histogram": {
                "field": "@timestamp", "calendar_interval": "day", "min_doc_count": 0, "format": "yyyy-MM-dd"}}},
        },
    }


def format_stats(resp, files_count):
    aggs = resp["aggregations"]
    return {
        "generated_at": datetime.now(timezone.utc).isoformat(),
        "total_logs": resp["hits"]["total"]["value"],
        "logs_today": aggs["today"]["doc_count"],
        "error_logs": aggs["errors"]["doc_count"],
        "files_uploaded": files_count,
        "logs_by_level": {b["key"]: b["doc_count"] for b in aggs["by_level"]["buckets"]},
        "logs_per_day": [{"date": b["key_as_string"], "count": b["doc_count"]}
                         for b in aggs["recent"]["per_day"]["buckets"]],
    }


@bp.get("/stats")
@role_required(*SEARCH_ROLES)
def stats():
    """Statistiques globales (jours calcules en UTC) : logs indexes, du jour, en erreur, fichiers."""
    try:
        resp = es_client().options(request_timeout=current_app.config["SEARCH_TIMEOUT_S"]).search(
            index=LOGS_INDEX, size=0, track_total_hits=True, aggs=stats_query())
        files_count = storage.files_collection().count_documents({})
    except (ApiError, TransportError, PyMongoError):
        log.exception("Statistiques impossibles")
        return _unavailable()
    return jsonify(format_stats(resp, files_count))


# ---------- GET /api/v1/services ----------

SERVICES_MAX = 200


@bp.get("/services")
@role_required(*SEARCH_ROLES)
def list_services():
    """Services presents dans les logs (alimente la liste deroulante du filtre de recherche)."""
    try:
        resp = es_client().options(request_timeout=current_app.config["SEARCH_TIMEOUT_S"]).search(
            index=LOGS_INDEX, size=0, aggs={"services": {"terms": {"field": "service", "size": SERVICES_MAX}}})
    except (ApiError, TransportError):
        log.exception("Liste des services impossible")
        return _unavailable()
    buckets = resp["aggregations"]["services"]["buckets"]
    return jsonify({"services": sorted(b["key"] for b in buckets)})


# ---------- GET /api/v1/history ----------

HISTORY_PAGE_SIZE = 20
HISTORY_MAX_PAGE_SIZE = 100
HISTORY_FIELDS = {"_id": 0, "query_text": 1, "filters": 1, "results_count": 1, "duration_ms": 1, "executed_at": 1}


def format_history(doc):
    out = {key: doc.get(key) for key in HISTORY_FIELDS if key != "_id"}
    if out.get("executed_at") is not None:
        out["executed_at"] = out["executed_at"].isoformat()
    return out


@bp.get("/history")
@role_required(*SEARCH_ROLES)
def list_history():
    """Historique des recherches de l'utilisateur connecte, les plus recentes d'abord (LW-94)."""
    try:
        page = _int_param("page", 1)
        page_size = _int_param("page_size", HISTORY_PAGE_SIZE, HISTORY_MAX_PAGE_SIZE)
    except SearchParamError as exc:
        return _error(exc.code, exc.message, 400)
    flt = {"user_id": g.user["user_id"]}
    try:
        collection = storage.search_history_collection()
        total = collection.count_documents(flt)
        docs = list(collection.find(flt, HISTORY_FIELDS).sort([("executed_at", -1)])
                    .skip((page - 1) * page_size).limit(page_size))
    except PyMongoError:
        log.exception("Historique des recherches illisible")
        return _unavailable()
    return jsonify({"total": total, "page": page, "page_size": page_size, "pages": -(-total // page_size),
                    "history": [format_history(d) for d in docs]})
