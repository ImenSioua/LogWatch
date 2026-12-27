import io

import pytest
from conftest import FakeCollection, FakeRedis, FakeSearchES, attach_fakes, login_as, make_hit
from pymongo.errors import ServerSelectionTimeoutError

from logwatch import create_app
from logwatch.auth import ADMIN_ROLES, SEARCH_ROLES, UPLOAD_ROLES, create_user

PASSWORD = "mot-de-passe-solide"
CSV_OK = ("timestamp,level,service,message,ip,user,response_time_ms\n"
          "2026-12-25T09:00:01Z,INFO,webapp,Requete,10.0.0.1,alice,120\n")


@pytest.fixture
def app(tmp_path):
    app = create_app({"TESTING": True, "SECRET_KEY": "t", "WTF_CSRF_ENABLED": False,
                      "UPLOAD_DIR": str(tmp_path / "up")}, run_startup_checks=False)
    attach_fakes(app)  # fichiers, Redis, utilisateurs
    app.extensions["search_history_collection"] = FakeCollection()
    app.extensions["es"] = FakeSearchES([make_hit(1)])
    app.users = app.extensions["users_collection"]
    app.redis = app.extensions["redis"]
    return app


def client_as(app, role, user_id="u_test"):
    client = app.test_client()
    login_as(client, app, role=role, user_id=user_id)
    return client


@pytest.fixture
def admin_client(app):
    with app.app_context():
        admin = create_user("admin1", PASSWORD, "admin")
    return client_as(app, "admin", admin["user_id"]), admin


def make_user(app, username="bob", role="analyste"):
    with app.app_context():
        return create_user(username, PASSWORD, role)


# ---------- droits par role ----------

def test_permissions_follow_the_fiche_danalyse():
    assert UPLOAD_ROLES == ("devops", "admin")           # l'Analyste ne televerse pas
    assert SEARCH_ROLES == ("devops", "analyste", "admin")
    assert ADMIN_ROLES == ("admin",)                     # l'Admin herite du DevOps + gere les comptes


@pytest.mark.parametrize("role,status", [("devops", 202), ("admin", 202), ("analyste", 403)])
def test_upload_rights_by_role(app, role, status):
    r = client_as(app, role).post("/upload", data={"file": (io.BytesIO(CSV_OK.encode()), "a.csv")},
                                  content_type="multipart/form-data")
    assert r.status_code == status
    if status == 403:
        assert r.get_json()["error"] == "forbidden"
        assert app.extensions["files_collection"].docs == []


@pytest.mark.parametrize("role", ["devops", "analyste", "admin"])
def test_every_role_can_search(app, role):
    assert client_as(app, role).get("/search?q=x").status_code == 200


@pytest.mark.parametrize("role", ["devops", "analyste"])
def test_only_admin_manages_users(app, role):
    client = client_as(app, role)
    assert client.get("/users").status_code == 403
    assert client.post("/users", json={}).status_code == 403
    assert client.patch("/users/x", json={"role": "devops"}).status_code == 403
    assert client.delete("/users/x").status_code == 403


def test_users_routes_need_login(app):
    assert app.test_client().get("/users").status_code == 401


# ---------- gestion des utilisateurs ----------

def test_list_users_hides_password_hash(app, admin_client):
    client, _ = admin_client
    make_user(app)
    body = client.get("/users").get_json()
    assert [u["username"] for u in body["users"]] == ["admin1", "bob"]
    assert all("password_hash" not in u and "_id" not in u for u in body["users"])
    assert body["users"][0]["created_at"].startswith("20")


def test_create_user_via_api(app, admin_client):
    client, _ = admin_client
    r = client.post("/users", json={"username": "Carla", "password": PASSWORD, "role": "devops",
                                    "email": "c@example.com"})
    assert r.status_code == 201
    body = r.get_json()
    assert body["username"] == "carla" and body["role"] == "devops" and "password_hash" not in body
    assert PASSWORD not in app.users.docs[-1]["password_hash"]


@pytest.mark.parametrize("payload,status,code", [
    ({"username": "x", "password": PASSWORD, "role": "devops"}, 400, "invalid_username"),
    ({"username": "carla", "password": PASSWORD, "role": "root"}, 400, "invalid_role"),
    ({"username": "carla", "password": "court", "role": "devops"}, 400, "weak_password"),
    ({}, 400, "invalid_username"),
])
def test_create_user_refuses_invalid_data(app, admin_client, payload, status, code):
    client, _ = admin_client
    r = client.post("/users", json=payload)
    assert r.status_code == status and r.get_json()["error"] == code
    assert len(app.users.docs) == 1  # seul l'admin existe


