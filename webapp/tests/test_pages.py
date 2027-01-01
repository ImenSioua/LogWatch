"""Tests des pages web : connexion, accueil, mise en page, page 404 (LW-85)."""
import pytest
from conftest import FakeCollection, FakeRedis, login_as

from logwatch import create_app
from logwatch.auth import create_user
from logwatch.webutil import safe_next

PASSWORD = "mot-de-passe-solide"
HTML = {"Accept": "text/html,application/xhtml+xml"}


@pytest.fixture
def app():
    app = create_app({"TESTING": True, "SECRET_KEY": "t", "WTF_CSRF_ENABLED": False}, run_startup_checks=False)
    app.extensions["users_collection"] = FakeCollection()
    app.extensions["redis"] = FakeRedis()
    with app.app_context():
        create_user("imen", PASSWORD, "admin", "imen@example.com")
    return app


@pytest.fixture
def client(app):
    return app.test_client()


def form_login(client, password=PASSWORD, next_url=""):
    return client.post("/login", data={"username": "imen", "password": password, "next": next_url}, headers=HTML)


def test_login_page_is_public_and_has_form(client):
    r = client.get("/login")
    assert r.status_code == 200
    page = r.data.decode()
    assert 'name="username"' in page
    assert 'name="password"' in page
    assert 'name="csrf_token"' in page
    assert "bootstrap.min.css" in page
    assert 'name="viewport"' in page


def test_home_requires_session(client):
    r = client.get("/")
    assert r.status_code == 302
    assert r.headers["Location"].startswith("/login")


def test_form_login_redirects_home_and_opens_session(client):
    r = form_login(client)
    assert r.status_code == 302
    assert r.headers["Location"] == "/"
    home = client.get("/")
    assert home.status_code == 200
    page = home.data.decode()
    assert "Dashboard" in page
    assert "Administrateur" in page
    assert "Deconnexion" in page
    assert "IT Business School" in page


def test_form_login_wrong_password_shows_error(client):
    r = form_login(client, password="faux-faux-faux")
    assert r.status_code == 401
    assert "Identifiants incorrects." in r.data.decode()
    assert "logwatch_sid" not in r.headers.get("Set-Cookie", "")


def test_login_redirects_back_to_requested_page(client):
    r = form_login(client, next_url="/api/docs")
    assert r.headers["Location"] == "/api/docs"


@pytest.mark.parametrize("target", ["https://evil.example/", "//evil.example", "javascript:alert(1)", "/\\evil", ""])
def test_open_redirect_is_refused(client, target):
    assert safe_next(target) is None
    assert form_login(client, next_url=target).headers["Location"] == "/"


def test_safe_next_accepts_internal_path():
    assert safe_next("/search?level=ERROR") == "/search?level=ERROR"


def test_logged_in_user_skips_login_page(client):
    form_login(client)
    r = client.get("/login")
    assert r.status_code == 302
    assert r.headers["Location"] == "/"


def test_logout_form_redirects_to_login(client):
    form_login(client)
    r = client.post("/logout", headers=HTML)
    assert r.status_code == 302
    assert r.headers["Location"].endswith("/login")
    assert client.get("/").status_code == 302


def test_json_login_still_returns_json(client):
    r = client.post("/login", json={"username": "imen", "password": PASSWORD})
    assert r.status_code == 200
    assert r.get_json()["role"] == "admin"
    assert client.post("/login", json={"username": "imen", "password": "x"}).get_json()["error"] == "invalid_credentials"


def test_404_page_for_browser_json_for_api(client, app):
    login_as(client, app)
    page = client.get("/n-existe-pas", headers=HTML)
    assert page.status_code == 404
    assert "Page introuvable" in page.data.decode()
    api = client.get("/n-existe-pas")
    assert api.status_code == 404
    assert api.get_json()["error"] == "not_found"


def test_static_bootstrap_is_served_locally(client):
    assert client.get("/static/vendor/bootstrap/bootstrap.min.css").status_code == 200
    assert client.get("/static/vendor/bootstrap/bootstrap.bundle.min.js").status_code == 200


