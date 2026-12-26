import io
import os

import pytest

from logwatch import create_app

CSV_HEADER = "timestamp,level,service,message,ip,user,response_time_ms\n"
CSV_OK = CSV_HEADER + "2026-12-25T09:00:01Z,INFO,webapp,Requete,10.0.0.1,alice,120\n"
JSON_OK = '{"timestamp": "2026-12-25T10:00:01Z", "level": "INFO", "service": "webapp", "message": "ok"}\n'


@pytest.fixture
def upload_dir(tmp_path):
    return tmp_path / "logs_input"


@pytest.fixture
def client(upload_dir):
    app = create_app({"TESTING": True, "SECRET_KEY": "t", "WTF_CSRF_ENABLED": False,
                      "UPLOAD_DIR": str(upload_dir)}, run_startup_checks=False)
    return app.test_client()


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


def test_txt_refused_with_clear_message(client):
    r = post(client, "logs.txt", "x")
    assert r.status_code == 400 and "TXT" in r.get_json()["message"]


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
    r = post(app.test_client(), "logs.csv", CSV_HEADER + "x" * 500)
    assert r.status_code == 413 and r.get_json()["error"] == "payload_too_large"


def test_csrf_is_enforced_and_token_works(upload_dir):
    app = create_app({"TESTING": True, "SECRET_KEY": "t", "UPLOAD_DIR": str(upload_dir)},
                     run_startup_checks=False)
    client = app.test_client()
    assert post(client, "logs.csv", CSV_OK).status_code == 400  # sans jeton CSRF
    token = client.get("/csrf-token").get_json()["csrf_token"]
    r = client.post("/upload", data={"file": (io.BytesIO(CSV_OK.encode()), "logs.csv")},
                    content_type="multipart/form-data", headers={"X-CSRFToken": token})
    assert r.status_code == 202
