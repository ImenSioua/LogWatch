# LogWatch

Plateforme SaaS de monitoring et d'analyse de logs, construite avec la stack ELK, MongoDB, Redis et une application web Flask.

Mini-projet de génie logiciel - IT Business School
Encadrant : M. Mohamed Najeh Issaoui - Réalisé par : Imen Sioua

## Prérequis

- Docker Desktop (avec Docker Compose v2) ou Docker Engine sous Linux
- Git
- 8 Go de RAM disponibles pour Docker (recommandé)

## Démarrage rapide

1. Cloner le dépôt :

        git clone https://github.com/ImenSioua/LogWatch.git
        cd LogWatch

2. Créer le fichier de configuration à partir du modèle :

        copy .env.example .env        (Linux : cp .env.example .env)

   Ouvrir ensuite `.env` et remplacer les valeurs `change_me` par de vrais mots de passe (sans espaces ni les caractères `$`, `#`, `"`).

3. Lancer toute la stack avec une seule commande :

        docker compose up -d --build

4. Vérifier que les services sont "healthy" (2 à 3 minutes au premier démarrage, le temps de télécharger les images) :

        docker compose ps

5. Créer le premier compte administrateur (le mot de passe est demandé à l'écran, il n'est écrit nulle part) :

        docker compose exec webapp python -m logwatch.create_user --username imen --role admin

6. Vérifier que l'application répond : http://localhost:8000/health doit afficher `{"service":"webapp","status":"ok"}`.

## Configuration (fichier .env)

Toutes les valeurs sensibles sont lues depuis le fichier `.env`, qui n'est jamais versionné. Le modèle `.env.example` liste les variables :

| Variable | Rôle |
|---|---|
| `STACK_VERSION` | Version d'Elasticsearch, Logstash et Kibana (8.15.3) |
| `MONGO_INITDB_ROOT_USERNAME` | Nom de l'administrateur MongoDB |
| `MONGO_INITDB_ROOT_PASSWORD` | Mot de passe de l'administrateur MongoDB |
| `REDIS_PASSWORD` | Mot de passe de Redis |
| `FLASK_SECRET_KEY` | Clé secrète de l'application Flask (protection CSRF) |
| `MAX_UPLOAD_SIZE_MB` | Taille maximale d'un fichier de logs envoyé (en Mo) |

## Services et accès

| Service | Rôle | Accès |
|---|---|---|
| webapp | Application Flask : upload, recherche, API REST | http://localhost:8000 |
| worker | Suit l'ingestion de chaque fichier et met à jour son statut | interne |
| elasticsearch | Stockage et recherche des logs | http://localhost:9200 |
| kibana | Visualisation et dashboards | http://localhost:5601 |
| logstash | Collecte et transformation des logs (pipelines CSV et JSON) | ports 5044 (Beats) et 9600 (API) |
| mongodb | Base NoSQL : fichiers, historique des recherches, utilisateurs | localhost:27017 |
| redis | File des tâches d'ingestion, sessions utilisateurs | localhost:6379 |

Le conteneur `uploads-init` est un service ponctuel : il prépare les droits du volume des fichiers envoyés puis s'arrête (état `Exited`, c'est normal).

## Fonctionnement

1. Un utilisateur se connecte, puis envoie un fichier de logs (`POST /upload`).
2. L'application valide le fichier, enregistre ses métadonnées dans MongoDB (statut `pending`) et dépose une tâche dans Redis.
3. Le fichier est copié dans le dossier surveillé par Logstash, qui le parse et l'indexe dans Elasticsearch (`logs-saas-*`). Les lignes invalides vont dans `logwatch-parse-errors-*`.
4. Le worker suit l'ingestion (statuts `pending`, `ingesting`, puis `indexed` ou `failed`) et enregistre le nombre de logs.
5. Les logs sont consultables par la recherche (`GET /search`) et par l'API REST (`/api/v1`).

### Format des fichiers

- **CSV** : en-tête obligatoire `timestamp,level,service,message,ip,user,response_time_ms` (`ip`, `user` et `response_time_ms` peuvent rester vides).
- **JSON** : un objet par ligne (JSON Lines) avec au minimum `timestamp`, `level`, `service`, `message`.
- Niveaux de log acceptés : `DEBUG`, `INFO`, `WARNING`, `ERROR`, `CRITICAL` (`WARN` est accepté comme `WARNING`). Un autre niveau est rejeté.
- Dates au format ISO 8601, par exemple `2026-12-27T10:00:01Z`.

## Rôles

| Rôle | Téléverser des fichiers | Rechercher et consulter | Gérer les utilisateurs |
|---|---|---|---|
| `devops` | oui | oui | non |
| `analyste` | non | oui | non |
| `admin` | oui | oui | oui |

Une action interdite renvoie `403`. Sans connexion, la réponse est `401`.

## API REST

### Principes

