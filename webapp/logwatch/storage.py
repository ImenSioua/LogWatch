"""Metadonnees des fichiers (MongoDB) et file d'attente d'ingestion (Redis) - LW-50."""
import json
import logging
from datetime import datetime, timezone

from flask import current_app

from .clients import get_mongo, get_redis

log = logging.getLogger("logwatch.storage")

FILES_COLLECTION = "files"
SEARCH_HISTORY_COLLECTION = "search_history"
USERS_COLLECTION = "users"
ALERT_RULES_COLLECTION = "alert_rules"
ALERTS_COLLECTION = "alerts"
QUEUE_INGESTION = "queue:ingestion"

# Cycle de vie d'un fichier : pending -> ingesting -> indexed | failed
STATUS_PENDING = "pending"
STATUS_INGESTING = "ingesting"
STATUS_INDEXED = "indexed"
STATUS_FAILED = "failed"


def _collection(name):
    """Collection MongoDB creee a la demande (un client par processus gunicorn)."""
    ext = current_app.extensions
    key = f"{name}_collection"
    if key not in ext:
        cfg = current_app.config
        ext[key] = get_mongo(cfg)[cfg["MONGO_DB"]][name]
    return ext[key]


def files_collection():
    return _collection(FILES_COLLECTION)


def search_history_collection():
    return _collection(SEARCH_HISTORY_COLLECTION)


def users_collection():
    return _collection(USERS_COLLECTION)


def alert_rules_collection():
    return _collection(ALERT_RULES_COLLECTION)


def alerts_collection():
    return _collection(ALERTS_COLLECTION)


def redis_client():
    ext = current_app.extensions
    if "redis" not in ext:
        ext["redis"] = get_redis(current_app.config)
    return ext["redis"]


def ensure_indexes(collection):
    """Index sur status et uploaded_at (schema B.5 de la conception). Idempotent."""
    collection.create_index("status")
    collection.create_index("uploaded_at")
    collection.create_index("file_id", unique=True)


def ensure_search_history_indexes(collection):
    """Index sur user_id et executed_at (page d'historique, schema B.5). Idempotent."""
    collection.create_index([("user_id", 1), ("executed_at", -1)])


def ensure_users_indexes(collection):
    """Nom d'utilisateur unique (schema B.5 de la conception). Idempotent."""
    collection.create_index("username", unique=True)


def ensure_alert_rules_indexes(collection):
    """Identifiant de regle unique + filtre sur enabled (le worker ne lit que les regles actives)."""
    collection.create_index("rule_id", unique=True)
    collection.create_index("enabled")


def ensure_alerts_indexes(collection):
    """Index sur status et rule_id (schema B.5 de la conception : alertes actives, historique). Idempotent."""
    collection.create_index("status")
    collection.create_index("rule_id")


def ensure_all_indexes():
    ensure_indexes(files_collection())
    ensure_search_history_indexes(search_history_collection())
    ensure_users_indexes(users_collection())
    ensure_alert_rules_indexes(alert_rules_collection())
    ensure_alerts_indexes(alerts_collection())


def new_search_history_document(criteria, results_count, duration_ms, user_id=None):
    return {
        "user_id": user_id,  # renseigne quand l'authentification existera (LW-60)
        "query_text": criteria["q"],
        "filters": {
            "level": criteria["levels"],
            "service": criteria["services"],
            "date_from": criteria["date_from"],
            "date_to": criteria["date_to"],
        },
        "results_count": results_count,
        "duration_ms": duration_ms,
        "executed_at": datetime.now(timezone.utc),
    }


def save_search(criteria, results_count, duration_ms, user_id=None):
    search_history_collection().insert_one(
        new_search_history_document(criteria, results_count, duration_ms, user_id))


def new_file_document(file_id, original_name, file_type, size_bytes, rows, uploaded_by=None):
    return {
        "file_id": file_id,
        "original_name": original_name,
        "file_type": file_type,
        "size_bytes": size_bytes,
        "rows_total": rows,          # lignes de donnees recues (sert au Worker a savoir quand c'est fini)
        "status": STATUS_PENDING,
        "logs_count": 0,
        "error_message": None,
        "uploaded_by": uploaded_by,  # user_id de l'utilisateur connecte (LW-60)
        "uploaded_at": datetime.now(timezone.utc),
    }


def save_file_metadata(document):
    files_collection().insert_one(document)


def mark_failed(file_id, message):
    """Passe un fichier en `failed`. Ne leve jamais d'exception (appele dans un traitement d'erreur)."""
    try:
        files_collection().update_one(
            {"file_id": file_id},
            {"$set": {"status": STATUS_FAILED, "error_message": message}},
        )
    except Exception:  # noqa: BLE001
        log.exception("Impossible de marquer le fichier en echec",
                      extra={"context": {"file_id": file_id}})


def build_job(file_id, file_type, rows):
    """Contenu JSON d'un job d'ingestion."""
    return json.dumps({
        "file_id": file_id,
        "file_type": file_type,
        "rows": rows,
        "enqueued_at": datetime.now(timezone.utc).isoformat(),
    })


def enqueue_ingestion(file_id, file_type, rows):
    """LPUSH du job ; le Worker fait BRPOP (conception B.6 : queue:ingestion)."""
    redis_client().lpush(QUEUE_INGESTION, build_job(file_id, file_type, rows))


# Cycle de vie d'une alerte (schema B.5) : open -> acknowledged | snoozed -> resolved
ALERT_OPEN = "open"
ALERT_ACKNOWLEDGED = "acknowledged"
ALERT_SNOOZED = "snoozed"
ALERT_RESOLVED = "resolved"
ALERT_ACTIVE_STATUSES = (ALERT_OPEN, ALERT_ACKNOWLEDGED, ALERT_SNOOZED)  # l'incident n'est pas termine
