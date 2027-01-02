"""Regles d'alerte du module G (LW-103) : validation, stockage et API REST /api/v1/alert-rules.

Cahier des charges, module G, "Interface de creation de regles" : nom et description, condition de
declenchement (seuil numerique, motif/regex, absence de logs, anomalie), fenetre temporelle
(5 min, 15 min, 1 h, 24 h), gravite (Low, Medium, High, Critical), editeur de requete Elasticsearch.
"""
import logging
import uuid
from datetime import datetime, timezone
from functools import wraps

from elasticsearch import ApiError, BadRequestError, TransportError
from flask import Blueprint, current_app, g, jsonify, request
from pymongo.errors import PyMongoError
from redis.exceptions import RedisError

from . import storage
from .alert_engine import WINDOWS, InvalidQuery, evaluate_rule
from .auth import ROLES, UPLOAD_ROLES, login_required, role_required
from .mailer import is_valid_address
from .notifier import notify
from .search import es_client

bp = Blueprint("alert_rules", __name__)
log = logging.getLogger("logwatch.alert_rules")

CONDITION_TYPES = ("threshold", "pattern", "absence", "anomaly")
SEVERITIES = ("Low", "Medium", "High", "Critical")
AGGS = ("count", "avg", "max", "min", "sum")
OPERATORS = (">", ">=", "<", "<=", "==")
NUMERIC_FIELDS = ("response_time_ms", "query_time_ms", "status_code", "cpu_percent", "memory_mb")
CHANNELS = ("email", "webhook")
WRITE_ROLES = UPLOAD_ROLES  # DevOps et Admin creent les regles ; l'Analyste les consulte
READ_ROLES = ROLES

NAME_MIN, NAME_MAX = 3, 100
DESCRIPTION_MAX = 500
PATTERN_MAX = 200
ES_QUERY_MAX = 500
COOLDOWN_MAX = 1440  # minutes (24 h)
DEFAULT_COOLDOWN = 30
EMAIL_SUBJECT_MAX = 200
EMAIL_BODY_MAX = 2000
EMAIL_RECIPIENTS_MAX = 10


class RuleError(Exception):
    def __init__(self, message, code="invalid_rule"):
        super().__init__(message)
        self.code = code
        self.message = message


FIELD_LABELS = {"name": "nom de l'alerte", "description": "description", "es_query": "requete Elasticsearch",
                "pattern": "pattern (regex)", "email_subject": "objet de l'email", "email_body": "message de l'email"}


def _text(data, key, max_len, required=False, min_len=0):
    label = FIELD_LABELS.get(key, key)
    value = data.get(key)
    if isinstance(value, str):
        value = value.strip()
    if value is None or value == "":
        if required:
            raise RuleError(f"Le champ {label} est obligatoire.")
        return ""
    if not isinstance(value, str):
        raise RuleError(f"Le champ {label} doit etre un texte.")
    if len(value) < min_len or len(value) > max_len:
        raise RuleError(f"Le champ {label} doit contenir entre {min_len} et {max_len} caracteres.")
    return value


def _number(value, name):
    if isinstance(value, bool) or not isinstance(value, (int, float)):
        raise RuleError(f"{name} doit etre un nombre.")
    return value


def _integer(value, name, low, high):
    if isinstance(value, bool) or not isinstance(value, int) or not low <= value <= high:
        raise RuleError(f"{name} doit etre un entier entre {low} et {high}.")
    return value


def _condition(raw):
    if not isinstance(raw, dict):
        raise RuleError("Le champ condition est obligatoire (objet avec un type).")
    ctype = raw.get("type")
    if ctype not in CONDITION_TYPES:
        raise RuleError(f"condition.type invalide : {', '.join(CONDITION_TYPES)}.")
    if ctype == "threshold":
        agg = raw.get("agg", "count")
        if agg not in AGGS:
            raise RuleError(f"condition.agg invalide : {', '.join(AGGS)}.")
        operator = raw.get("operator", ">")
        if operator not in OPERATORS:
            raise RuleError(f"condition.operator invalide : {', '.join(OPERATORS)}.")
        cond = {"type": ctype, "agg": agg, "operator": operator,
                "threshold": _number(raw.get("threshold"), "condition.threshold")}
        if agg == "count":
            cond["field"] = None
        else:
            if raw.get("field") not in NUMERIC_FIELDS:
                raise RuleError(f"condition.field invalide pour {agg} : {', '.join(NUMERIC_FIELDS)}.")
            cond["field"] = raw["field"]
        return cond
    if ctype == "pattern":
        pattern = _text(raw, "pattern", PATTERN_MAX, required=True)
        return {"type": ctype, "pattern": pattern,
                "min_matches": _integer(raw.get("min_matches", 1), "condition.min_matches", 1, 1_000_000)}
    if ctype == "anomaly":
        factor = _number(raw.get("factor", 3), "condition.factor")
        if not 1.5 <= factor <= 20:
            raise RuleError("condition.factor doit etre entre 1.5 et 20.")
        return {"type": ctype, "factor": factor}
    return {"type": ctype}  # absence : aucun log dans la fenetre


