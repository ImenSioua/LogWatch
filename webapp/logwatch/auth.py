"""Authentification et sessions (LW-60) : comptes dans MongoDB, sessions dans Redis.

- Mot de passe : jamais stocke en clair, uniquement son hachage (werkzeug, scrypt + sel).
- Session : identifiant aleatoire dans un cookie HttpOnly ; le contenu vit dans Redis
  (`session:{sid}`, Hash, duree de vie limitee et renouvelee a chaque requete).
- Protection contre les essais repetes : blocage temporaire apres plusieurs echecs.
"""
import logging
import re
import secrets
import uuid
from datetime import datetime, timezone
from functools import wraps

from flask import Blueprint, current_app, flash, g, jsonify, redirect, render_template, request, url_for
from pymongo.errors import DuplicateKeyError, PyMongoError
from redis.exceptions import RedisError
from werkzeug.security import check_password_hash, generate_password_hash

from . import storage
from .webutil import safe_next, wants_html

bp = Blueprint("auth", __name__)
log = logging.getLogger("logwatch.auth")

ROLE_DEVOPS = "devops"
ROLE_ANALYSTE = "analyste"
ROLE_ADMIN = "admin"
ROLES = (ROLE_DEVOPS, ROLE_ANALYSTE, ROLE_ADMIN)

# Droits par role (fiche d'analyse : l'Administrateur herite des droits du DevOps ;
# l'Analyste consulte, il ne televerse pas).
UPLOAD_ROLES = (ROLE_DEVOPS, ROLE_ADMIN)
SEARCH_ROLES = ROLES
ADMIN_ROLES = (ROLE_ADMIN,)

COOKIE_NAME = "logwatch_sid"
USERNAME_RE = re.compile(r"^[a-z0-9._-]{3,32}$")
SID_RE = re.compile(r"^[A-Za-z0-9_-]{20,64}$")
MIN_PASSWORD_LENGTH = 10

# Hachage factice : on compare toujours un mot de passe, meme si l'utilisateur n'existe pas,
# pour que le temps de reponse ne revele pas quels comptes existent.
_DUMMY_HASH = generate_password_hash("mot-de-passe-factice")


class UserError(Exception):
    def __init__(self, code, message):
        super().__init__(message)
        self.code = code
        self.message = message


# ---------- comptes ----------

def create_user(username, password, role, email=None):
    """Cree un compte. Leve UserError si les donnees sont invalides ou le nom deja pris."""
    username = (username or "").strip().lower()
    if not USERNAME_RE.match(username):
        raise UserError("invalid_username", "Nom d'utilisateur invalide : 3 a 32 caracteres (a-z, 0-9, . _ -).")
    if role not in ROLES:
        raise UserError("invalid_role", f"Role invalide : choisissez parmi {', '.join(ROLES)}.")
    if len(password or "") < MIN_PASSWORD_LENGTH:
        raise UserError("weak_password", f"Mot de passe trop court : {MIN_PASSWORD_LENGTH} caracteres minimum.")
    document = {
        "user_id": uuid.uuid4().hex,
        "username": username,
        "email": email or None,
        "password_hash": generate_password_hash(password),
        "role": role,
        "preferences": {"theme": "light", "page_size": 50},
        "created_at": datetime.now(timezone.utc),
    }
    try:
        storage.users_collection().insert_one(document)
    except DuplicateKeyError:
        raise UserError("username_taken", "Ce nom d'utilisateur existe deja.") from None
    return document


def update_user(user_id, role=None, email=None, password=None):
    """Modifie role, email et/ou mot de passe. Retourne False si l'utilisateur n'existe pas."""
    changes = {}
    if role is not None:
        if role not in ROLES:
            raise UserError("invalid_role", f"Role invalide : choisissez parmi {', '.join(ROLES)}.")
        changes["role"] = role
    if email is not None:
        changes["email"] = email or None
    if password is not None:
        if len(password) < MIN_PASSWORD_LENGTH:
            raise UserError("weak_password", f"Mot de passe trop court : {MIN_PASSWORD_LENGTH} caracteres minimum.")
        changes["password_hash"] = generate_password_hash(password)
    if not changes:
        raise UserError("nothing_to_update", "Rien a modifier : envoyez role, email ou password.")
    result = storage.users_collection().update_one({"user_id": user_id}, {"$set": changes})
    if result.matched_count == 0:
        return False
    if "role" in changes or "password_hash" in changes:
        revoke_user_sessions(user_id)  # le nouveau role / mot de passe s'applique immediatement
    return True


def delete_user(user_id):
    """Supprime un compte et ferme ses sessions. Retourne False s'il n'existe pas."""
    result = storage.users_collection().delete_one({"user_id": user_id})
    if result.deleted_count == 0:
        return False
    revoke_user_sessions(user_id)
    return True


# ---------- sessions (Redis) ----------

def _session_key(sid):
    return f"session:{sid}"


def _user_sessions_key(user_id):
    return f"user_sessions:{user_id}"


def _fail_key(username):
    return f"login_fail:{username}"


def open_session(user):
    """Cree la session dans Redis et retourne son identifiant."""
    redis = storage.redis_client()
    sid = secrets.token_urlsafe(32)
    key = _session_key(sid)
    redis.hset(key, mapping={
        "user_id": user["user_id"],
        "username": user["username"],
        "role": user["role"],
        "created_at": datetime.now(timezone.utc).isoformat(),
    })
    redis.expire(key, current_app.config["SESSION_TTL_S"])
    # Index des sessions de l'utilisateur : permet de les fermer si son role ou son compte change.
    index_key = _user_sessions_key(user["user_id"])
    redis.sadd(index_key, sid)
    redis.expire(index_key, current_app.config["SESSION_TTL_S"])
    return sid