def test_menu_lists_only_existing_pages(client):
    form_login(client)
    page = client.get("/").data.decode()
    assert ">Accueil<" in page
    assert 'aria-current="page"' in page
    for label in ("Accueil", "Upload", "Recherche", "Fichiers", "Historique", "Kibana"):
        assert f">{label}<" in page
    assert "Documentation de l'API" in page
    assert "Role : Administrateur" in page


def test_home_dashboard_structure(client):
    form_login(client)
    page = client.get("/").data.decode()
    for element in ("kpi-total", "kpi-today", "kpi-errors", "kpi-files", "chart-days", "chart-levels", "latest-logs"):
        assert f'id="{element}"' in page
    assert "chart.umd.js" in page
    assert "dashboard.js" in page
    assert "<script>" not in page  # aucun script integre : tout vient de fichiers statiques
    assert 'href="http://localhost:5601"' in page
    assert "Ouvrir Kibana" in page
    assert "Uploader des logs" in page


def test_dashboard_assets_are_served(client):
    assert client.get("/static/js/dashboard.js").status_code == 200
    assert client.get("/static/vendor/chartjs/chart.umd.js").status_code == 200


def test_upload_page_requires_login(client):
    r = client.get("/upload", headers=HTML)
    assert r.status_code == 302
    assert r.headers["Location"].startswith("/login")


def test_upload_page_for_admin_has_form_and_no_inline_script(client):
    form_login(client)
    r = client.get("/upload")
    page = r.data.decode()
    assert r.status_code == 200
    assert 'id="dropzone"' in page
    assert 'id="file-type"' in page
    assert 'id="btn-send"' in page
    assert 'id="recent-files"' in page
    assert 'data-max-mb="50"' in page
    assert "js/upload.js" in page
    assert "<script>" not in page


def test_upload_page_for_analyste_hides_form(app, client):
    login_as(client, app, role="analyste")
    page = client.get("/upload").data.decode()
    assert "ne permet pas d'uploader" in page
    assert 'id="dropzone"' not in page
    assert 'id="recent-files"' in page


def test_menu_shows_upload_link(client):
    form_login(client)
    page = client.get("/").data.decode()
    assert ">Upload<" in page


def test_search_page_has_filters_and_recent_searches(client):
    form_login(client)
    r = client.get("/recherche")
    page = r.data.decode()
    assert r.status_code == 200
    for needle in ('name="q"', 'name="date_from"', 'name="date_to"', 'id="level-menu"', 'id="service-menu"',
                   'id="recent-searches"', 'id="btn-reset"', 'js/search.js'):
        assert needle in page
    assert page.count('name="level"') == 5  # DEBUG, INFO, WARNING, ERROR, CRITICAL
    assert 'action="/resultats"' in page
    assert "<script>" not in page


def test_results_page_structure(client):
    form_login(client)
    r = client.get("/resultats")
    page = r.data.decode()
    assert r.status_code == 200
    for needle in ('data-page-size="50"', 'data-max-page="200"', 'data-export-max="10000"', 'id="export-csv"',
                   'id="pager"', 'id="detail-modal"', 'data-key="date"', 'data-key="level"', 'data-key="service"',
                   'js/results.js'):
        assert needle in page
    assert "<script>" not in page


@pytest.mark.parametrize("path", ["/recherche", "/resultats"])
def test_search_pages_require_login(client, path):
    r = client.get(path, headers=HTML)
    assert r.status_code == 302
    assert r.headers["Location"].startswith("/login")


def test_menu_shows_search_link(client):
    form_login(client)
    page = client.get("/").data.decode()
    assert ">Recherche<" in page


def test_kibana_page_embeds_kibana(client):
    form_login(client)
    r = client.get("/kibana")
    page = r.data.decode()
    assert r.status_code == 200
    assert '<iframe' in page
    assert 'src="http://localhost:5601/app/dashboards#/view/logwatch-overview?embed=true&amp;show-time-filter=true&amp;hide-filter-bar=true"' in page
    assert 'href="http://localhost:5601/app/dashboards#/view/logwatch-overview"' in page
    assert 'title="Kibana"' in page
    assert 'target="_blank" rel="noopener noreferrer"' in page
    assert "<script>" not in page


def test_kibana_page_requires_login(client):
    r = client.get("/kibana", headers=HTML)
    assert r.status_code == 302
    assert r.headers["Location"].startswith("/login")