def _channels(raw):
    if not isinstance(raw, list) or any(c not in CHANNELS for c in raw):
        raise RuleError(f"channels doit etre une liste parmi : {', '.join(CHANNELS)}.")
    return [c for c in CHANNELS if c in raw]  # sans doublon, ordre stable


def _recipients(raw):
    """Destinataires de l'email : liste (ou texte separe par des virgules) d'adresses valides."""
    if raw in (None, ""):
        return []
    if isinstance(raw, str):
        raw = [p for p in raw.replace(";", ",").split(",")]
    if not isinstance(raw, list) or any(not isinstance(a, str) for a in raw):
        raise RuleError("email_recipients doit etre une liste d'adresses email.")
    addresses = []
    for address in (a.strip() for a in raw):
        if not address:
            continue
        if not is_valid_address(address):
            raise RuleError(f"Adresse email invalide : {address[:60]}")
        if address not in addresses:
            addresses.append(address)
    if len(addresses) > EMAIL_RECIPIENTS_MAX:
        raise RuleError(f"Au plus {EMAIL_RECIPIENTS_MAX} destinataires par regle.")
    return addresses


def validate_rule(data):
    """Renvoie le document nettoye (sans identifiant ni auteur) ou leve RuleError."""
    window = data.get("window")
    if window not in WINDOWS:
        raise RuleError(f"window invalide : {', '.join(WINDOWS)}.")
    severity = data.get("severity")
    if severity not in SEVERITIES:
        raise RuleError(f"severity invalide : {', '.join(SEVERITIES)}.")
    enabled = data.get("enabled", True)
    if not isinstance(enabled, bool):
        raise RuleError("enabled doit etre vrai ou faux.")
    return {
        "name": _text(data, "name", NAME_MAX, required=True, min_len=NAME_MIN),
        "description": _text(data, "description", DESCRIPTION_MAX),
        "condition": _condition(data.get("condition")),
        "window": window,
        "severity": severity,
        "es_query": _text(data, "es_query", ES_QUERY_MAX),
        "cooldown_minutes": _integer(data.get("cooldown_minutes", DEFAULT_COOLDOWN),
                                     "cooldown_minutes", 0, COOLDOWN_MAX),
        "channels": _channels(data.get("channels", [])),
        "email_recipients": _recipients(data.get("email_recipients")),
        "email_subject": _text(data, "email_subject", EMAIL_SUBJECT_MAX),
        "email_body": _text(data, "email_body", EMAIL_BODY_MAX),
        "enabled": enabled,
    }


def new_rule_document(data, created_by):
    doc = validate_rule(data)
    doc["rule_id"] = uuid.uuid4().hex
    doc["created_by"] = created_by
    doc["created_at"] = datetime.now(timezone.utc)
    return doc


def public_rule(doc):
    out = {k: v for k, v in doc.items() if k != "_id"}
    if out.get("created_at") is not None:
        created = out["created_at"]
        if created.tzinfo is None:
            created = created.replace(tzinfo=timezone.utc)
        out["created_at"] = created.isoformat()
    return out


# ---------- API ----------

def _error(code, message, status):
    return jsonify({"error": code, "message": message}), status


def handle_errors(view):
    @wraps(view)
    def wrapper(*args, **kwargs):
        try:
            return view(*args, **kwargs)
        except RuleError as exc:
            return _error(exc.code, exc.message, 400)
        except (PyMongoError, RedisError):
            log.error("Service indisponible (regles d'alerte)", exc_info=True)
            return _error("service_unavailable", "Service temporairement indisponible, reessayez.", 503)

    return wrapper


def _body():
    data = request.get_json(silent=True)
    return data if isinstance(data, dict) else {}


def find_rule(rule_id):
    return storage.alert_rules_collection().find_one({"rule_id": rule_id})


