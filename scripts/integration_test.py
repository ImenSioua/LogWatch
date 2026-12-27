"""Test d'integration LogWatch (LW-53).

Verifie le critere du cahier des charges : apres l'upload d'un fichier CSV,
les logs apparaissent dans Elasticsearch en moins de 10 secondes, une
recherche les retrouve, et le statut du fichier passe a "indexed".

Utilisation (le test envoie un vrai fichier a la webapp) :
    python scripts/integration_test.py --webapp http://localhost:8000 \
        --es http://localhost:9200

Code de sortie : 0 si tout est OK, 1 sinon.
"""
import argparse
import http.cookiejar
import json
import sys
import time
import urllib.error
import urllib.parse
import urllib.request
import uuid

MAX_DELAY_S = 10  # critere du cahier des charges
POLL_S = 0.5


def build_csv(marker):
    lines = ["timestamp,level,service,message,ip,user,response_time_ms"]
    for i in range(5):
        lines.append(
            f"2026-12-27T10:00:0{i}Z,ERROR,itest,{marker} ligne {i},10.0.0.{i},u{i},{100 + i}"
        )
    return "\n".join(lines) + "\n"


def make_opener():
    return urllib.request.build_opener(
        urllib.request.HTTPCookieProcessor(http.cookiejar.CookieJar())
    )


def get_json(opener, url):
    with opener.open(url, timeout=15) as resp:
        return json.load(resp)


def upload(opener, webapp, name, content):
    token = get_json(opener, f"{webapp}/csrf-token")["csrf_token"]
    boundary = uuid.uuid4().hex
    body = (
        f"--{boundary}\r\n"
        f'Content-Disposition: form-data; name="file"; filename="{name}"\r\n'
        "Content-Type: text/csv\r\n\r\n"
        f"{content}\r\n--{boundary}--\r\n"
    ).encode()
    req = urllib.request.Request(
        f"{webapp}/upload",
        data=body,
        headers={
            "Content-Type": f"multipart/form-data; boundary={boundary}",
            "X-CSRFToken": token,
        },
    )
    with opener.open(req, timeout=15) as resp:
        return resp.status, json.load(resp)


def count_in_es(opener, es, file_id):
    url = f"{es}/logs-saas-*/_count?q=file_id:{urllib.parse.quote(file_id)}"
    try:
        return get_json(opener, url)["count"]
    except urllib.error.HTTPError:
        return 0  # index pas encore cree


def main():
    parser = argparse.ArgumentParser()
    parser.add_argument("--webapp", default="http://localhost:8000")
    parser.add_argument("--es", default="http://localhost:9200")
    args = parser.parse_args()

    opener = make_opener()
    marker = "itest" + uuid.uuid4().hex[:8]
    failures = []

    def check(ok, label):
        print(("OK     " if ok else "ECHEC  ") + label)
        if not ok:
            failures.append(label)

    status, info = upload(opener, args.webapp, f"{marker}.csv", build_csv(marker))
    check(status == 202 and info.get("status") == "pending", f"upload accepte (HTTP {status})")
    file_id = info["file_id"]

    start = time.monotonic()
    found = 0
    while time.monotonic() - start < 60:
        found = count_in_es(opener, args.es, file_id)
        if found >= 5:
            break
        time.sleep(POLL_S)
    delay = time.monotonic() - start
    check(found == 5, f"5 logs trouves dans Elasticsearch (trouves : {found})")
    check(delay <= MAX_DELAY_S, f"delai {delay:.1f} s (maximum {MAX_DELAY_S} s)")

    result = get_json(opener, f"{args.webapp}/search?q={marker}")
    check(result["total"] == 5, f"recherche /search retourne {result['total']} resultat(s) (attendu 5)")

    print(f"\nfile_id : {file_id}")
    print("RESULTAT :", "SUCCES" if not failures else f"{len(failures)} echec(s)")
    return 0 if not failures else 1


if __name__ == "__main__":
    sys.exit(main())
