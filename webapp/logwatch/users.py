"""Gestion des utilisateurs et des roles (LW-59, LW-61) : reservee a l'administrateur."""
import logging
from functools import wraps

from flask import Blueprint, g, jsonify, request
from pymongo.errors import PyMongoError
from redis.exceptions import RedisError

from . import storage
from .auth import ADMIN_ROLES, UserError, create_user, delete_user, role_required, update_user

bp = Blueprint("users", __name__)
log = logging.getLogger("logwatch.users")

PUBLIC_FIELDS = {"_id": 0, "password_hash": 0}  # le hachage ne sort jamais de la base


def _error(code, message, status):
    return jsonify({"error": code, "message": message}), status


def _public(user):
    out = {k: v for k, v in user.items() if k not in ("_id", "password_hash")}
    if out.get("created_at") is not None:
        out["created_at"] = out["created_at"].isoformat()
    return out


def handle_errors(view):
    """Traduit les erreurs de validation en 4xx et les pannes MongoDB/Redis en 503."""

    @wraps(view)
    def wrapper(*args, **kwargs):
        try:
            return view(*args, **kwargs)
        except UserError as exc:
            status = 409 if exc.code == "username_taken" else 400
            return _error(exc.code, exc.message, status)
        except (PyMongoError, RedisError):
            log.error("Service indisponible (gestion des utilisateurs)", exc_info=True)
            return _error("service_unavailable", "Service temporairement indisponible, reessayez.", 503)

    return wrapper


def _body():
    data = request.get_json(silent=True)
    return data if isinstance(data, dict) else {}


@bp.get("/users")
@role_required(*ADMIN_ROLES)
@handle_errors
def list_users():
    users = storage.users_collection().find({}, PUBLIC_FIELDS)
    return jsonify({"users": [_public(u) for u in sorted(users, key=lambda u: u["username"])]})


@bp.post("/users")
@role_required(*ADMIN_ROLES)
@handle_errors
def add_user():
    data = _body()
    user = create_user(str(data.get("username", "")), str(data.get("password", "")),
                       str(data.get("role", "")), data.get("email"))
    log.info("Utilisateur cree", extra={"context": {
        "username": user["username"], "role": user["role"], "by": g.user["username"]}})
    return jsonify(_public(user)), 201


@bp.patch("/users/<user_id>")
@role_required(*ADMIN_ROLES)
@handle_errors
def edit_user(user_id):
    data = _body()
    if user_id == g.user["user_id"] and "role" in data:
        return _error("cannot_modify_self", "Vous ne pouvez pas changer votre propre role.", 400)
    found = update_user(user_id, role=data.get("role"), email=data.get("email"), password=data.get("password"))
    if not found:
        return _error("user_not_found", "Utilisateur introuvable.", 404)
    log.info("Utilisateur modifie", extra={"context": {
        "user_id": user_id, "fields": sorted(k for k in data if k in ("role", "email", "password")),
        "by": g.user["username"]}})
    return jsonify(_public(storage.users_collection().find_one({"user_id": user_id})))


@bp.delete("/users/<user_id>")
@role_required(*ADMIN_ROLES)
@handle_errors
def remove_user(user_id):
    if user_id == g.user["user_id"]:
        return _error("cannot_modify_self", "Vous ne pouvez pas supprimer votre propre compte.", 400)
    if not delete_user(user_id):
        return _error("user_not_found", "Utilisateur introuvable.", 404)
    log.info("Utilisateur supprime", extra={"context": {"user_id": user_id, "by": g.user["username"]}})
    return jsonify({"message": "Utilisateur supprime."})
