"""Configuration lue depuis les variables d'environnement (jamais de secret dans le code)."""
import os


class Config:
    SECRET_KEY = os.environ.get("FLASK_SECRET_KEY", "")
    MAX_UPLOAD_SIZE_MB = int(os.environ.get("MAX_UPLOAD_SIZE_MB", "50"))
    MAX_CONTENT_LENGTH = MAX_UPLOAD_SIZE_MB * 1024 * 1024
    LOG_LEVEL = os.environ.get("LOG_LEVEL", "INFO")

    # Dossier partage avec Logstash (lecture seule cote Logstash)
    UPLOAD_DIR = os.environ.get("UPLOAD_DIR", "/data/logs_input")

    REDIS_HOST = os.environ.get("REDIS_HOST", "redis")
    REDIS_PORT = int(os.environ.get("REDIS_PORT", "6379"))
    REDIS_PASSWORD = os.environ.get("REDIS_PASSWORD", "")

    ELASTICSEARCH_HOST = os.environ.get("ELASTICSEARCH_HOST", "http://elasticsearch:9200")

    MONGO_HOST = os.environ.get("MONGO_HOST", "mongodb")
    MONGO_PORT = int(os.environ.get("MONGO_PORT", "27017"))
    MONGO_USER = os.environ.get("MONGO_USER", "")
    MONGO_PASSWORD = os.environ.get("MONGO_PASSWORD", "")
    MONGO_DB = os.environ.get("MONGO_DB", "logwatch")

    # Worker de suivi de l'ingestion (LW-51)
    INGESTION_TIMEOUT_S = int(os.environ.get("INGESTION_TIMEOUT_S", "300"))  # delai maximum par fichier
    INGESTION_POLL_S = float(os.environ.get("INGESTION_POLL_S", "2"))        # frequence de verification
    INGESTION_STABLE_S = int(os.environ.get("INGESTION_STABLE_S", "20"))     # comptage inchange = termine
    WORKER_HEARTBEAT_FILE = os.environ.get("WORKER_HEARTBEAT_FILE", "/run/logwatch/worker_alive")

    # Worker d'alerting (LW-105, LW-112)
    ALERT_CHECK_INTERVAL_S = max(5, int(os.environ.get("ALERT_CHECK_INTERVAL_S", "60")))  # verification des regles

    # Recherche (LW-54)
    SEARCH_PAGE_SIZE = int(os.environ.get("SEARCH_PAGE_SIZE", "50"))        # 50 logs par page (cahier)
    SEARCH_TIMEOUT_S = int(os.environ.get("SEARCH_TIMEOUT_S", "10"))        # delai maximum d'une recherche
    KIBANA_URL = os.environ.get("KIBANA_URL", "http://localhost:5601")        # lien du bouton "Ouvrir Kibana"
    KIBANA_FULL_PATH = os.environ.get("KIBANA_FULL_PATH", "/app/dashboards#/view/logwatch-overview")  # dashboard (LW-72), lien "nouvel onglet"
    KIBANA_EMBED_PARAMS = os.environ.get("KIBANA_EMBED_PARAMS", "embed=true&show-time-filter=true&hide-filter-bar=true")  # affichage epure dans l'iframe (LW-92)
    SEARCH_CACHE_TTL_S = int(os.environ.get("SEARCH_CACHE_TTL_S", "60"))      # cache Redis des recherches (0 = desactive)
    RATE_LIMIT_PER_MIN = int(os.environ.get("RATE_LIMIT_PER_MIN", "100"))     # requetes API par minute et par utilisateur (0 = desactive)
    EXPORT_MAX_ROWS = int(os.environ.get("EXPORT_MAX_ROWS", "10000"))      # lignes max d'un export CSV
    SEARCH_MAX_RESULT_WINDOW = int(os.environ.get("SEARCH_MAX_RESULT_WINDOW", "10000"))  # limite d'Elasticsearch

    # Authentification (LW-60)
    SESSION_TTL_S = int(os.environ.get("SESSION_TTL_S", "3600"))            # duree d'une session (conception : 3600 s)
    LOGIN_MAX_FAILURES = int(os.environ.get("LOGIN_MAX_FAILURES", "5"))     # echecs avant blocage
    LOGIN_LOCK_S = int(os.environ.get("LOGIN_LOCK_S", "900"))               # duree du blocage (15 min)
    COOKIE_SECURE = os.environ.get("COOKIE_SECURE", "false").lower() == "true"  # true derriere HTTPS

    # Notifications par email (LW-106, LW-113) : aucun secret dans le code, tout vient de l'environnement
    SMTP_HOST = os.environ.get("SMTP_HOST", "")                             # vide = envoi par email desactive
    SMTP_PORT = int(os.environ.get("SMTP_PORT", "587"))
    SMTP_USER = os.environ.get("SMTP_USER", "")
    SMTP_PASSWORD = os.environ.get("SMTP_PASSWORD", "")
    SMTP_STARTTLS = os.environ.get("SMTP_STARTTLS", "false").lower() == "true"  # true avec un vrai serveur SMTP
    SMTP_FROM = os.environ.get("SMTP_FROM", "logwatch@logwatch.local")
    SMTP_TIMEOUT_S = int(os.environ.get("SMTP_TIMEOUT_S", "10"))
    ALERT_EMAIL_TO = os.environ.get("ALERT_EMAIL_TO", "")                   # destinataires par defaut (separes par des virgules)
    APP_BASE_URL = os.environ.get("APP_BASE_URL", "http://localhost:8000").rstrip("/")  # liens places dans les emails
