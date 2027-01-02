"""Envoi d'email d'alerte (LW-106, LW-113) : template personnalisable et configuration SMTP.

Cahier des charges, module G, "Notifications multi-canaux - Email" : configuration SMTP, template
d'email personnalisable, graphique du probleme en piece jointe, lien vers la recherche concernee.
"""
import re
import smtplib
import ssl
from email.message import EmailMessage

DEFAULT_SUBJECT = "[LogWatch] [{severity}] {rule_name}"
DEFAULT_BODY = """Bonjour,

La règle d'alerte « {rule_name} » vient de se déclencher.

Gravité : {severity}
Déclenchée le : {triggered_at}
Fenêtre d'analyse : {window}
Constat : {message}

Logs concernés : {search_link}
Tableau de bord des alertes : {alerts_link}

Exemples de logs :
{samples}

Le graphique de l'évolution est joint à ce message (image PNG).

-- LogWatch"""
PLACEHOLDERS = ("rule_name", "description", "severity", "triggered_at", "window", "value", "message",
                "search_link", "alerts_link", "samples")

_PLACEHOLDER = re.compile(r"\{(\w+)\}")
_EMAIL = re.compile(r"^[^@\s,;<>]+@[^@\s,;<>.]+(?:\.[^@\s,;<>.]+)+$")  # les points separent les labels : pas de retour arriere


class MailError(Exception):
    """L'email n'a pas pu etre envoye (SMTP absent, refuse ou injoignable)."""


def is_valid_address(address):
    return len(address) <= 254 and bool(_EMAIL.match(address))


def parse_addresses(raw):
    """'a@x.fr, b@y.fr' -> ['a@x.fr', 'b@y.fr'] (adresses invalides ignorees)."""
    parts = re.split(r"[,;\s]+", raw or "")
    return [p for p in parts if p and is_valid_address(p)]


def fill(template, values):
    """Remplace {nom} par sa valeur ; un nom inconnu reste tel quel (jamais d'execution de code)."""
    return _PLACEHOLDER.sub(lambda m: str(values.get(m.group(1), m.group(0))), template)


def build_email(cfg, recipients, subject_template, body_template, values, chart_png=None):
    message = EmailMessage()
    subject = fill(subject_template or DEFAULT_SUBJECT, values)
    message["Subject"] = " ".join(subject.split())  # un objet tient sur une ligne (pas d'injection d'en-tete)
    message["From"] = cfg["SMTP_FROM"]
    message["To"] = ", ".join(recipients)
    message.set_content(fill(body_template or DEFAULT_BODY, values))
    if chart_png:
        message.add_attachment(chart_png, maintype="image", subtype="png", filename="graphique-alerte.png")
    return message


def _tls_context():
    """Contexte TLS qui verifie le certificat du serveur et son nom (valeurs par defaut, rendues explicites)."""
    context = ssl.create_default_context()
    context.check_hostname = True
    context.verify_mode = ssl.CERT_REQUIRED
    return context


def send_email(cfg, message):
    host = cfg["SMTP_HOST"]
    if not host:
        raise MailError("serveur SMTP non configure (variable SMTP_HOST)")
    try:
        with smtplib.SMTP(host, cfg["SMTP_PORT"], timeout=cfg["SMTP_TIMEOUT_S"]) as smtp:
            if cfg["SMTP_STARTTLS"]:
                smtp.starttls(context=_tls_context())
            if cfg["SMTP_USER"]:
                smtp.login(cfg["SMTP_USER"], cfg["SMTP_PASSWORD"])
            smtp.send_message(message)
    except (smtplib.SMTPException, OSError) as exc:
        raise MailError(f"envoi impossible : {type(exc).__name__}") from exc
