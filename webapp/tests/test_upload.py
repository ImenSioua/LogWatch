import io
import os

import pytest

from conftest import attach_fakes, login_as
from logwatch import create_app

CSV_HEADER = "timestamp,level,service,message,ip,user,response_time_ms\n"
CSV_OK = CSV_HEADER + "2026-12-25T09:00:01Z,INFO,webapp,Requete,10.0.0.1,alice,120\n"
JSON_OK = '{"timestamp": "2026-12-25T10:00:01Z", "level": "INFO", "service": "webapp", "message": "ok"}\n'


@pytest.fixture
def upload_dir(tmp_path):
    return tmp_path / "logs_input"


@pytest.fixture
def app(upload_dir):
    app = create_app({"TESTING": True, "SECRET_KEY": "t", "WTF_CSRF_ENABLED": False,
                      "UPLOAD_DIR": str(upload_dir)}, run_startup_checks=False)
    app.fakes = attach_fakes(app)  # (collection MongoDB, Redis) en memoire
    return app


@pytest.fixture
def client(app):
    client = app.test_client()
    login_as(client, app)
    return client


def post(client, name, content):
    if isinstance(content, str):
        content = content.encode("utf-8")
    return client.post("/upload", data={"file": (io.BytesIO(content), name)},
                       content_type="multipart/form-data")


def test_upload_csv_ok(client, upload_dir):
    r = post(client, "logs.csv", CSV_OK)
    assert r.status_code == 202
    body = r.get_json()
    assert body["file_type"] == "csv" and body["rows"] == 1
    assert body["original_name"] == "logs.csv"
    assert (upload_dir / f"{body['file_id']}.csv").read_text() == CSV_OK
    assert [p.name for p in upload_dir.iterdir()] == [f"{body['file_id']}.csv"]  # pas de .part


def test_upload_json_ok(client, upload_dir):
    r = post(client, "logs.json", JSON_OK + JSON_OK)
    assert r.status_code == 202
    body = r.get_json()
    assert body["file_type"] == "json" and body["rows"] == 2
    assert (upload_dir / f"{body['file_id']}.json").exists()


def test_no_file(client):
    r = client.post("/upload", data={}, content_type="multipart/form-data")
    assert r.status_code == 400 and r.get_json()["error"] == "no_file"


@pytest.mark.parametrize("name", ["virus.exe", "notes", "logs.csv.exe"])
def test_extension_refused(client, name):
    r = post(client, name, "x")
    assert r.status_code == 400 and r.get_json()["error"] == "unsupported_format"


TXT_OK = ("2026-12-25T09:00:01Z ERROR webapp Connexion refusee, base: indisponible\n"
          "2026-12-25T09:00:02Z INFO api Requete ok\n")


def test_upload_txt_ok_converted_to_csv(client, upload_dir):
    r = post(client, "logs.txt", TXT_OK)
    assert r.status_code == 202
    body = r.get_json()
    assert body["file_type"] == "txt" and body["rows"] == 2
    content = (upload_dir / f"{body['file_id']}.csv").read_text()  # depose en CSV pour Logstash
    assert content.splitlines()[0] == CSV_HEADER.strip()
    assert content.splitlines()[1] == '2026-12-25T09:00:01Z,ERROR,webapp,"Connexion refusee, base: indisponible",,,'
    assert [p.name for p in upload_dir.iterdir()] == [f"{body['file_id']}.csv"]


def test_txt_bad_line_reports_line_number(client, upload_dir):
    r = post(client, "logs.txt", TXT_OK + "ligne incomplete\n")
    body = r.get_json()
    assert r.status_code == 400 and body["error"] == "invalid_txt_row" and "Ligne 3" in body["message"]
    assert list(upload_dir.iterdir()) == []


def test_txt_empty_after_blank_lines(client):
    r = post(client, "logs.txt", "\n   \n")
    assert r.status_code == 400 and r.get_json()["error"] == "empty_file"