def test_kibana_url_is_configurable(app, client):
    app.config["KIBANA_URL"] = "http://kibana.example:5601/"
    app.config["KIBANA_FULL_PATH"] = "/app/dashboards#/view/abc"
    app.config["KIBANA_EMBED_PARAMS"] = "embed=true"
    form_login(client)
    page = client.get("/kibana").data.decode()
    assert 'src="http://kibana.example:5601/app/dashboards#/view/abc?embed=true"' in page
    assert 'href="http://kibana.example:5601/app/dashboards#/view/abc"' in page


def test_menu_shows_kibana_link(client):
    form_login(client)
    assert ">Kibana<" in client.get("/").data.decode()


def test_files_page_structure(client):
    form_login(client)
    r = client.get("/fichiers")
    page = r.data.decode()
    assert r.status_code == 200
    for needle in ('id="f-status"', 'id="f-from"', 'id="f-to"', 'id="files-body"', 'id="pager"',
                   'data-key="name"', 'data-key="date"', 'data-key="size"', 'data-key="status"', 'data-key="logs"',
                   'js/common.js', 'js/files.js', "En attente"):
        assert needle in page
    assert "<script>" not in page


def test_files_page_requires_login_and_is_in_menu(client):
    assert client.get("/fichiers", headers=HTML).status_code == 302
    form_login(client)
    assert ">Fichiers<" in client.get("/").data.decode()


def test_history_page_structure_and_menu(client):
    form_login(client)
    r = client.get("/historique")
    page = r.data.decode()
    assert r.status_code == 200
    for needle in ('id="history-body"', 'id="pager"', "Date/Heure", "R&eacute;sultats", 'js/history.js'):
        assert needle in page
    assert "<script>" not in page
    assert ">Historique<" in client.get("/").data.decode()


def test_history_page_requires_login(client):
    assert client.get("/historique", headers=HTML).status_code == 302


def test_alert_rules_page_has_the_form_of_the_cahier(client):
    form_login(client)
    r = client.get("/alertes/regles")
    page = r.data.decode()
    assert r.status_code == 200
    for needle in ('id="rule-form"', 'id="rule-name"', 'id="rule-description"', 'id="cond-type"',
                   "Seuil num&eacute;rique", "Pattern de texte (regex)", "Absence de logs (silence alarm)",
                   "Anomalie d&eacute;tect&eacute;e", 'id="rule-window"', '<option value="5m">', '<option value="24h">',
                   'id="rule-severity"', ">Low<", ">Critical<", 'id="rule-query"', "&Eacute;diteur de requ&ecirc;te",
                   'id="btn-test"', 'id="btn-save"', 'id="rules-body"', "js/alert_rules.js"):
        assert needle in page, needle
    assert "<script>" not in page
    assert ">Alertes<" in client.get("/").data.decode()


def test_alert_rules_page_is_read_only_for_analyste(app, client):
    login_as(client, app, role="analyste")
    page = client.get("/alertes/regles").data.decode()
    assert 'id="rule-form"' not in page and 'data-can-edit="no"' in page and 'id="rules-body"' in page


def test_alert_rules_page_requires_login(client):
    assert client.get("/alertes/regles", headers=HTML).status_code == 302



def test_alerts_dashboard_page_structure(client):
    form_login(client)
    r = client.get("/alertes")
    page = r.data.decode()
    assert r.status_code == 200
    for needle in ('id="alerts-root"', 'id="active-body"', 'id="history-body"', 'id="chart-per-day"', 'id="top-body"',
                   'id="kpi-mttr"', "Alertes actives", "Historique des alertes", "Top 10", "MTTR", "js/alerts.js",
                   "/alertes/regles"):
        assert needle in page, needle
    assert "<script>" not in page
    assert 'href="/alertes"' in client.get("/").data.decode()  # le menu pointe vers le dashboard


def test_alerts_dashboard_is_read_only_for_analyste(app, client):
    login_as(client, app, role="analyste")
    assert 'data-can-edit="no"' in client.get("/alertes").data.decode()
    assert client.get("/alertes", headers=HTML).status_code == 200


def test_alerts_dashboard_requires_login(client):
    assert client.get("/alertes", headers=HTML).status_code == 302