"""Tests d'integration et de l'API REST de LogWatch (LW-53, LW-63).

Verifie, sur la stack qui tourne :
  - le critere du cahier des charges : apres l'upload d'un CSV, les logs sont dans
    Elasticsearch en moins de 10 secondes ;
  - la connexion / deconnexion et la protection des routes (401 sans session) ;
  - les endpoints /search et /api/v1 (logs, logs/<id>, files, stats) et leurs erreurs.

Le mot de passe n'est jamais ecrit dans une commande : variable LOGWATCH_PASSWORD
ou saisie au clavier.

Utilisation (depuis la racine du projet, stack demarree) :
    docker run --rm -it --network logwatch_elk-net -v "${PWD}\\scripts:/s" python:3.11-slim \
        python /s/integration_test.py --user imen \
        --webapp http://webapp:8000 --es http://elasticsearch:9200

Le test cree un fichier "itest....csv" (5 logs) : voir "Nettoyage" dans le README.
Code de sortie : 0 si tout est OK, 1 sinon.
"""
import argparse
import getpass
import http.cookiejar
import json
import os
import sys
import time
import urllib.error
import urllib.parse
import urllib.request
import uuid

MAX_DELAY_S = 10   # critere du cahier des charges
STATUS_WAIT_S = 60
POLL_S = 0.5


class Client:
    """Petit client HTTP avec cookies (session) et jeton CSRF."""

    def __init__(self, base):
        self.base = base.rstrip("/")
        self.opener = urllib.request.build_opener(urllib.request.HTTPCookieProcessor(http.cookiejar.CookieJar()))
        self._csrf = None

    def request(self, method, path, body=None, headers=None):
        """Retourne (code HTTP, JSON). Les codes 4xx/5xx ne levent pas d'exception."""
        req = urllib.request.Request(self.base + path, data=body, method=method, headers=headers or {})
        try:
            with self.opener.open(req, timeout=20) as resp:
                return resp.status, json.load(resp)
        except urllib.error.HTTPError as exc:
            try:
                return exc.code, json.load(exc)
            except ValueError:
                return exc.code, {}

    def csrf(self):
        if self._csrf is None:
            self._csrf = self.request("GET", "/csrf-token")[1]["csrf_token"]
        return self._csrf

    def get(self, path):
        return self.request("GET", path)

    def post_json(self, path, payload):
        return self.request("POST", path, json.dumps(payload).encode(),
                            {"Content-Type": "application/json", "X-CSRFToken": self.csrf()})

    def post(self, path):
        return self.request("POST", path, b"", {"X-CSRFToken": self.csrf()})

    def upload(self, name, content):
        boundary = uuid.uuid4().hex
        body = (f"--{boundary}\r\n"
                f'Content-Disposition: form-data; name="file"; filename="{name}"\r\n'
                "Content-Type: text/csv\r\n\r\n"
                f"{content}\r\n--{boundary}--\r\n").encode()
        return self.request("POST", "/upload", body, {
            "Content-Type": f"multipart/form-data; boundary={boundary}", "X-CSRFToken": self.csrf()})


def build_csv(marker):
    lines = ["timestamp,level,service,message,ip,user,response_time_ms"]
    for i in range(5):
        lines.append(f"2026-12-27T10:00:0{i}Z,ERROR,itest,{marker} ligne {i},10.0.0.{i},u{i},{100 + i}")
    return "\n".join(lines) + "\n"


def count_in_es(es, file_id):
    url = f"{es.rstrip('/')}/logs-saas-*/_count?q=file_id:{urllib.parse.quote(file_id)}"
    try:
        with urllib.request.urlopen(url, timeout=15) as resp:
            return json.load(resp)["count"]
    except urllib.error.HTTPError:
        return 0  # index pas encore cree


def wait_for(fn, timeout_s):
    start = time.monotonic()
    while time.monotonic() - start < timeout_s:
        value = fn()
        if value:
            return value, time.monotonic() - start
        time.sleep(POLL_S)
    return None, time.monotonic() - start