def test_empty_file(client):
    r = post(client, "logs.csv", b"")
    assert r.status_code == 400 and r.get_json()["error"] == "empty_file"


def test_csv_bad_header(client, upload_dir):
    r = post(client, "logs.csv", "a,b,c\n1,2,3\n")
    body = r.get_json()
    assert r.status_code == 400 and body["error"] == "invalid_csv_header"
    assert "attendu" in body["message"]
    assert not upload_dir.exists() or list(upload_dir.iterdir()) == []  # rien n'est injecte


def test_csv_bad_row_reports_line_number(client):
    content = CSV_OK + "ligne,incomplete\n"
    r = post(client, "logs.csv", content)
    body = r.get_json()
    assert r.status_code == 400 and body["error"] == "invalid_csv_row"
    assert "Ligne 3" in body["message"] and "2 colonne" in body["message"]


def test_csv_header_only(client):
    r = post(client, "logs.csv", CSV_HEADER)
    assert r.status_code == 400 and r.get_json()["error"] == "no_data"


def test_json_bad_line_reports_line_number(client, upload_dir):
    r = post(client, "logs.json", JSON_OK + '{"timestamp": "x"\n')
    body = r.get_json()
    assert r.status_code == 400 and body["error"] == "invalid_json"
    assert "Ligne 2" in body["message"]
    assert list(upload_dir.iterdir()) == []


def test_json_array_refused(client):
    r = post(client, "logs.json", '[{"a": 1}]')
    assert r.status_code == 400 and r.get_json()["error"] == "json_array_not_supported"


def test_json_not_an_object(client):
    r = post(client, "logs.json", "42\n")
    assert r.status_code == 400 and r.get_json()["error"] == "invalid_json"


def test_not_utf8(client):
    r = post(client, "logs.csv", b"\xff\xfe\x00bad")
    assert r.status_code == 400 and r.get_json()["error"] == "invalid_encoding"


def test_bom_and_crlf_are_normalized(client, upload_dir):
    content = b"\xef\xbb\xbf" + CSV_OK.replace("\n", "\r\n").encode("utf-8")
    r = post(client, "windows.csv", content)
    assert r.status_code == 202
    stored = (upload_dir / f"{r.get_json()['file_id']}.csv").read_bytes()
    assert stored == CSV_OK.encode("utf-8")


def test_blank_lines_are_ignored(client):
    r = post(client, "logs.json", "\n" + JSON_OK + "\n\n" + JSON_OK)
    assert r.status_code == 202 and r.get_json()["rows"] == 2


def test_filename_cannot_escape_upload_dir(client, upload_dir, tmp_path):
    r = post(client, "../../evil.csv", CSV_OK)
    assert r.status_code == 202
    body = r.get_json()
    assert "/" not in body["original_name"] and ".." not in body["original_name"]
    stored = [p for p in tmp_path.rglob("*") if p.is_file()]
    assert len(stored) == 1 and stored[0].parent == upload_dir
    assert stored[0].name == f"{body['file_id']}.csv"


def test_too_large_returns_413(upload_dir):
    app = create_app({"TESTING": True, "SECRET_KEY": "t", "WTF_CSRF_ENABLED": False,
                      "UPLOAD_DIR": str(upload_dir), "MAX_CONTENT_LENGTH": 100,
                      "MAX_UPLOAD_SIZE_MB": 1}, run_startup_checks=False)
    attach_fakes(app)
    client = app.test_client()
    login_as(client, app)
    r = post(client, "logs.csv", CSV_HEADER + "x" * 500)
    assert r.status_code == 413 and r.get_json()["error"] == "payload_too_large"


