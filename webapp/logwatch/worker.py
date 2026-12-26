"""Worker (LW-51) : suit l'ingestion de chaque fichier uploade.

Boucle : BRPOP sur la file Redis `queue:ingestion` -> statut `ingesting` -> attente que
Logstash ait traite les lignes -> comptage des logs du fichier dans Elasticsearch ->
statut final `indexed` ou `failed` et nombre de logs dans MongoDB (RM4).
Lance avec : python -m logwatch.worker
"""
import json
import logging
import time
from pathlib import Path

from . import storage
from .clients import get_es, get_mongo, get_redis
from .config import Config
from .logging_config import setup_logging

log = logging.getLogger("logwatch.worker")

LOGS_INDEX = "logs-saas-*"
ERRORS_INDEX = "logwatch-parse-errors-*"
BRPOP_TIMEOUT_S = 5
RETRY_DELAY_S = 5


def count_file_docs(es, file_id):
    """Retourne (logs valides indexes, lignes rejetees par Logstash) pour ce fichier."""
    query = {"term": {"file_id": file_id}}
    valid = es.count(index=LOGS_INDEX, query=query, ignore_unavailable=True)["count"]
    rejected = es.count(index=ERRORS_INDEX, query=query, ignore_unavailable=True)["count"]
    return valid, rejected


def wait_for_ingestion(es, file_id, rows_total, cfg, sleep, clock, heartbeat):
    """Attend que Logstash ait traite le fichier. Retourne (valid, rejected, raison).

    raison : "complete" (toutes les lignes traitees), "stable" (le comptage ne bouge plus,
    par exemple a cause de lignes identiques dedoublonnees) ou "timeout".
    """
    start = clock()
    last_total, last_change = -1, start
    while True:
        heartbeat()
        valid, rejected = count_file_docs(es, file_id)
        total = valid + rejected
        if isinstance(rows_total, int) and rows_total > 0 and total >= rows_total:
            return valid, rejected, "complete"
        now = clock()
        if total != last_total:
            last_total, last_change = total, now
        if total > 0 and now - last_change >= cfg["INGESTION_STABLE_S"]:
            return valid, rejected, "stable"
        if now - start >= cfg["INGESTION_TIMEOUT_S"]:
            return valid, rejected, "timeout"
        sleep(cfg["INGESTION_POLL_S"])


def final_status(valid, rejected, rows_total, reason, cfg):
    """Decide le statut final : retourne (status, logs_count, error_message)."""
    total = valid + rejected
    if reason == "timeout":
        if total == 0:
            return (storage.STATUS_FAILED, 0,
                    f"Aucun log indexe apres {cfg['INGESTION_TIMEOUT_S']} s")
        return (storage.STATUS_FAILED, valid,
                f"Delai depasse ({cfg['INGESTION_TIMEOUT_S']} s) : {total} ligne(s) traitee(s) "
                f"sur {rows_total}")
    if valid == 0:
        return (storage.STATUS_FAILED, 0,
                f"Aucune ligne valide : {rejected} ligne(s) rejetee(s) (index logwatch-parse-errors)")
    notes = []
    if rejected:
        notes.append(f"{rejected} ligne(s) rejetee(s) par le pipeline")
    if isinstance(rows_total, int) and total < rows_total:
        notes.append(f"{rows_total - total} ligne(s) non retrouvee(s) (doublons probables)")
    return storage.STATUS_INDEXED, valid, "; ".join(notes) or None


