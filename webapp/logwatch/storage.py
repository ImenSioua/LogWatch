"""Metadonnees des fichiers (MongoDB) et file d'attente d'ingestion (Redis) - LW-50."""
import json
import logging
from datetime import datetime, timezone

from flask import current_app

from .clients import get_mongo, get_redis

log = logging.getLogger("logwatch.storage")

FILES_COLLECTION = "files"
QUEUE_INGESTION = "queue:ingestion"

# Cycle de vie d'un fichier : pending -> ingesting -> indexed | failed
STATUS_PENDING = "pending"
STATUS_INGESTING = "ingesting"
STATUS_INDEXED = "indexed"
STATUS_FAILED = "failed"


def files_collection():
    """Collection MongoDB `files`, creee a la demande (un client par processus gunicorn)."""
    ext = current_app.extensions
    if "files_collection" not in ext:
        cfg = current_app.config
        ext["files_collection"] = get_mongo(cfg)[cfg["MONGO_DB"]][FILES_COLLECTION]
    return ext["files_collection"]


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
        "uploaded_by": uploaded_by,  # renseigne quand l'authentification existera (LW-58)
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
        log.error("Impossible de marquer le fichier en echec", exc_info=True,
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
