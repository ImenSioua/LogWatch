import pytest
from conftest import FakeCollection, FakeRedis, login_as
from pymongo.errors import ServerSelectionTimeoutError
from redis.exceptions import ConnectionError as RedisConnectionError

from logwatch import create_app
from logwatch.auth import ROLES, UserError, create_user
from logwatch.storage import ensure_all_indexes, ensure_users_indexes

PASSWORD = "mot-de-passe-solide"


@pytest.fixture
def app():
    app = create_app({"TESTING": True, "SECRET_KEY": "t", "WTF_CSRF_ENABLED": False,
                      "LOGIN_MAX_FAILURES": 3}, run_startup_checks=False)
    app.users = FakeCollection()
    app.extensions["users_collection"] = app.users
    app.redis = FakeRedis()
    app.extensions["redis"] = app.redis
    return app


@pytest.fixture
def client(app):
    return app.test_client()


@pytest.fixture
def user(app):
    with app.app_context():
        return create_user("Imen", PASSWORD, "admin", "imen@example.com")


def login(client, username="imen", password=PASSWORD):
    return client.post("/login", json={"username": username, "password": password})


# ---------- comptes ----------

def test_create_user_hashes_password(app, user):
    stored = app.users.docs[0]
    assert stored["username"] == "imen"
    assert stored["role"] == "admin"
    assert PASSWORD not in stored["password_hash"] and stored["password_hash"].startswith("scrypt:")
    assert stored["user_id"] and stored["created_at"] and stored["preferences"]


@pytest.mark.parametrize("username,password,role,code", [
    ("x", PASSWORD, "admin", "invalid_username"),
    ("bad name!", PASSWORD, "admin", "invalid_username"),
    ("imen", PASSWORD, "root", "invalid_role"),
    ("imen", "court", "admin", "weak_password"),
])
def test_create_user_refuses_invalid_data(app, username, password, role, code):
    with app.app_context(), pytest.raises(UserError) as exc:
        create_user(username, password, role)
    assert exc.value.code == code
    assert app.users.docs == []


def test_username_must_be_unique(app, user):
    ensure_users_indexes(app.users)
    with app.app_context(), pytest.raises(UserError) as exc:
        create_user("IMEN", PASSWORD, "devops")
    assert exc.value.code == "username_taken"
    assert len(app.users.docs) == 1


def test_roles_are_the_three_of_the_cahier():
    assert ROLES == ("devops", "analyste", "admin")


def test_users_index_is_unique_on_username():
    col = FakeCollection()
    ensure_users_indexes(col)
    assert col.indexes == [("username", {"unique": True})]


def test_all_indexes_include_users(app):
    app.extensions["files_collection"] = FakeCollection()
    app.extensions["search_history_collection"] = FakeCollection()
    app.extensions["alert_rules_collection"] = FakeCollection()
    app.extensions["alerts_collection"] = FakeCollection()
    with app.app_context():
        ensure_all_indexes()
    assert ("username", {"unique": True}) in app.users.indexes
    assert ("rule_id", {"unique": True}) in app.extensions["alert_rules_collection"].indexes
    assert ("status", {}) in app.extensions["alerts_collection"].indexes


# ---------- connexion ----------

def test_login_ok_creates_session_and_cookie(app, client, user):
    r = login(client)
    assert r.status_code == 200
    body = r.get_json()
    assert body["username"] == "imen" and body["role"] == "admin" and "password_hash" not in body
    cookie = r.headers["Set-Cookie"]
    assert "logwatch_sid=" in cookie and "HttpOnly" in cookie and "SameSite=Lax" in cookie
    (key, session), = app.redis.hashes.items()
    assert key.startswith("session:") and session["user_id"] == user["user_id"]
    assert app.redis.ttls[key] == 3600  # duree de vie limitee


def test_login_accepts_form_data(client, user):
    r = client.post("/login", data={"username": "imen", "password": PASSWORD})
    assert r.status_code == 200


def test_login_wrong_password(app, client, user):
    r = login(client, password="mauvais-mot-de-passe")
    assert r.status_code == 401 and r.get_json()["error"] == "invalid_credentials"
    assert "Set-Cookie" not in r.headers and app.redis.hashes == {}


def test_unknown_user_gets_same_answer_as_wrong_password(client, user):
    unknown = login(client, username="inconnu")
    wrong = login(client, password="mauvais-mot-de-passe")
    assert unknown.status_code == wrong.status_code == 401
    assert unknown.get_json() == wrong.get_json()