def test_csrf_is_enforced_and_token_works(upload_dir):
    app = create_app({"TESTING": True, "SECRET_KEY": "t", "UPLOAD_DIR": str(upload_dir)},
                     run_startup_checks=False)
    attach_fakes(app)
    client = app.test_client()
    login_as(client, app)
    assert post(client, "logs.csv", CSV_OK).status_code == 400  # sans jeton CSRF
    token = client.get("/csrf-token").get_json()["csrf_token"]
    r = client.post("/upload", data={"file": (io.BytesIO(CSV_OK.encode()), "logs.csv")},
                    content_type="multipart/form-data", headers={"X-CSRFToken": token})
    assert r.status_code == 202


# ---------- LW-50 : metadonnees MongoDB et file Redis ----------

import json  # noqa: E402

from pymongo.errors import ServerSelectionTimeoutError  # noqa: E402
from redis.exceptions import ConnectionError as RedisConnectionError  # noqa: E402


def test_metadata_saved_in_mongodb(app, client):
    r = post(client, "logs.csv", CSV_OK)
    body = r.get_json()
    assert body["status"] == "pending"
    collection, _ = app.fakes
    doc = collection.find_one({"file_id": body["file_id"]})
    assert doc["original_name"] == "logs.csv"
    assert doc["file_type"] == "csv"
    assert doc["size_bytes"] == body["size_bytes"]
    assert doc["rows_total"] == 1
    assert doc["status"] == "pending"
    assert doc["logs_count"] == 0
    assert doc["error_message"] is None
    assert doc["uploaded_by"] == "u_test"
    assert doc["uploaded_at"] is not None


def test_job_pushed_in_redis_queue(app, client):
    body = post(client, "logs.json", JSON_OK + JSON_OK).get_json()
    _, redis = app.fakes
    assert len(redis.queues["queue:ingestion"]) == 1
    job = json.loads(redis.queues["queue:ingestion"][0])
    assert job["file_id"] == body["file_id"]
    assert job["file_type"] == "json" and job["rows"] == 2
    assert "enqueued_at" in job


def test_refused_file_leaves_no_metadata_and_no_job(app, client):
    r = post(client, "logs.csv", "mauvais,en-tete\n1,2\n")
    assert r.status_code == 400
    collection, redis = app.fakes
    assert collection.docs == [] and redis.queues == {}


def test_mongodb_down_returns_503_and_nothing_ingested(app, client, upload_dir):
    collection, redis = app.fakes
    collection.fail = ServerSelectionTimeoutError("mongo down")
    r = post(client, "logs.csv", CSV_OK)
    assert r.status_code == 503 and r.get_json()["error"] == "service_unavailable"
    assert redis.queues == {}
    assert list(upload_dir.iterdir()) == []  # rien de visible par Logstash, pas de .part


def test_redis_down_marks_file_failed_and_nothing_ingested(app, client, upload_dir):
    collection, redis = app.fakes
    redis.fail = RedisConnectionError("redis down")
    r = post(client, "logs.csv", CSV_OK)
    assert r.status_code == 503 and r.get_json()["error"] == "service_unavailable"
    assert len(collection.docs) == 1
    assert collection.docs[0]["status"] == "failed"
    assert collection.docs[0]["error_message"]
    assert list(upload_dir.iterdir()) == []


def test_each_upload_has_its_own_document(app, client):
    a = post(client, "a.csv", CSV_OK).get_json()["file_id"]
    b = post(client, "a.csv", CSV_OK).get_json()["file_id"]
    collection, redis = app.fakes
    assert a != b and len(collection.docs) == 2 and len(redis.queues["queue:ingestion"]) == 2


def test_ensure_indexes_creates_status_and_uploaded_at():
    from conftest import FakeCollection
    from logwatch.storage import ensure_indexes
    col = FakeCollection()
    ensure_indexes(col)
    keys = [k for k, _ in col.indexes]
    assert "status" in keys and "uploaded_at" in keys and "file_id" in keys


def test_upload_requires_login(app):
    r = post(app.test_client(), "logs.csv", CSV_OK)  # client sans session
    assert r.status_code == 401
    assert r.get_json()["error"] == "not_authenticated"
    assert app.fakes[0].docs == []  # rien n'est enregistre