- Format : JSON. Les erreurs ont toujours la forme `{"error": "<code>", "message": "<explication>"}`.
- Authentification : `POST /login` ouvre une session. Le serveur la stocke dans Redis (durée 1 heure, renouvelée à chaque requête) et envoie un cookie `logwatch_sid` (HttpOnly). Le client doit renvoyer ce cookie.
- Protection CSRF : toute requête `POST`, `PATCH` ou `DELETE` doit envoyer l'en-tête `X-CSRFToken`, dont la valeur s'obtient avec `GET /csrf-token` (avec le même cookie de session).
- Blocage : après 5 mots de passe faux pour un même compte, la connexion est refusée (`429`) pendant 15 minutes.
- Dates : au format ISO 8601, calculées en UTC.

### Authentification

| Méthode et route | Rôle | Description |
|---|---|---|
| `GET /health` | public | État de l'application |
| `GET /csrf-token` | public | Jeton CSRF `{"csrf_token": "..."}` |
| `POST /login` | public | Corps JSON ou formulaire `username`, `password`. Réponse `200` `{"user_id", "username", "role"}` + cookie. Erreurs : `400`, `401` (identifiants incorrects), `429`, `503` |
| `POST /logout` | tous | Ferme la session |
| `GET /me` | connecté | Utilisateur connecté |

### Fichiers et recherche

| Méthode et route | Rôle | Description |
|---|---|---|
| `POST /upload` | devops, admin | Envoi d'un fichier CSV ou JSON (champ multipart `file`). Réponse `202` `{"file_id", "original_name", "file_type", "size_bytes", "rows", "status": "pending", "message"}`. Erreurs : `400` (fichier invalide, message explicite), `403`, `413` (trop volumineux), `503` |
| `GET /search` | tous | Recherche de logs (voir paramètres ci-dessous). Chaque recherche de la page 1 est enregistrée dans l'historique MongoDB |

### `/api/v1` (lecture, tous les rôles)

| Route | Description |
|---|---|
| `GET /api/v1/logs` | Liste paginée de logs (50 par page), mêmes paramètres que `/search`, sans écrire dans l'historique |
| `GET /api/v1/logs/<id>` | Détail d'un log : `{"id", "index", "log": {...}}`. `404` si inconnu |
| `GET /api/v1/files` | Fichiers envoyés : tri, pagination, filtres par statut et par date |
| `GET /api/v1/stats` | Statistiques globales |

**Paramètres de `/search` et `/api/v1/logs`**

| Paramètre | Description |
|---|---|
| `q` | Texte libre (message, requête, service, endpoint, utilisateur, `trace_id`), 500 caractères maximum |
| `level` | Un ou plusieurs niveaux séparés par des virgules : `DEBUG`, `INFO`, `WARNING`, `ERROR`, `CRITICAL` |
| `service` | Un ou plusieurs services séparés par des virgules |
| `date_from`, `date_to` | Plage de dates : `AAAA-MM-JJ` ou date ISO 8601 (une date seule inclut toute la journée pour `date_to`) |
| `sort` | `date` (défaut), `level` ou `service` |
| `order` | `desc` (défaut) ou `asc` |
| `page` | Numéro de page (1 par défaut, 10 000 résultats accessibles au maximum) |

Réponse : `{"total", "page", "page_size", "pages", "took_ms", "sort", "order", "results": [{"id", "timestamp", "level", "service", "message"}]}`. Erreurs `400` : `invalid_level`, `invalid_date`, `invalid_sort`, `invalid_order`, `invalid_page`, `page_too_deep`, `query_too_long`. Erreur `503` : `search_unavailable` / `service_unavailable` si Elasticsearch est indisponible.

**Paramètres de `/api/v1/files`**

| Paramètre | Description |
|---|---|
| `status` | `pending`, `ingesting`, `indexed` ou `failed` |
| `date_from`, `date_to` | Plage sur la date d'envoi (mêmes formats que ci-dessus) |
| `sort` | `date` (défaut), `name`, `size`, `status` ou `logs` |
| `order` | `desc` (défaut) ou `asc` |
| `page`, `page_size` | Page (1 par défaut) et taille de page (20 par défaut, 100 au maximum) |

Réponse : `{"total", "page", "page_size", "pages", "sort", "order", "files": [{"file_id", "original_name", "file_type", "size_bytes", "rows_total", "status", "logs_count", "error_message", "uploaded_by", "uploaded_at"}]}`.

**Réponse de `/api/v1/stats`**

```json
{
  "generated_at": "2026-12-28T08:49:33+00:00",
  "total_logs": 1000,
  "logs_today": 0,
  "error_logs": 174,
  "files_uploaded": 0,
  "logs_by_level": {"CRITICAL": 40, "DEBUG": 100, "ERROR": 134, "INFO": 588, "WARNING": 138},
  "logs_per_day": [{"date": "2026-12-27", "count": 12}]
}
```

`error_logs` compte les niveaux `ERROR` et `CRITICAL`. `logs_per_day` couvre les 7 derniers jours.