@pytest.mark.parametrize("payload", [{}, {"username": "imen"}, {"password": PASSWORD}])
def test_login_missing_fields(client, payload):
    r = client.post("/login", json=payload)
    assert r.status_code == 400 and r.get_json()["error"] == "missing_credentials"


def test_account_is_locked_after_repeated_failures(app, client, user):
    for _ in range(3):
        assert login(client, password="mauvais-mot-de-passe").status_code == 401
    r = login(client)  # meme avec le bon mot de passe
    assert r.status_code == 429 and r.get_json()["error"] == "too_many_attempts"
    assert app.redis.hashes == {}
    assert app.redis.ttls["login_fail:imen"] == 900


def test_successful_login_resets_failure_counter(app, client, user):
    login(client, password="mauvais-mot-de-passe")
    assert app.redis.values["login_fail:imen"] == "1"
    assert login(client).status_code == 200
    assert "login_fail:imen" not in app.redis.values


def test_login_when_redis_down(app, client, user):
    app.redis.fail_all = RedisConnectionError("down")
    r = login(client)
    assert r.status_code == 503 and r.get_json()["error"] == "service_unavailable"


def test_login_when_mongo_down(app, client):
    class Broken:
        def find_one(self, _flt):
            raise ServerSelectionTimeoutError("down")

    app.extensions["users_collection"] = Broken()
    assert login(client).status_code == 503


# ---------- session, /me, deconnexion ----------

def test_me_requires_login(client):
    r = client.get("/me")
    assert r.status_code == 401 and r.get_json()["error"] == "not_authenticated"


def test_me_after_login(client, user):
    login(client)
    r = client.get("/me")
    assert r.status_code == 200 and r.get_json()["username"] == "imen"


def test_session_is_renewed_on_each_request(app, client, user):
    login(client)
    (key,) = app.redis.hashes
    app.redis.ttls[key] = 5
    client.get("/me")
    assert app.redis.ttls[key] == 3600


def test_expired_session_is_refused(app, client, user):
    login(client)
    app.redis.hashes.clear()  # Redis a supprime la session (expiration)
    assert client.get("/me").status_code == 401


@pytest.mark.parametrize("sid", ["court", "a" * 100, "../../etc", "bad sid with spaces!!!!!!!"])
def test_malformed_session_id_is_refused(client, sid):
    client.set_cookie("logwatch_sid", sid)
    assert client.get("/me").status_code == 401


def test_redis_down_on_protected_route(app, client):
    login_as(client, app)
    app.redis.fail_all = RedisConnectionError("down")
    assert client.get("/me").status_code == 503


def test_logout_deletes_session(app, client, user):
    login(client)
    assert client.post("/logout").status_code == 200
    assert app.redis.hashes == {}
    assert client.get("/me").status_code == 401


def test_logout_without_session_is_harmless(client):
    assert client.post("/logout").status_code == 200


# ---------- pages publiques / protegees ----------

@pytest.mark.parametrize("path", ["/login", "/health", "/csrf-token"])
def test_public_routes_need_no_login(client, path):
    assert client.get(path).status_code == 200


def test_login_requires_csrf_token_when_enabled():
    app = create_app({"TESTING": True, "SECRET_KEY": "t"}, run_startup_checks=False)
    app.extensions["redis"] = FakeRedis()
    app.extensions["users_collection"] = FakeCollection()
    r = app.test_client().post("/login", json={"username": "imen", "password": PASSWORD})
    assert r.status_code == 400  # jeton CSRF manquant


# ---------- commande de creation de compte ----------

def test_cli_creates_user(app, monkeypatch, capsys):
    from logwatch import create_user as cli

    monkeypatch.setenv("LOGWATCH_NEW_PASSWORD", PASSWORD)
    monkeypatch.setattr(cli, "create_app", lambda **kw: app)
    assert cli.main(["--username", "Imen", "--role", "admin"]) == 0
    assert "Compte cree : imen (role admin)" in capsys.readouterr().out
    assert app.users.docs[0]["username"] == "imen"
    assert ("username", {"unique": True}) in app.users.indexes


def test_cli_reports_errors(app, monkeypatch, capsys):
    from logwatch import create_user as cli

    monkeypatch.setenv("LOGWATCH_NEW_PASSWORD", "court")
    monkeypatch.setattr(cli, "create_app", lambda **kw: app)
    assert cli.main(["--username", "imen", "--role", "admin"]) == 1
    assert "trop court" in capsys.readouterr().err
    assert app.users.docs == []


def test_cli_refuses_unknown_role(app, monkeypatch):
    from logwatch import create_user as cli

    with pytest.raises(SystemExit):
        cli.main(["--username", "imen", "--role", "root"])
