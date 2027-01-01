"""Alertes declenchees (LW-109) : consultation, Acknowledge / Resolve / Snooze et commentaires.

Cahier des charges, module G, "Dashboard des alertes" : actions Acknowledge (marquer comme vu),
Resolve (resoudre), Snooze (mettre en pause temporairement) et commentaires sur les incidents.
Cycle de vie (schema B.5) : open -> acknowledged | snoozed -> resolved.
"""
import logging
import uuid
from collections import Counter
from datetime import datetime, timedelta, timezone
from functools import wraps

from flask import Blueprint, g, jsonify, request
from pymongo.errors import PyMongoError
from redis.exceptions import RedisError

from . import storage
from .alert_rules import WRITE_ROLES
from .auth import login_required, role_required

bp = Blueprint("alerts", __name__)
log = logging.getLogger("logwatch.alerts")

SNOOZE_MIN, SNOOZE_MAX = 5, 1440  # minutes (de 5 minutes a 24 h)
SNOOZE_DEFAULT = 60
COMMENT_MAX = 1000
PAGE_SIZE_DEFAULT, PAGE_SIZE_MAX = 20, 100
STATUS_FILTERS = (*storage.ALERT_ACTIVE_STATUSES, storage.ALERT_RESOLVED, "active", "all")
STATS_DAYS = 30        # periode des statistiques
PER_DAY_DAYS = 14      # jours du graphique "alertes par jour"
STATS_MAX_ALERTS = 5000
DATE_FIELDS = ("triggered_at", "last_seen_at", "acknowledged_at", "resolved_at", "snoozed_until")

# statut de depart autorises pour chaque action
FROM_STATUSES = {
    "acknowledge": (storage.ALERT_OPEN, storage.ALERT_SNOOZED),
    "snooze": (storage.ALERT_OPEN, storage.ALERT_ACKNOWLEDGED, storage.ALERT_SNOOZED),
    "resolve": storage.ALERT_ACTIVE_STATUSES,
}


def _error(code, message, status):
    return jsonify({"error": code, "message": message}), status


def handle_errors(view):
    @wraps(view)
    def wrapper(*args, **kwargs):
        try:
            return view(*args, **kwargs)
        except (PyMongoError, RedisError):
            log.error("Service indisponible (alertes)", exc_info=True)
            return _error("service_unavailable", "Service temporairement indisponible, reessayez.", 503)

    return wrapper


def as_utc(moment):
    """MongoDB rend des dates sans fuseau (UTC) : on l'ajoute pour que le navigateur affiche la bonne heure."""
    return moment.replace(tzinfo=timezone.utc) if moment.tzinfo is None else moment


def public_alert(doc):
    out = {k: v for k, v in doc.items() if k != "_id"}
    for field in DATE_FIELDS:
        if out.get(field) is not None:
            out[field] = as_utc(out[field]).isoformat()
    out["comments"] = [{**c, "at": as_utc(c["at"]).isoformat()} for c in out.get("comments", [])]
    return out

def _body():
    data = request.get_json(silent=True)
    return data if isinstance(data, dict) else {}


def _find(alert_id):
    return storage.alerts_collection().find_one({"alert_id": alert_id})


@bp.get("/api/v1/alerts")
@login_required
@handle_errors
def list_alerts():
    status = request.args.get("status", "all")
    if status not in STATUS_FILTERS:
        return _error("invalid_status", f"status invalide : {', '.join(STATUS_FILTERS)}.", 400)
    try:
        page = max(1, int(request.args.get("page", "1")))
        size = min(PAGE_SIZE_MAX, max(1, int(request.args.get("page_size", PAGE_SIZE_DEFAULT))))
    except ValueError:
        return _error("invalid_page", "page et page_size doivent etre des entiers.", 400)
    if status == "all":
        flt = {}
    elif status == "active":
        flt = {"status": {"$in": list(storage.ALERT_ACTIVE_STATUSES)}}
    else:
        flt = {"status": status}
    alerts = storage.alerts_collection()
    total = alerts.count_documents(flt)
    rows = alerts.find(flt).sort("triggered_at", -1).skip((page - 1) * size).limit(size)
    return jsonify({"total": total, "page": page, "page_size": size,
                    "alerts": [public_alert(a) for a in rows]})


