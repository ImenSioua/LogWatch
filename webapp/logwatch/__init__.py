"""LogWatch - application factory (LW-39, LW-40, LW-65)."""
import logging
import re
import uuid

from flask import Flask, g, jsonify, render_template, request
from flask_wtf.csrf import CSRFProtect, generate_csrf

from .alert_rules import bp as alert_rules_bp
from .alerts import bp as alerts_bp
from .api import bp as api_bp
from .auth import bp as auth_bp
from .clients import check_all
from .config import Config
from .docs import bp as docs_bp
from .logging_config import setup_logging
from .pages import bp as pages_bp
from .ratelimit import init_rate_limit
from .search import bp as search_bp
from .storage import ensure_all_indexes
from .uploads import bp as uploads_bp
from .users import bp as users_bp
from .webutil import wants_html

TRACE_RE = re.compile(r"^[A-Za-z0-9-]{8,64}$")
csrf = CSRFProtect()


def create_app(test_config=None, run_startup_checks=True):
    app = Flask(__name__)
    app.config.from_object(Config)
    if test_config:
        app.config.update(test_config)

    setup_logging(app.config["LOG_LEVEL"])
    log = logging.getLogger("logwatch")
    csrf.init_app(app)
    init_rate_limit(app)

    @app.before_request
    def start_trace():
        incoming = request.headers.get("X-Trace-Id", "")
        g.trace_id = incoming if TRACE_RE.match(incoming) else str(uuid.uuid4())

    @app.after_request
    def end_trace(response):
        response.headers["X-Trace-Id"] = g.get("trace_id", "-")
        return response

    @app.get("/csrf-token")
    def csrf_token():
        # Jeton CSRF pour les clients non navigateur (curl, Postman) : a renvoyer
        # dans l'en-tete X-CSRFToken avec le cookie de session.
        return jsonify({"csrf_token": generate_csrf()})

    @app.get("/health")
    def health():
        return jsonify({"status": "ok", "service": "webapp"})

    app.register_blueprint(api_bp)
    app.register_blueprint(docs_bp)
    app.register_blueprint(pages_bp)
    app.register_blueprint(auth_bp)
    app.register_blueprint(uploads_bp)
    app.register_blueprint(search_bp)
    app.register_blueprint(users_bp)
    app.register_blueprint(alert_rules_bp)
    app.register_blueprint(alerts_bp)

    @app.errorhandler(404)
    def not_found(_e):
        if wants_html():
            return render_template("error.html", code=404, title="Page introuvable",
                                   message="La page demandee n'existe pas."), 404
        return jsonify({"error": "not_found", "message": "Ressource introuvable"}), 404

    @app.errorhandler(405)
    def not_allowed(_e):
        return jsonify({"error": "method_not_allowed", "message": "Methode non autorisee"}), 405

    @app.errorhandler(413)
    def too_large(_e):
        mb = app.config["MAX_UPLOAD_SIZE_MB"]
        return jsonify({"error": "payload_too_large",
                        "message": f"Fichier trop volumineux (max {mb} Mo)"}), 413

    @app.errorhandler(500)
    def server_error(_e):
        log.error("Erreur interne", exc_info=True)
        return jsonify({"error": "internal_error", "message": "Erreur interne du serveur"}), 500

    if run_startup_checks:
        for name, res in check_all(app.config).items():
            if res["ok"]:
                log.info("Connexion %s OK", name, extra={"context": {"service": name, "detail": res["detail"]}})
            else:
                log.error("Connexion %s impossible", name,
                          extra={"context": {"service": name, "detail": res["detail"]}})
        try:
            with app.app_context():
                ensure_all_indexes()
            log.info("Index MongoDB OK")
        except Exception:  # noqa: BLE001 - l'app doit demarrer meme si MongoDB est absent
            log.error("Creation des index MongoDB impossible", exc_info=True)
    return app
