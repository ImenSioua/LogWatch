"""Pages web (LW-85) : mise en page commune, connexion, accueil. Les pages sont protegees par la session Redis."""
import logging
from functools import wraps

from flask import Blueprint, current_app, g, redirect, render_template, request, url_for
from flask_wtf.csrf import generate_csrf
from redis.exceptions import RedisError

from .alert_rules import CHANNELS, NUMERIC_FIELDS, SEVERITIES, WINDOWS
from .auth import COOKIE_NAME, UPLOAD_ROLES, load_session
from .search import LEVELS
from .webutil import safe_next

bp = Blueprint("pages", __name__)
log = logging.getLogger("logwatch.pages")

# Menu des maquettes : Accueil, Upload, Recherche, Fichiers, Historique, Kibana.
# Un lien n'apparait que si sa page existe (il s'ajoute tout seul quand le ticket de la page est livre).
NAV_ITEMS = (
    ("home", "Accueil", "pages.home"),
    ("upload", "Upload", "pages.upload_page"),
    ("search", "Recherche", "pages.search_page"),
    ("files", "Fichiers", "pages.files_page"),
    ("history", "Historique", "pages.history_page"),
    ("kibana", "Kibana", "pages.kibana_page"),
    ("alerts", "Alertes", "pages.alerts_page"),
)

ROLE_LABELS = {"devops": "DevOps", "analyste": "Analyste", "admin": "Administrateur"}


def page_login_required(view):
    """Protege une page : sans session, redirection vers /login (retour vers la page demandee ensuite)."""

    @wraps(view)
    def wrapper(*args, **kwargs):
        try:
            user = load_session(request.cookies.get(COOKIE_NAME))
        except RedisError:
            log.error("Redis indisponible pendant la verification de session", exc_info=True)
            return render_template("error.html", code=503, title="Service indisponible",
                                   message="Le service est temporairement indisponible, reessayez dans un instant."), 503
        if user is None:
            target = request.full_path if request.query_string else request.path
            return redirect(url_for("pages.login_form", next=target))
        g.user = user
        return view(*args, **kwargs)

    return wrapper


@bp.app_context_processor
def inject_globals():
    user = g.get("user")
    nav = [(key, label, endpoint) for key, label, endpoint in NAV_ITEMS if endpoint in current_app.view_functions]
    return {"has_page": lambda endpoint: endpoint in current_app.view_functions, "nav_items": nav, "current_user": user, "role_label": ROLE_LABELS.get(user["role"], user["role"]) if user else None,
            "csrf_token": generate_csrf}


@bp.get("/login")
def login_form():
    try:
        if load_session(request.cookies.get(COOKIE_NAME)) is not None:
            return redirect(safe_next(request.args.get("next")) or url_for("pages.home"))
    except RedisError:
        pass  # la page de connexion reste affichee ; l'erreur apparaitra a l'envoi du formulaire
    return render_template("login.html", next_url=safe_next(request.args.get("next")) or "", error=None, username="")


@bp.get("/")
@page_login_required
def home():
    return render_template("home.html", kibana_url=current_app.config["KIBANA_URL"])


@bp.get("/upload")
@page_login_required
def upload_page():
    cfg = current_app.config
    return render_template("upload.html", can_upload=g.user["role"] in UPLOAD_ROLES,
                           max_mb=cfg["MAX_UPLOAD_SIZE_MB"])


@bp.get("/recherche")
@page_login_required
def search_page():
    return render_template("search.html", levels=LEVELS)


@bp.get("/resultats")
@page_login_required
def results_page():
    cfg = current_app.config
    return render_template("results.html", page_size=cfg["SEARCH_PAGE_SIZE"],
                           max_page=cfg["SEARCH_MAX_RESULT_WINDOW"] // cfg["SEARCH_PAGE_SIZE"],
                           export_max=cfg["EXPORT_MAX_ROWS"])


@bp.get("/kibana")
@page_login_required
def kibana_page():
    cfg = current_app.config
    base = cfg["KIBANA_URL"].rstrip("/")
    full = base + cfg["KIBANA_FULL_PATH"]
    separator = "&" if "?" in cfg["KIBANA_FULL_PATH"] else "?"
    # Les parametres d'embarquement vont dans la partie apres '#' (routeur de Kibana) : on les ajoute a la fin.
    embed = full + separator + cfg["KIBANA_EMBED_PARAMS"]
    return render_template("kibana.html", kibana_url=base, kibana_full_url=full, kibana_embed_url=embed)


@bp.get("/fichiers")
@page_login_required
def files_page():
    return render_template("files.html")


@bp.get("/historique")
@page_login_required
def history_page():
    return render_template("history.html")

@bp.get("/alertes")
@page_login_required
def alerts_page():
    return render_template("alerts.html", can_edit=g.user["role"] in UPLOAD_ROLES)
    
@bp.get("/alertes/regles")
@page_login_required
def alert_rules_page():
    return render_template("alert_rules.html", can_edit=g.user["role"] in UPLOAD_ROLES, windows=list(WINDOWS),
                           severities=SEVERITIES, numeric_fields=NUMERIC_FIELDS, channels=CHANNELS)
