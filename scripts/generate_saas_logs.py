#!/usr/bin/env python3
"""Genere des logs de demonstration du scenario D (application SaaS) au format JSON (un objet par ligne).

Champs : timestamp, level, service, message, ip, user, response_time_ms (obligatoires/habituels)
et endpoint, http_method, status_code, sql_query, query_time_ms, feature, tenant_id (mapping de
l'index template logs-saas). Les dates couvrent les N derniers jours jusqu'a maintenant.

Usage : python scripts/generate_saas_logs.py --count 3000 --days 7
Le fichier demo_saas_logs.json est ecrit dans le dossier courant ; il se televerse ensuite depuis la page Upload (type JSON).
"""
import argparse
import json
import random
from datetime import datetime, timedelta, timezone

OUTPUT_FILE = "demo_saas_logs.json"  # nom fixe : aucun chemin n'est accepte en argument
ENDPOINTS = [("/api/users", 40), ("/api/orders", 30), ("/api/login", 25), ("/api/reports", 12),
             ("/api/export", 8), ("/api/billing", 10)]
SLOW_ENDPOINTS = {"/api/reports": 900, "/api/export": 1500}  # temps de reponse de base (ms)
FEATURES = [("dashboard", 40), ("recherche", 30), ("export_csv", 14), ("rapports", 10),
            ("facturation", 6), ("cles_api", 3), ("webhooks", 1)]
SQL_QUERIES = [
    ("SELECT * FROM orders WHERE customer_id = ? ORDER BY created_at DESC", 350),
    ("SELECT COUNT(*) FROM events WHERE tenant_id = ? AND created_at > ?", 1800),
    ("SELECT u.*, p.* FROM users u JOIN permissions p ON p.user_id = u.id", 900),
    ("UPDATE invoices SET status = 'paid' WHERE id = ?", 120),
    ("SELECT * FROM audit_log WHERE action LIKE '%login%'", 4200),
    ("SELECT tenant_id, SUM(amount) FROM invoices GROUP BY tenant_id", 2600),
    ("DELETE FROM sessions WHERE expires_at < NOW()", 700),
    ("SELECT * FROM reports WHERE tenant_id = ? ORDER BY generated_at DESC LIMIT 100", 1500),
]


def pick(rng, weighted):
    items, weights = zip(*weighted)
    return rng.choices(items, weights=weights, k=1)[0]


def web_log(rng, ts, users):
    endpoint = pick(rng, ENDPOINTS)
    roll = rng.random()
    if roll < 0.07:
        status = rng.choice([500, 500, 502, 503])
    elif roll < 0.15:
        status = rng.choice([400, 401, 404, 429])
    else:
        status = 200
    base = SLOW_ENDPOINTS.get(endpoint, 120)
    rt = round(max(5, rng.gauss(base, base * 0.35)) * (2.5 if status >= 500 else 1), 1)
    level = "ERROR" if status >= 500 else "WARNING" if status >= 400 else "INFO"
    method = "POST" if endpoint in ("/api/login", "/api/orders") and rng.random() < 0.6 else "GET"
    return {"timestamp": ts, "level": level, "service": "nginx",
            "message": f"{method} {endpoint} {status}", "ip": ip(rng), "user": rng.choice(users),
            "response_time_ms": rt, "endpoint": endpoint, "http_method": method, "status_code": status,
            "tenant_id": f"tenant{rng.randint(1, 12)}"}


def app_log(rng, ts, users):
    feature = pick(rng, FEATURES)
    if rng.random() < 0.04:
        return {"timestamp": ts, "level": "ERROR", "service": "api",
                "message": f"Exception non geree dans la fonctionnalite {feature}", "ip": ip(rng),
                "user": rng.choice(users), "response_time_ms": round(rng.uniform(300, 3000), 1),
                "feature": feature, "tenant_id": f"tenant{rng.randint(1, 12)}"}
    level = "DEBUG" if rng.random() < 0.2 else "INFO"
    return {"timestamp": ts, "level": level, "service": "api", "message": f"Fonctionnalite utilisee : {feature}",
            "ip": ip(rng), "user": rng.choice(users), "response_time_ms": round(rng.uniform(20, 400), 1),
            "feature": feature, "tenant_id": f"tenant{rng.randint(1, 12)}"}


def db_log(rng, ts, users):
    query, base = rng.choice(SQL_QUERIES)
    qt = round(max(5, rng.gauss(base, base * 0.3)), 1)
    if rng.random() < 0.01:
        return {"timestamp": ts, "level": "CRITICAL", "service": "postgres",
                "message": "Deadlock detecte entre deux transactions", "ip": db_ip(rng),
                "user": "db_admin", "response_time_ms": 0, "query_time_ms": qt, "sql_query": query,
                "tenant_id": f"tenant{rng.randint(1, 12)}"}
    level = "WARNING" if qt >= 1000 else "INFO"
    return {"timestamp": ts, "level": level, "service": "postgres", "message": query, "ip": db_ip(rng),
            "user": "db_admin", "response_time_ms": qt, "query_time_ms": qt, "sql_query": query,
            "tenant_id": f"tenant{rng.randint(1, 12)}"}


def db_ip(rng):
    """Adresse privee d'un serveur de base de donnees (reseau interne)."""
    return f"10.0.0.{rng.randint(2, 9)}"


def ip(rng):
    return f"{rng.choice([41, 82, 154, 196, 203])}.{rng.randint(1, 254)}.{rng.randint(1, 254)}.{rng.randint(1, 254)}"


def generate(count, days, seed=42, now=None):
    rng = random.Random(seed)
    now = now or datetime.now(timezone.utc)
    users = [f"user{n:03d}" for n in range(1, 81)]
    rows = []
    for _ in range(count):
        moment = now - timedelta(seconds=rng.randint(0, days * 86400))
        ts = moment.strftime("%Y-%m-%dT%H:%M:%S.000Z")
        kind = rng.choices((web_log, app_log, db_log), weights=(55, 30, 15), k=1)[0]
        rows.append(kind(rng, ts, users))
    rows.sort(key=lambda r: r["timestamp"])
    return rows


def main():
    parser = argparse.ArgumentParser(description=__doc__.splitlines()[0])
    parser.add_argument("--count", type=int, default=3000)
    parser.add_argument("--days", type=int, default=7)
    parser.add_argument("--seed", type=int, default=42)
    args = parser.parse_args()
    rows = generate(args.count, args.days, args.seed)
    with open(OUTPUT_FILE, "w", encoding="utf-8", newline="\n") as out:
        for row in rows:
            out.write(json.dumps(row, ensure_ascii=False) + "\n")
    print(f"{len(rows)} logs ecrits dans {OUTPUT_FILE}")


if __name__ == "__main__":
    main()
