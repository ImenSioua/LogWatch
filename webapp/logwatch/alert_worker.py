"""Worker d'alerting (LW-105, LW-112) : verifie les regles actives a intervalle regulier.

Cahier des charges, module G, "Moteur d'alerting" :
- worker separe qui verifie les regles periodiquement ;
- execution des requetes contre Elasticsearch et evaluation des conditions ;
- declenchement des alertes si les seuils sont depasses ;
- silencing : pas de nouvelle alerte tant que l'incident precedent de la regle n'est pas termine ;
- cooldown configurable : pause apres chaque alerte (cle Redis `cooldown:{rule_id}`, schema B.6).
Lance avec : python -m logwatch.alert_worker
"""
import logging
import time
import uuid
from datetime import datetime, timezone

from . import storage
from .alert_engine import InvalidQuery, evaluate_rule
from .clients import get_es, get_mongo, get_redis
from .config import Config
from .logging_config import setup_logging
from .notifier import notify
from .worker import _make_heartbeat

log = logging.getLogger("logwatch.alert_worker")

HEARTBEAT_STEP_S = 5  # le signal de vie doit rester plus frequent que la verification Docker (1 minute)


def cooldown_key(rule_id):
    return f"cooldown:{rule_id}"


def find_open_incident(alerts, rule_id):
    """Alerte non terminee de la regle (ouverte, acquittee ou suspendue), ou None."""
    for status in storage.ALERT_ACTIVE_STATUSES:
        alert = alerts.find_one({"rule_id": rule_id, "status": status})
        if alert is not None:
            return alert
    return None


def new_alert_document(rule, result, now):
    return {
        "alert_id": uuid.uuid4().hex,
        "rule_id": rule["rule_id"],
        "rule_name": rule["name"],
        "severity": rule["severity"],
        "status": storage.ALERT_OPEN,
        "level": 1,
        "value": result["value"],
        "message": result["message"],
        "window": rule["window"],
        "triggered_at": now,
        "last_seen_at": now,
        "occurrences": 1,
        "acknowledged_by": None,
        "acknowledged_at": None,
        "resolved_at": None,
        "snoozed_until": None,
        "comments": [],
        "notifications": [],
    }


def check_rule(rule, alerts, redis_client, es, now=None, cfg=None):
    """Evalue une regle. Retourne "skipped" (cooldown), "ok", "silenced" ou "triggered"."""
    now = now or datetime.now(timezone.utc)
    rule_id = rule["rule_id"]
    if redis_client.exists(cooldown_key(rule_id)):
        return "skipped"
    result = evaluate_rule(rule, es)
    if not result["triggered"]:
        return "ok"
    incident = find_open_incident(alerts, rule_id)
    if incident is not None:  # silencing : meme incident, on ne re-alerte pas
        alerts.update_one({"alert_id": incident["alert_id"]}, {"$set": {
            "last_seen_at": now, "value": result["value"], "message": result["message"],
            "occurrences": incident.get("occurrences", 1) + 1}})
        return "silenced"
    alert = new_alert_document(rule, result, now)
    alerts.insert_one(alert)
    cooldown_s = rule.get("cooldown_minutes", 0) * 60
    if cooldown_s > 0:
        redis_client.set(cooldown_key(rule_id), "1", ex=cooldown_s)
    log.info("Alerte declenchee", extra={"context": {
        "rule_id": rule_id, "rule": rule["name"], "severity": rule["severity"], "value": result["value"]}})
    if cfg is not None:
        notifications = notify(cfg, rule, result, es, now)
        if notifications:
            alerts.update_one({"alert_id": alert["alert_id"]}, {"$set": {"notifications": notifications}})
    return "triggered"


def unsnooze_expired(alerts, now):
    """Une alerte suspendue (snooze) redevient ouverte quand sa pause est terminee. Retourne le nombre reveille."""
    count = 0
    for alert in list(alerts.find({"status": storage.ALERT_SNOOZED, "snoozed_until": {"$lte": now}})):
        alerts.update_one({"alert_id": alert["alert_id"], "status": storage.ALERT_SNOOZED},
                          {"$set": {"status": storage.ALERT_OPEN, "snoozed_until": None}})
        count += 1
    return count


def run_cycle(rules, alerts, redis_client, es, now=None, cfg=None):
    """Verifie toutes les regles actives. Une regle en erreur ne bloque pas les autres."""
    now = now or datetime.now(timezone.utc)
    unsnooze_expired(alerts, now)
    counts = {"triggered": 0, "silenced": 0, "ok": 0, "skipped": 0, "error": 0}
    for rule in list(rules.find({"enabled": True})):
        try:
            counts[check_rule(rule, alerts, redis_client, es, now, cfg)] += 1
        except InvalidQuery:
            counts["error"] += 1
            log.error("Regle invalide (requete ou regex)", extra={"context": {"rule_id": rule.get("rule_id")}})
        except Exception:  # noqa: BLE001 - une panne ponctuelle d'Elasticsearch ne doit pas arreter le worker
            counts["error"] += 1
            log.exception("Evaluation impossible", extra={"context": {"rule_id": rule.get("rule_id")}})
    log.info("Cycle d'alerting termine", extra={"context": counts})
    return counts


def _wait(seconds, heartbeat, sleep, stop):
    waited = 0
    while waited < seconds and not stop():
        heartbeat()
        step = min(HEARTBEAT_STEP_S, seconds - waited)
        sleep(step)
        waited += step


def run_forever(cfg, rules, alerts, redis_client, es, stop=lambda: False, sleep=time.sleep):
    heartbeat = _make_heartbeat(cfg)
    es = es.options(request_timeout=cfg["SEARCH_TIMEOUT_S"]) if hasattr(es, "options") else es
    while not stop():
        heartbeat()
        try:
            run_cycle(rules, alerts, redis_client, es, cfg=cfg)
        except Exception:  # noqa: BLE001 - MongoDB ou Redis indisponible : on reessaie au tour suivant
            log.exception("Cycle d'alerting impossible, nouvelle tentative")
        _wait(cfg["ALERT_CHECK_INTERVAL_S"], heartbeat, sleep, stop)


def main():
    cfg = {k: getattr(Config, k) for k in dir(Config) if k.isupper()}
    setup_logging(cfg["LOG_LEVEL"])
    log.info("Worker d'alerting demarre", extra={"context": {"interval_s": cfg["ALERT_CHECK_INTERVAL_S"]}})
    db = get_mongo(cfg)[cfg["MONGO_DB"]]
    run_forever(cfg, db[storage.ALERT_RULES_COLLECTION], db[storage.ALERTS_COLLECTION],
                get_redis(cfg), get_es(cfg))


if __name__ == "__main__":
    main()
