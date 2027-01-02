"""Notifications d'une alerte (LW-106, LW-113) : prepare l'email (lien, graphique) et l'envoie.

Utilise par le worker d'alerting (alerte reelle) et par l'API "test de notification".
Une panne d'envoi est enregistree dans l'alerte mais ne bloque jamais le worker.
"""
import logging
from datetime import datetime, timedelta, timezone
from urllib.parse import urlencode

from .alert_engine import WINDOWS, histogram
from .chart import render_chart
from .mailer import MailError, build_email, parse_addresses, send_email

log = logging.getLogger("logwatch.notifier")


def search_link(cfg, rule, now):
    """Lien vers la page de resultats : meme requete, meme periode que la regle."""
    minutes = WINDOWS[rule["window"]]
    params = {"date_from": (now - timedelta(minutes=minutes)).strftime("%Y-%m-%dT%H:%M:%SZ"),
              "date_to": now.strftime("%Y-%m-%dT%H:%M:%SZ")}
    if rule.get("es_query"):
        params["q"] = rule["es_query"]
    return f"{cfg['APP_BASE_URL']}/resultats?{urlencode(params)}"


def _samples_text(samples):
    lines = [f"- {s.get('@timestamp', '')} [{s.get('level', '')}] {s.get('service', '')} : {s.get('message', '')}"
             for s in samples or []]
    return "\n".join(lines) or "(aucun exemple)"


def template_values(cfg, rule, result, now):
    return {
        "rule_name": rule["name"], "description": rule.get("description", ""), "severity": rule["severity"],
        "triggered_at": now.strftime("%d/%m/%Y %H:%M:%S UTC"), "window": rule["window"],
        "value": result["value"], "message": result["message"],
        "search_link": search_link(cfg, rule, now), "alerts_link": f"{cfg['APP_BASE_URL']}/alertes",
        "samples": _samples_text(result.get("samples")),
    }


def build_chart(rule, es):
    """PNG de l'evolution de la regle ; None si Elasticsearch ne repond pas (l'email part quand meme)."""
    try:
        data = histogram(rule, es)
    except Exception:  # noqa: BLE001 - le graphique est un plus, il ne doit pas empecher l'alerte
        log.warning("Graphique d'alerte indisponible", exc_info=True)
        return None
    values, starts = data["values"], data["starts_ms"]
    if not values:
        return None
    labels = {}
    for index in sorted({0, len(values) // 2, len(values) - 1}):
        labels[index] = datetime.fromtimestamp(starts[index] / 1000, timezone.utc).strftime("%H:%M")
    return render_chart(values, data["threshold"], labels)


def _record(channel, status, detail, recipients, now):
    return {"channel": channel, "status": status, "detail": detail, "recipients": recipients, "at": now}


def notify_email(cfg, rule, result, es, now, test=False):
    recipients = rule.get("email_recipients") or parse_addresses(cfg.get("ALERT_EMAIL_TO", ""))
    if not recipients:
        return _record("email", "skipped", "aucun destinataire (regle ou ALERT_EMAIL_TO)", [], now)
    values = template_values(cfg, rule, result, now)
    subject = rule.get("email_subject") or None
    if test:
        subject = "[TEST] " + (subject or "[LogWatch] [{severity}] {rule_name}")
    message = build_email(cfg, recipients, subject, rule.get("email_body"), values, build_chart(rule, es))
    try:
        send_email(cfg, message)
    except MailError as exc:
        log.error("Email d'alerte non envoye", extra={"context": {"rule_id": rule["rule_id"], "error": str(exc)}})
        return _record("email", "failed", str(exc), recipients, now)
    log.info("Email d'alerte envoye", extra={"context": {"rule_id": rule["rule_id"], "to": len(recipients)}})
    return _record("email", "sent", "email envoye", recipients, now)


def notify(cfg, rule, result, es, now=None, test=False):
    """Envoie l'alerte sur les canaux de la regle. Retourne la liste des resultats (un par canal)."""
    now = now or datetime.now(timezone.utc)
    records = []
    if "email" in rule.get("channels", []):
        records.append(notify_email(cfg, rule, result, es, now, test))
    return records