def main():
    parser = argparse.ArgumentParser()
    parser.add_argument("--webapp", default="http://localhost:8000")
    parser.add_argument("--es", default="http://localhost:9200")
    parser.add_argument("--user", default="imen")
    args = parser.parse_args()
    password = os.environ.get("LOGWATCH_PASSWORD") or getpass.getpass(f"Mot de passe de {args.user} : ")

    failures = []

    def check(ok, label):
        print(("OK     " if ok else "ECHEC  ") + label)
        if not ok:
            failures.append(label)

    client = Client(args.webapp)
    marker = "itest" + uuid.uuid4().hex[:8]

    print("== Acces et connexion ==")
    check(client.get("/api/v1/stats")[0] == 401, "API sans connexion : 401")
    check(client.post_json("/login", {"username": args.user, "password": "mauvais-mot-de-passe"})[0] == 401,
          "mauvais mot de passe : 401")
    code, me = client.post_json("/login", {"username": args.user, "password": password})
    check(code == 200 and me.get("username") == args.user, f"connexion reussie (role {me.get('role')})")
    check(client.get("/me")[1].get("username") == args.user, "GET /me retourne l'utilisateur connecte")

    print("\n== Upload et ingestion (critere du cahier : moins de 10 s) ==")
    code, info = client.upload(f"{marker}.csv", build_csv(marker))
    check(code == 202 and info.get("status") == "pending", f"upload accepte (HTTP {code})")
    file_id = info.get("file_id", "")
    found, delay = wait_for(lambda: count_in_es(args.es, file_id) >= 5, 60)
    check(bool(found), "5 logs trouves dans Elasticsearch")
    check(delay <= MAX_DELAY_S, f"delai {delay:.1f} s (maximum {MAX_DELAY_S} s)")

    print("\n== API : fichiers ==")
    def indexed_file():
        _, body = client.get(f"/api/v1/files?status=indexed&page_size=100")
        return next((f for f in body.get("files", []) if f["file_id"] == file_id), None)

    entry, _ = wait_for(indexed_file, STATUS_WAIT_S)
    check(entry is not None, "le fichier passe au statut indexed (GET /api/v1/files?status=indexed)")
    check(bool(entry) and entry["logs_count"] == 5 and entry["original_name"] == f"{marker}.csv",
          "nom et nombre de logs (5) corrects")
    code, body = client.get("/api/v1/files?sort=date&order=desc&page_size=1")
    check(code == 200 and body["files"][0]["file_id"] == file_id, "tri par date decroissante : le plus recent en premier")
    check(client.get("/api/v1/files?status=inconnu")[0] == 400, "statut invalide : 400")

    print("\n== API : logs ==")
    code, body = client.get(f"/api/v1/logs?q={marker}")
    check(code == 200 and body["total"] == 5, f"GET /api/v1/logs?q=... : {body.get('total')} resultat(s) (attendu 5)")
    check(client.get(f"/search?q={marker}")[1].get("total") == 5, "GET /search retrouve les memes 5 logs")
    log_id = body["results"][0]["id"] if body.get("results") else "x"
    code, detail = client.get(f"/api/v1/logs/{log_id}")
    check(code == 200 and marker in detail.get("log", {}).get("message", ""), "GET /api/v1/logs/<id> : detail du log")
    check(client.get("/api/v1/logs/inconnu")[0] == 404, "log inconnu : 404")
    check(client.get("/api/v1/logs?level=FATAL")[0] == 400, "niveau invalide : 400")

    print("\n== API : statistiques ==")
    code, stats = client.get("/api/v1/stats")
    check(code == 200 and stats.get("total_logs", 0) >= 5 and stats.get("files_uploaded", 0) >= 1,
          f"GET /api/v1/stats (logs {stats.get('total_logs')}, fichiers {stats.get('files_uploaded')})")
    check(stats.get("error_logs", 0) >= 5 and stats.get("logs_today", 0) >= 0, "logs en erreur comptes")

    print("\n== Deconnexion ==")
    check(client.post("/logout")[0] == 200, "deconnexion")
    check(client.get("/api/v1/stats")[0] == 401, "apres deconnexion : 401")

    print(f"\nfile_id du test : {file_id}")
    print("RESULTAT :", "SUCCES" if not failures else f"{len(failures)} echec(s)")
    return 0 if not failures else 1


if __name__ == "__main__":
    sys.exit(main())