@bp.get("/api/v1/alerts/stats")
@login_required
@handle_errors
def stats():
    """Statistiques du dashboard : alertes par jour, top 10 des regles, MTTR (cahier, module G)."""
    now = datetime.now(timezone.utc)
    since = now - timedelta(days=STATS_DAYS)
    alerts = storage.alerts_collection()
    recent = list(alerts.find({"triggered_at": {"$gte": since}}).limit(STATS_MAX_ALERTS))
    per_day = {(now - timedelta(days=i)).date().isoformat(): 0 for i in range(PER_DAY_DAYS - 1, -1, -1)}
    durations = []
    for alert in recent:
        day = as_utc(alert["triggered_at"]).date().isoformat()
        if day in per_day:
            per_day[day] += 1
        if alert.get("resolved_at") is not None:
            durations.append((as_utc(alert["resolved_at"]) - as_utc(alert["triggered_at"])).total_seconds() / 60)
    top = Counter(a["rule_name"] for a in recent).most_common(10)
    return jsonify({
        "generated_at": now.isoformat(),
        "period_days": STATS_DAYS,
        "active": alerts.count_documents({"status": {"$in": list(storage.ALERT_ACTIVE_STATUSES)}}),
        "total": len(recent),
        "resolved": len(durations),
        "mttr_minutes": round(sum(durations) / len(durations), 1) if durations else None,
        "per_day": [{"date": d, "count": c} for d, c in per_day.items()],
        "top_rules": [{"rule_name": name, "count": count} for name, count in top],
    })
    
@bp.get("/api/v1/alerts/<alert_id>")
@login_required
@handle_errors
def get_alert(alert_id):
    alert = _find(alert_id)
    if alert is None:
        return _error("alert_not_found", "Alerte introuvable.", 404)
    return jsonify(public_alert(alert))


def _transition(alert_id, action, changes):
    """Applique l'action seulement si le statut actuel l'autorise (evite les courses entre deux utilisateurs)."""
    alerts = storage.alerts_collection()
    alert = alerts.find_one({"alert_id": alert_id})
    if alert is None:
        return _error("alert_not_found", "Alerte introuvable.", 404)
    allowed = FROM_STATUSES[action]
    if alert["status"] not in allowed:
        return _error("invalid_transition", f"Impossible : l'alerte est deja \"{alert['status']}\".", 409)
    result = alerts.update_one({"alert_id": alert_id, "status": {"$in": list(allowed)}}, {"$set": changes})
    if result.modified_count == 0:
        return _error("invalid_transition", "L'alerte vient d'etre modifiee par quelqu'un d'autre.", 409)
    log.info("Action sur une alerte", extra={"context": {
        "alert_id": alert_id, "action": action, "by": g.user["username"]}})
    return jsonify(public_alert(alerts.find_one({"alert_id": alert_id})))


@bp.post("/api/v1/alerts/<alert_id>/acknowledge")
@role_required(*WRITE_ROLES)
@handle_errors
def acknowledge(alert_id):
    return _transition(alert_id, "acknowledge", {
        "status": storage.ALERT_ACKNOWLEDGED, "acknowledged_by": g.user["username"],
        "acknowledged_at": datetime.now(timezone.utc), "snoozed_until": None})


@bp.post("/api/v1/alerts/<alert_id>/resolve")
@role_required(*WRITE_ROLES)
@handle_errors
def resolve(alert_id):
    return _transition(alert_id, "resolve", {
        "status": storage.ALERT_RESOLVED, "resolved_by": g.user["username"],
        "resolved_at": datetime.now(timezone.utc), "snoozed_until": None})


@bp.post("/api/v1/alerts/<alert_id>/snooze")
@role_required(*WRITE_ROLES)
@handle_errors
def snooze(alert_id):
    minutes = _body().get("minutes", SNOOZE_DEFAULT)
    if isinstance(minutes, bool) or not isinstance(minutes, int) or not SNOOZE_MIN <= minutes <= SNOOZE_MAX:
        return _error("invalid_snooze", f"minutes doit etre un entier entre {SNOOZE_MIN} et {SNOOZE_MAX}.", 400)
    until = datetime.now(timezone.utc) + timedelta(minutes=minutes)
    return _transition(alert_id, "snooze", {"status": storage.ALERT_SNOOZED, "snoozed_until": until})


@bp.post("/api/v1/alerts/<alert_id>/comments")
@role_required(*WRITE_ROLES)
@handle_errors
def add_comment(alert_id):
    text = _body().get("text")
    text = text.strip() if isinstance(text, str) else ""
    if not text or len(text) > COMMENT_MAX:
        return _error("invalid_comment", f"Le commentaire doit contenir entre 1 et {COMMENT_MAX} caracteres.", 400)
    alerts = storage.alerts_collection()
    comment = {"comment_id": uuid.uuid4().hex, "user_id": g.user["user_id"], "username": g.user["username"],
               "text": text, "at": datetime.now(timezone.utc)}
    if alerts.update_one({"alert_id": alert_id}, {"$push": {"comments": comment}}).matched_count == 0:
        return _error("alert_not_found", "Alerte introuvable.", 404)
    return jsonify(public_alert(alerts.find_one({"alert_id": alert_id}))), 201