def process_job(job, files, es, cfg, sleep=time.sleep, clock=time.monotonic, heartbeat=lambda: None):
    """Traite un job. Retourne True si le fichier a ete suivi jusqu'au statut final."""
    file_id = job.get("file_id") if isinstance(job, dict) else None
    if not file_id:
        log.error("Job sans file_id, ignore", extra={"context": {"job": str(job)[:200]}})
        return False
    doc = files.find_one({"file_id": file_id})
    if doc is None:
        log.error("Fichier inconnu dans MongoDB, job ignore", extra={"context": {"file_id": file_id}})
        return False

    # Prise en charge atomique : un seul Worker passe le fichier de pending a ingesting
    claim = files.update_one({"file_id": file_id, "status": storage.STATUS_PENDING},
                             {"$set": {"status": storage.STATUS_INGESTING}})
    if claim.modified_count == 0:
        log.info("Fichier deja pris en charge, job ignore",
                 extra={"context": {"file_id": file_id, "status": doc.get("status")}})
        return False
    log.info("Ingestion suivie", extra={"context": {"file_id": file_id, "rows_total": doc.get("rows_total")}})

    rows_total = doc.get("rows_total")
    try:
        valid, rejected, reason = wait_for_ingestion(es, file_id, rows_total, cfg, sleep, clock, heartbeat)
        status, logs_count, message = final_status(valid, rejected, rows_total, reason, cfg)
    except Exception as exc:  # noqa: BLE001 - le fichier ne doit jamais rester bloque en ingesting
        log.exception("Suivi de l'ingestion impossible", extra={"context": {"file_id": file_id}})
        status, logs_count, message = (storage.STATUS_FAILED, 0,
                                       f"Suivi impossible : {type(exc).__name__}")
    files.update_one({"file_id": file_id},
                     {"$set": {"status": status, "logs_count": logs_count, "error_message": message}})
    log.info("Ingestion terminee", extra={"context": {
        "file_id": file_id, "status": status, "logs_count": logs_count, "error_message": message}})
    return True


def recover_interrupted(files, redis_client):
    """Au demarrage : un fichier reste en `ingesting` si le Worker s'est arrete en plein suivi.
    On le remet en `pending` et on replace son job dans la file."""
    count = 0
    for doc in list(files.find({"status": storage.STATUS_INGESTING})):
        files.update_one({"file_id": doc["file_id"]}, {"$set": {"status": storage.STATUS_PENDING}})
        redis_client.lpush(storage.QUEUE_INGESTION,
                           storage.build_job(doc["file_id"], doc.get("file_type"), doc.get("rows_total")))
        count += 1
    if count:
        log.info("Fichiers interrompus remis en file", extra={"context": {"count": count}})
    return count


def _make_heartbeat(cfg):
    path = Path(cfg["WORKER_HEARTBEAT_FILE"])

    def heartbeat():
        try:
            path.touch()
        except OSError:
            pass  # hors Docker le dossier peut ne pas exister : le signal de vie est facultatif

    return heartbeat


def _next_job(redis_client):
    """Attend un job (BRPOP) ; retourne son contenu brut, ou None si la file reste vide."""
    item = redis_client.brpop(storage.QUEUE_INGESTION, timeout=BRPOP_TIMEOUT_S)
    return None if item is None else item[1]


def _requeue(redis_client, raw):
    """Remet le job au bout de la file lue par BRPOP, pour le retraiter apres une panne."""
    try:
        redis_client.rpush(storage.QUEUE_INGESTION, raw)
    except Exception:  # noqa: BLE001
        log.exception("Job perdu : remise en file impossible")


def _handle_raw_job(raw, files, es, cfg, sleep, clock, heartbeat):
    try:
        job = json.loads(raw)
    except ValueError:
        log.error("Job illisible, ignore", extra={"context": {"job": str(raw)[:200]}})
        return
    process_job(job, files, es, cfg, sleep=sleep, clock=clock, heartbeat=heartbeat)


def run_forever(cfg, files, redis_client, es, stop=lambda: False, sleep=time.sleep, clock=time.monotonic):
    heartbeat = _make_heartbeat(cfg)
    recovered = False
    while not stop():
        heartbeat()
        raw = None
        try:
            if not recovered:
                recover_interrupted(files, redis_client)
                recovered = True
            raw = _next_job(redis_client)
            if raw is not None:
                _handle_raw_job(raw, files, es, cfg, sleep, clock, heartbeat)
        except Exception:  # noqa: BLE001 - le Worker ne doit jamais s'arreter
            log.exception("Erreur du Worker, nouvelle tentative")
            if raw is not None:
                _requeue(redis_client, raw)
            sleep(RETRY_DELAY_S)


def main():
    cfg = {k: getattr(Config, k) for k in dir(Config) if k.isupper()}
    setup_logging(cfg["LOG_LEVEL"])
    log.info("Worker demarre")
    files = get_mongo(cfg)[cfg["MONGO_DB"]][storage.FILES_COLLECTION]
    # BRPOP bloque BRPOP_TIMEOUT_S secondes : le delai de lecture doit etre plus long
    redis_client = get_redis(cfg, socket_timeout=BRPOP_TIMEOUT_S + 10)
    es = get_es(cfg)
    run_forever(cfg, files, redis_client, es)


if __name__ == "__main__":
    main()
