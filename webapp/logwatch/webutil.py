"""Petits utilitaires communs aux routes web et a l'authentification (LW-85)."""
from urllib.parse import urlsplit

from flask import request


def safe_next(target):
    """Adresse de retour apres connexion : uniquement un chemin interne (jamais un autre site)."""
    if not target or not target.startswith("/") or target.startswith("//") or "\\" in target:
        return None
    parts = urlsplit(target)
    return target if not parts.scheme and not parts.netloc else None


def wants_html():
    """Un navigateur (formulaire) recoit du HTML ; curl, Swagger et les scripts recoivent du JSON."""
    best = request.accept_mimetypes.best_match(["application/json", "text/html"])
    return not request.is_json and best == "text/html"