def test_create_duplicate_user_is_409(app, admin_client):
    client, _ = admin_client
    app.users.create_index("username", unique=True)
    make_user(app, "bob")
    r = client.post("/users", json={"username": "bob", "password": PASSWORD, "role": "devops"})
    assert r.status_code == 409 and r.get_json()["error"] == "username_taken"


def test_change_role_applies_immediately(app, admin_client):
    client, _ = admin_client
    bob = make_user(app)
    # session ouverte de bob (role analyste)
    app.redis.hset("session:" + "b" * 32, {"user_id": bob["user_id"], "username": "bob", "role": "analyste"})
    app.redis.sadd(f"user_sessions:{bob['user_id']}", "b" * 32)
    r = client.patch(f"/users/{bob['user_id']}", json={"role": "devops"})
    assert r.status_code == 200 and r.get_json()["role"] == "devops"
    assert app.users.find_one({"username": "bob"})["role"] == "devops"
    assert ("session:" + "b" * 32) not in app.redis.hashes  # ancienne session fermee


def test_change_password_closes_sessions_and_new_password_works(app, admin_client):
    client, _ = admin_client
    bob = make_user(app)
    r = client.patch(f"/users/{bob['user_id']}", json={"password": "nouveau-mot-de-passe"})
    assert r.status_code == 200
    anonymous = app.test_client()
    assert anonymous.post("/login", json={"username": "bob", "password": PASSWORD}).status_code == 401
    assert anonymous.post("/login", json={"username": "bob", "password": "nouveau-mot-de-passe"}).status_code == 200


def test_email_change_keeps_sessions(app, admin_client):
    client, _ = admin_client
    bob = make_user(app)
    app.redis.hset("session:" + "b" * 32, {"user_id": bob["user_id"]})
    app.redis.sadd(f"user_sessions:{bob['user_id']}", "b" * 32)
    assert client.patch(f"/users/{bob['user_id']}", json={"email": "b@example.com"}).status_code == 200
    assert ("session:" + "b" * 32) in app.redis.hashes


@pytest.mark.parametrize("payload,code", [
    ({}, "nothing_to_update"),
    ({"role": "root"}, "invalid_role"),
    ({"password": "court"}, "weak_password"),
])
def test_edit_user_refuses_invalid_data(app, admin_client, payload, code):
    client, _ = admin_client
    bob = make_user(app)
    r = client.patch(f"/users/{bob['user_id']}", json=payload)
    assert r.status_code == 400 and r.get_json()["error"] == code


def test_edit_unknown_user_is_404(admin_client):
    client, _ = admin_client
    r = client.patch("/users/inconnu", json={"role": "devops"})
    assert r.status_code == 404 and r.get_json()["error"] == "user_not_found"


def test_admin_cannot_change_own_role_or_delete_self(app, admin_client):
    client, admin = admin_client
    assert client.patch(f"/users/{admin['user_id']}", json={"role": "analyste"}).status_code == 400
    r = client.delete(f"/users/{admin['user_id']}")
    assert r.status_code == 400 and r.get_json()["error"] == "cannot_modify_self"
    assert app.users.find_one({"username": "admin1"})["role"] == "admin"


def test_admin_can_change_own_password(admin_client):
    client, admin = admin_client
    assert client.patch(f"/users/{admin['user_id']}", json={"password": "autre-mot-de-passe"}).status_code == 200


def test_delete_user_closes_sessions(app, admin_client):
    client, _ = admin_client
    bob = make_user(app)
    app.redis.hset("session:" + "b" * 32, {"user_id": bob["user_id"]})
    app.redis.sadd(f"user_sessions:{bob['user_id']}", "b" * 32)
    assert client.delete(f"/users/{bob['user_id']}").status_code == 200
    assert app.users.find_one({"username": "bob"}) is None
    assert app.redis.hashes.get("session:" + "b" * 32) is None
    assert client.delete(f"/users/{bob['user_id']}").status_code == 404


def test_login_registers_session_index(app):
    bob = make_user(app)
    c = app.test_client()
    assert c.post("/login", json={"username": "bob", "password": PASSWORD}).status_code == 200
    assert len(app.redis.sets[f"user_sessions:{bob['user_id']}"]) == 1


def test_mongo_down_gives_503(app, admin_client):
    client, _ = admin_client

    class Broken:
        def find(self, *a, **k):
            raise ServerSelectionTimeoutError("down")

    app.extensions["users_collection"] = Broken()
    r = client.get("/users")
    assert r.status_code == 503 and r.get_json()["error"] == "service_unavailable"