@bp.get("/api/v1/alert-rules")
@login_required
@handle_errors
def list_rules():
    rules = storage.alert_rules_collection().find({}).sort("created_at", -1)
    return jsonify({"rules": [public_rule(r) for r in rules]})


@bp.post("/api/v1/alert-rules")
@role_required(*WRITE_ROLES)
@handle_errors
def create_rule():
    doc = new_rule_document(_body(), g.user["username"])
    storage.alert_rules_collection().insert_one(dict(doc))
    log.info("Regle d'alerte creee", extra={"context": {
        "rule_id": doc["rule_id"], "name": doc["name"], "by": g.user["username"]}})
    return jsonify(public_rule(doc)), 201


def _run_test(rule):
    """Test avant activation (cahier : "Test de la regle avant activation") : rien n'est enregistre."""
    try:
        result = evaluate_rule(rule, es_client().options(
            request_timeout=current_app.config["SEARCH_TIMEOUT_S"]))
    except (BadRequestError, InvalidQuery):
        return _error("invalid_query", "Requete Elasticsearch invalide : verifiez la syntaxe "
                      "(ex. level:ERROR AND service:api) ou le motif (regex).", 400)
    except (ApiError, TransportError):
        log.error("Elasticsearch indisponible (test de regle)", exc_info=True)
        return _error("service_unavailable", "Elasticsearch est indisponible, reessayez.", 503)
    return jsonify(result)


@bp.post("/api/v1/alert-rules/test")
@role_required(*WRITE_ROLES)
@handle_errors
def test_draft_rule():
    """Teste une regle en cours de saisie (formulaire), sans l'enregistrer."""
    return _run_test(validate_rule(_body()))


@bp.post("/api/v1/alert-rules/<rule_id>/test")
@role_required(*WRITE_ROLES)
@handle_errors
def test_saved_rule(rule_id):
    rule = find_rule(rule_id)
    if rule is None:
        return _error("rule_not_found", "Regle introuvable.", 404)
    return _run_test(rule)


@bp.post("/api/v1/alert-rules/<rule_id>/test-notification")
@role_required(*WRITE_ROLES)
@handle_errors
def test_notification(rule_id):
    """Envoie maintenant une notification de test (aucune alerte n'est creee) : verifie SMTP, template et lien."""
    rule = find_rule(rule_id)
    if rule is None:
        return _error("rule_not_found", "Regle introuvable.", 404)
    if not rule.get("channels"):
        return _error("no_channel", "Cette regle n'a aucun canal de notification.", 400)
    es = es_client().options(request_timeout=current_app.config["SEARCH_TIMEOUT_S"])
    try:
        result = evaluate_rule(rule, es)
    except (BadRequestError, InvalidQuery):
        return _error("invalid_query", "Requete Elasticsearch invalide : verifiez la syntaxe "
                      "(ex. level:ERROR AND service:api) ou le motif (regex).", 400)
    except (ApiError, TransportError):
        log.error("Elasticsearch indisponible (test de notification)", exc_info=True)
        return _error("service_unavailable", "Elasticsearch est indisponible, reessayez.", 503)
    notifications = notify(current_app.config, rule, result, es, test=True)
    return jsonify({"notifications": [{**n, "at": n["at"].isoformat()} for n in notifications]})


@bp.get("/api/v1/alert-rules/<rule_id>")
@login_required
@handle_errors
def get_rule(rule_id):
    rule = find_rule(rule_id)
    if rule is None:
        return _error("rule_not_found", "Regle introuvable.", 404)
    return jsonify(public_rule(rule))


@bp.patch("/api/v1/alert-rules/<rule_id>")
@role_required(*WRITE_ROLES)
@handle_errors
def edit_rule(rule_id):
    rule = find_rule(rule_id)
    if rule is None:
        return _error("rule_not_found", "Regle introuvable.", 404)
    merged = {**public_rule(rule), **_body()}  # on revalide la regle complete
    changes = validate_rule(merged)
    storage.alert_rules_collection().update_one({"rule_id": rule_id}, {"$set": changes})
    return jsonify(public_rule({**rule, **changes}))


@bp.delete("/api/v1/alert-rules/<rule_id>")
@role_required(*WRITE_ROLES)
@handle_errors
def delete_rule(rule_id):
    if storage.alert_rules_collection().delete_one({"rule_id": rule_id}).deleted_count == 0:
        return _error("rule_not_found", "Regle introuvable.", 404)
    log.info("Regle d'alerte supprimee", extra={"context": {"rule_id": rule_id, "by": g.user["username"]}})
    return jsonify({"deleted": rule_id})