### Gestion des utilisateurs (rôle `admin`)

| Méthode et route | Description |
|---|---|
| `GET /users` | Liste des comptes (sans mot de passe) |
| `POST /users` | Création : JSON `username`, `password` (10 caractères minimum), `role`, `email` (facultatif). `201`, ou `409` si le nom existe |
| `PATCH /users/<user_id>` | Modification du `role`, de l'`email` ou du `password`. Un changement de rôle ou de mot de passe ferme les sessions de la personne |
| `DELETE /users/<user_id>` | Suppression du compte et de ses sessions |

Un administrateur ne peut ni supprimer son propre compte ni changer son propre rôle.

### Exemples avec curl

Sous Windows PowerShell, utiliser `curl.exe`. Sous Linux, `curl` fonctionne de la même façon.

    # 1. Récupérer le jeton CSRF (le cookie est enregistré dans cookies.txt)
    curl.exe -s -c cookies.txt http://localhost:8000/csrf-token

    # 2. Se connecter (remplacer <jeton> par la valeur reçue)
    curl.exe -s -b cookies.txt -c cookies.txt -H "X-CSRFToken: <jeton>" -d "username=imen" --data-urlencode "password=<mot de passe>" http://localhost:8000/login

    # 3. Statistiques globales
    curl.exe -s -b cookies.txt http://localhost:8000/api/v1/stats

    # 4. Logs en erreur, page 1
    curl.exe -s -b cookies.txt "http://localhost:8000/api/v1/logs?level=ERROR,CRITICAL&page=1"

    # 5. Fichiers déjà indexés, du plus récent au plus ancien
    curl.exe -s -b cookies.txt "http://localhost:8000/api/v1/files?status=indexed&sort=date&order=desc"

    # 6. Envoyer un fichier CSV
    curl.exe -s -b cookies.txt -H "X-CSRFToken: <jeton>" -F "file=@mes_logs.csv" http://localhost:8000/upload

    # 7. Se déconnecter
    curl.exe -s -b cookies.txt -c cookies.txt -H "X-CSRFToken: <jeton>" -X POST http://localhost:8000/logout

Le fichier `cookies.txt` contient votre session : ne le versionnez pas et supprimez-le après usage.

## Tests

- Tests unitaires (pytest, exécutés dans un conteneur Python) :

        docker run --rm -v "${PWD}\webapp:/app" -w /app python:3.11-slim sh -c "pip install -q --require-hashes --only-binary :all: -r requirements.txt && pip install -q pytest==8.3.3 && python -m pytest -q"

  Sous Linux, remplacer `${PWD}\webapp` par `$(pwd)/webapp`.

- Test d'intégration et de l'API (la stack doit tourner, un compte existe) : connexion, envoi d'un CSV, logs dans Elasticsearch en moins de 10 secondes, endpoints de l'API, déconnexion. Le mot de passe est demandé à l'écran.

        docker run --rm -it --network logwatch_elk-net -v "${PWD}\scripts:/s" python:3.11-slim python /s/integration_test.py --user imen --webapp http://webapp:8000 --es http://elasticsearch:9200

  Ce test crée un fichier `itest....csv` et 5 logs de test, dans l'index du jour de leur date (`logs-saas-2026.12.27`). Pour nettoyer : vider la collection `files` de MongoDB, supprimer les fichiers de `/data/uploads` dans le conteneur `webapp`, puis supprimer l'index de test par son nom exact (`DELETE /logs-saas-2026.12.27`).

## Données de test

Le script `scripts/generate_logs.py` génère de faux logs réalistes (Faker) dans `data/logs/app.log`, lus automatiquement par Logstash :

    pip install -r scripts/requirements.txt
    python scripts/generate_logs.py --count 1000

## Commandes utiles

- Voir l'état des services : `docker compose ps`
- Voir les logs d'un service : `docker compose logs -f webapp`
- Arrêter la stack (données conservées) : `docker compose down`
- Redémarrer après un arrêt : `docker compose up -d`
- Tout supprimer, données comprises : `docker compose down -v`

## Structure du projet

    LogWatch/
    |-- docker-compose.yml      orchestration des services
    |-- .env.example            modèle de configuration (le vrai .env n'est pas versionné)
    |-- webapp/                 application Flask
    |   |-- logwatch/           code : upload, recherche, API, authentification, worker
    |   `-- tests/              tests unitaires (pytest)
    |-- logstash/pipeline/      pipelines Logstash (CSV et JSON)
    |-- scripts/                génération de données de test, initialisation d'Elasticsearch, test d'intégration
    |-- docs/                   documents d'analyse et de conception
    |-- figures/                diagrammes et captures

## Gestion de projet

- Méthode : Scrum, 6 sprints (26 octobre - 5 décembre 2026)
- Suivi : Jira, espace LogWatch (clé LW)
- Code : GitHub, branche main, une branche par ticket, Pull Request validée par SonarQube Cloud