def load_session(sid):
    """Retourne les donnees de session (et renouvelle sa duree) ou None si absente/expiree."""
    if not sid or not SID_RE.match(sid):
        return None
    redis = storage.redis_client()
    key = _session_key(sid)
    data = redis.hgetall(key)
    if not data:
        return None
    redis.expire(key, current_app.config["SESSION_TTL_S"])
    return data


def close_session(sid):
    if sid and SID_RE.match(sid):
        storage.redis_client().delete(_session_key(sid))


def revoke_user_sessions(user_id):
    """Ferme toutes les sessions d'un utilisateur (changement de role/mot de passe, suppression)."""
    redis = storage.redis_client()
    index_key = _user_sessions_key(user_id)
    for sid in redis.smembers(index_key):
        redis.delete(_session_key(sid))
    redis.delete(index_key)


def _error(code, message, status):
    return jsonify({"error": code, "message": message}), status


def login_required(view):
    """Protege une route : 401 sans session valide, 503 si Redis est indisponible."""

    @wraps(view)
    def wrapper(*args, **kwargs):
        try:
            user = load_session(request.cookies.get(COOKIE_NAME))
        except RedisError:
            log.error("Redis indisponible pendant la verification de session", exc_info=True)
            return _error("service_unavailable", "Service temporairement indisponible.", 503)
        if user is None:
            return _error("not_authenticated", "Connexion requise.", 401)
        g.user = user
        return view(*args, **kwargs)

    return wrapper


def role_required(*roles):
    """Protege une route par role : 401 sans session, 403 si le role n'a pas le droit."""

    def decorator(view):
        @wraps(view)
        def wrapper(*args, **kwargs):
            if g.user["role"] not in roles:
                log.warning("Acces refuse", extra={"context": {
                    "username": g.user["username"], "role": g.user["role"], "path": request.path}})
                return _error("forbidden", "Votre role ne permet pas cette action.", 403)
            return view(*args, **kwargs)

        return login_required(wrapper)

    return decorator


# ---------- routes ----------

def _credentials():
    data = request.get_json(silent=True)
    if not isinstance(data, dict):
        data = request.form
    username = str(data.get("username", "")).strip().lower()
    password = str(data.get("password", ""))
    return username, password


def _is_locked(redis, username):
    return int(redis.get(_fail_key(username)) or 0) >= current_app.config["LOGIN_MAX_FAILURES"]


def _register_failure(redis, username):
    key = _fail_key(username)
    if redis.incr(key) == 1:
        redis.expire(key, current_app.config["LOGIN_LOCK_S"])


def _login_failed(code, message, status, username=""):
    """Reponse d'echec : page de connexion pour un navigateur, JSON pour les autres clients."""
    if wants_html():
        return render_template("login.html", error=message, username=username,
                               next_url=safe_next(request.form.get("next")) or ""), status
    return _error(code, message, status)


@bp.post("/login")
def login():
    username, password = _credentials()
    if not username or not password:
        return _login_failed("missing_credentials", "Nom d'utilisateur et mot de passe requis.", 400, username)
    try:
        redis = storage.redis_client()
        if _is_locked(redis, username):
            log.warning("Connexion bloquee (trop d'echecs)", extra={"context": {"username": username}})
            return _login_failed("too_many_attempts",
                                 "Trop de tentatives : reessayez dans quelques minutes.", 429, username)
        user = storage.users_collection().find_one({"username": username})
        password_ok = check_password_hash(user["password_hash"] if user else _DUMMY_HASH, password)
        if user is None or not password_ok:
            _register_failure(redis, username)
            log.warning("Connexion refusee", extra={"context": {"username": username}})
            return _login_failed("invalid_credentials", "Identifiants incorrects.", 401, username)
        redis.delete(_fail_key(username))
        sid = open_session(user)
    except (PyMongoError, RedisError):
        log.error("Service indisponible pendant la connexion", exc_info=True)
        return _login_failed("service_unavailable", "Service temporairement indisponible, reessayez.", 503, username)

    log.info("Connexion reussie", extra={"context": {"username": username, "role": user["role"]}})
    if wants_html():
        response = redirect(safe_next(request.form.get("next")) or url_for("pages.home"))
    else:
        response = jsonify({"user_id": user["user_id"], "username": user["username"], "role": user["role"]})
    response.set_cookie(
        COOKIE_NAME, sid,
        max_age=current_app.config["SESSION_TTL_S"],
        httponly=True,
        samesite="Lax",
        secure=current_app.config["COOKIE_SECURE"],
    )
    return response


@bp.post("/logout")
def logout():
    try:
        close_session(request.cookies.get(COOKIE_NAME))
    except RedisError:
        log.error("Redis indisponible pendant la deconnexion", exc_info=True)
        return _error("service_unavailable", "Service temporairement indisponible, reessayez.", 503)
    if wants_html():
        flash("Vous etes deconnecte.", "success")
        response = redirect(url_for("pages.login_form"))
    else:
        response = jsonify({"message": "Deconnecte."})
    response.delete_cookie(COOKIE_NAME)
    return response


@bp.get("/me")
@login_required
def me():
    return jsonify({"user_id": g.user["user_id"], "username": g.user["username"], "role": g.user["role"]})
