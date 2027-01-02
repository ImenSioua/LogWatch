"""Specification OpenAPI 3.0 de l'API LogWatch (LW-99/LW-102), servie sur /api/openapi.json."""

LEVELS = ["DEBUG", "INFO", "WARNING", "ERROR", "CRITICAL"]
FILE_STATUSES = ["pending", "ingesting", "indexed", "failed"]

_ERROR = {"$ref": "#/components/schemas/Error"}


def _err(description):
    return {"description": description, "content": {"application/json": {"schema": _ERROR}}}


_COMMON = {
    "401": _err("Non authentifie (connectez-vous avec POST /login)."),
    "403": _err("Role insuffisant."),
    "429": _err("Trop de requetes (rate_limited) : 100 par minute et par utilisateur, voir l'en-tete Retry-After."),
    "503": _err("Elasticsearch ou MongoDB indisponible."),
}

_CACHE_HEADER = {"X-Cache": {"description": "HIT si la reponse vient du cache Redis (60 s), sinon MISS.",
                             "schema": {"type": "string", "enum": ["HIT", "MISS"]}}}

_LOG_PARAMS = [
    {"name": "q", "in": "query", "description": "Texte libre (500 caracteres max).", "schema": {"type": "string"}},
    {"name": "level", "in": "query", "description": "Niveaux, separes par des virgules.",
     "schema": {"type": "string"}, "example": "ERROR,CRITICAL"},
    {"name": "service", "in": "query", "description": "Services, separes par des virgules.",
     "schema": {"type": "string"}},
    {"name": "date_from", "in": "query", "description": "Date minimale (AAAA-MM-JJ ou ISO 8601).",
     "schema": {"type": "string"}},
    {"name": "date_to", "in": "query", "description": "Date maximale (AAAA-MM-JJ ou ISO 8601).",
     "schema": {"type": "string"}},
    {"name": "sort", "in": "query", "schema": {"type": "string", "enum": ["date", "level", "service"],
                                                  "default": "date"}},
    {"name": "order", "in": "query", "schema": {"type": "string", "enum": ["asc", "desc"], "default": "desc"}},
    {"name": "page", "in": "query", "description": "Page (50 logs par page).",
     "schema": {"type": "integer", "minimum": 1, "default": 1}},
]

SPEC = {
    "openapi": "3.0.3",
    "info": {
        "title": "LogWatch API",
        "version": "1.0.0",
        "description": (
            "API REST de LogWatch (monitoring et analyse de logs SaaS). "
            "Pour tester : 1) GET /csrf-token, 2) POST /login avec le jeton dans l'en-tete X-CSRFToken, "
            "3) appeler les endpoints /api/v1. Le cookie de session est envoye automatiquement par le navigateur."),
    },
    "servers": [{"url": "/"}],
    "tags": [
        {"name": "Authentification", "description": "Connexion, deconnexion, utilisateur courant."},
        {"name": "Logs", "description": "Recherche et detail des logs (Elasticsearch)."},
        {"name": "Upload", "description": "Televersement de fichiers de logs (CSV, JSON, TXT)."},
        {"name": "Fichiers", "description": "Fichiers televerses (MongoDB)."},
        {"name": "Utilisateurs", "description": "Gestion des comptes et des roles (administrateur uniquement)."},
        {"name": "Alertes", "description": "Regles d'alerte du module G (creation : DevOps et Admin)."},
        {"name": "Statistiques", "description": "Chiffres globaux."},
        {"name": "Historique", "description": "Dernieres recherches de l'utilisateur."},
    ],
    "paths": {
        "/csrf-token": {"get": {
            "tags": ["Authentification"], "summary": "Obtenir un jeton CSRF",
            "responses": {"200": {"description": "Jeton a envoyer dans l'en-tete X-CSRFToken.", "content": {
                "application/json": {"schema": {"type": "object", "properties": {
                    "csrf_token": {"type": "string"}}}}}}}}},
        "/login": {"post": {
            "tags": ["Authentification"], "summary": "Se connecter",
            "description": "Cree une session (cookie logwatch_sid). 5 echecs consecutifs bloquent le compte 15 minutes.",
            "parameters": [{"name": "X-CSRFToken", "in": "header", "required": True, "schema": {"type": "string"},
                            "description": "Valeur obtenue avec GET /csrf-token."}],
            "requestBody": {"required": True, "content": {"application/json": {"schema": {
                "type": "object", "required": ["username", "password"],
                "properties": {"username": {"type": "string"},
                               "password": {"type": "string", "format": "password"}}}}}},
            "responses": {
                "200": {"description": "Connecte.", "content": {"application/json": {
                    "schema": {"$ref": "#/components/schemas/User"}}}},
                "400": _err("Identifiants manquants ou jeton CSRF absent."),
                "401": _err("Identifiants invalides."),
                "429": _err("Compte temporairement bloque (trop d'echecs)."),
                "503": _err("Redis ou MongoDB indisponible.")}}},
        "/logout": {"post": {
            "tags": ["Authentification"], "summary": "Se deconnecter",
            "parameters": [{"name": "X-CSRFToken", "in": "header", "required": True, "schema": {"type": "string"}}],
            "responses": {"200": {"description": "Session fermee."}}}},
        "/me": {"get": {
            "tags": ["Authentification"], "summary": "Utilisateur connecte",
            "responses": {"200": {"description": "Utilisateur courant.", "content": {"application/json": {
                "schema": {"$ref": "#/components/schemas/User"}}}}, "401": _COMMON["401"]}}},
        "/search": {"get": {
            "tags": ["Logs"], "summary": "Rechercher dans les logs",
            "description": ("Recherche texte libre + filtres (niveau, service, dates), tri et pagination. "
                            "Meme reponse que GET /api/v1/logs. Une recherche (page 1, tri par date decroissant) "
                            "est enregistree dans l'historique."),
            "parameters": _LOG_PARAMS,
            "responses": {"200": {"description": "Page de logs.", "headers": _CACHE_HEADER, "content": {
                "application/json": {"schema": {"$ref": "#/components/schemas/LogPage"}}}},
                "400": _err("Parametre invalide (invalid_level, invalid_date, invalid_sort, page_too_deep...)."),
                "401": _COMMON["401"], "403": _COMMON["403"],
                "503": _err("Recherche temporairement indisponible (search_unavailable).")}}},
        "/upload": {"post": {
            "tags": ["Upload"], "summary": "Televerser un fichier de logs",
            "description": ("Reserve aux roles devops et admin. Le fichier est valide (extension, taille, colonnes) "
                            "puis ingere en arriere-plan : suivre le statut avec GET /api/v1/files."),
            "parameters": [{"name": "X-CSRFToken", "in": "header", "required": True, "schema": {"type": "string"},
                            "description": "Valeur obtenue avec GET /csrf-token."}],
            "requestBody": {"required": True, "content": {"multipart/form-data": {"schema": {
                "type": "object", "required": ["file"],
                "properties": {"file": {"type": "string", "format": "binary",
                                        "description": "Fichier .csv, .json ou .txt (100 Mo maximum)."}}}}}},
            "responses": {
                "202": {"description": "Fichier accepte, ingestion en cours.", "content": {"application/json": {
                    "schema": {"$ref": "#/components/schemas/UploadResult"}}}},
                "400": _err("Fichier refuse (no_file, invalid_extension, empty_file, colonnes manquantes...)."),
                "401": _COMMON["401"], "403": _COMMON["403"],
                "500": _err("Ecriture du fichier impossible (storage_error)."),
                "503": _COMMON["503"]}}},
        "/api/v1/alert-rules": {
            "get": {"tags": ["Alertes"], "summary": "Liste des regles d'alerte",
                    "responses": {"200": {"description": "Regles (les plus recentes d'abord).", "content": {
                        "application/json": {"schema": {"type": "object", "properties": {"rules": {
                            "type": "array", "items": {"$ref": "#/components/schemas/AlertRule"}}}}}}},
                        **_COMMON}},
            "post": {"tags": ["Alertes"], "summary": "Creer une regle d'alerte",
                     "description": ("Reserve aux roles devops et admin. Condition : seuil numerique (threshold), "
                                     "motif (pattern), absence de logs (absence) ou anomalie (anomaly)."),
                     "parameters": [{"name": "X-CSRFToken", "in": "header", "required": True,
                                     "schema": {"type": "string"}}],
                     "requestBody": {"required": True, "content": {"application/json": {"schema": {
                         "$ref": "#/components/schemas/AlertRule"}}}},
                     "responses": {"201": {"description": "Regle creee.", "content": {"application/json": {
                         "schema": {"$ref": "#/components/schemas/AlertRule"}}}},
                         "400": _err("Regle invalide (invalid_rule)."), **_COMMON}}},
        "/api/v1/alert-rules/test": {
            "post": {"tags": ["Alertes"], "summary": "Tester une regle avant de l'enregistrer",
                     "description": ("Reserve aux roles devops et admin. Mesure la regle sur sa fenetre avec les logs "
                                     "reels et indique si elle se declencherait ; rien n'est enregistre."),
                     "parameters": [{"name": "X-CSRFToken", "in": "header", "required": True, "schema": {"type": "string"}}],
                     "requestBody": {"required": True, "content": {"application/json": {"schema": {
                         "$ref": "#/components/schemas/AlertRule"}}}},
                     "responses": {"200": {"description": "Resultat du test.", "content": {"application/json": {
                         "schema": {"$ref": "#/components/schemas/AlertTestResult"}}}},
                         "400": _err("Regle invalide (invalid_rule) ou requete Elasticsearch invalide (invalid_query)."),
                         **_COMMON}}},
        "/api/v1/alert-rules/{rule_id}/test": {
            "post": {"tags": ["Alertes"], "summary": "Tester une regle enregistree",
                     "parameters": [{"name": "rule_id", "in": "path", "required": True, "schema": {"type": "string"}},
                                    {"name": "X-CSRFToken", "in": "header", "required": True, "schema": {"type": "string"}}],
                     "responses": {"200": {"description": "Resultat du test.", "content": {"application/json": {
                         "schema": {"$ref": "#/components/schemas/AlertTestResult"}}}},
                         "400": _err("Requete Elasticsearch invalide (invalid_query)."),
                         "404": _err("Regle introuvable (rule_not_found)."), **_COMMON}}},
        "/api/v1/alert-rules/{rule_id}/test-notification": {
            "post": {"tags": ["Alertes"], "summary": "Envoyer une notification de test (devops, admin)",
                     "description": ("Envoie tout de suite l'email de la regle (template, lien, graphique) sans creer "
                                     "d'alerte. Permet de verifier la configuration SMTP."),
                     "parameters": [{"name": "rule_id", "in": "path", "required": True, "schema": {"type": "string"}},
                                    {"name": "X-CSRFToken", "in": "header", "required": True, "schema": {"type": "string"}}],
                     "responses": {"200": {"description": "Resultat par canal (status : sent, failed ou skipped).",
                                           "content": {"application/json": {"schema": {"type": "object", "properties": {
                                               "notifications": {"type": "array", "items": {"type": "object", "properties": {
                                                   "channel": {"type": "string"},
                                                   "status": {"type": "string", "enum": ["sent", "failed", "skipped"]},
                                                   "detail": {"type": "string"},
                                                   "recipients": {"type": "array", "items": {"type": "string"}},
                                                   "at": {"type": "string", "format": "date-time"}}}}}}}}},
                         "400": _err("Aucun canal (no_channel) ou requete invalide (invalid_query)."),
                         "404": _err("Regle introuvable (rule_not_found)."), **_COMMON}}},
        "/api/v1/alert-rules/{rule_id}": {
            "get": {"tags": ["Alertes"], "summary": "Detail d'une regle",
                    "parameters": [{"name": "rule_id", "in": "path", "required": True, "schema": {"type": "string"}}],
                    "responses": {"200": {"description": "Regle.", "content": {"application/json": {
                        "schema": {"$ref": "#/components/schemas/AlertRule"}}}},
                        "404": _err("Regle introuvable (rule_not_found)."), **_COMMON}},
            "patch": {"tags": ["Alertes"], "summary": "Modifier une regle (devops, admin)",
                      "description": "Les champs envoyes remplacent les anciens ; la regle complete est revalidee.",
                      "parameters": [{"name": "rule_id", "in": "path", "required": True, "schema": {"type": "string"}},
                                     {"name": "X-CSRFToken", "in": "header", "required": True,
                                      "schema": {"type": "string"}}],
                      "responses": {"200": {"description": "Regle modifiee.", "content": {"application/json": {
                          "schema": {"$ref": "#/components/schemas/AlertRule"}}}},
                          "400": _err("Regle invalide (invalid_rule)."),
                          "404": _err("Regle introuvable (rule_not_found)."), **_COMMON}},
            "delete": {"tags": ["Alertes"], "summary": "Supprimer une regle (devops, admin)",
                       "parameters": [{"name": "rule_id", "in": "path", "required": True, "schema": {"type": "string"}},
                                      {"name": "X-CSRFToken", "in": "header", "required": True,
                                       "schema": {"type": "string"}}],
                       "responses": {"200": {"description": "Regle supprimee."},
                                     "404": _err("Regle introuvable (rule_not_found)."), **_COMMON}}},
        "/api/v1/alerts": {
            "get": {"tags": ["Alertes"], "summary": "Liste des alertes declenchees",
                    "description": "Alertes actives (status=active) ou historique complet (status=all), les plus recentes d'abord.",
                    "parameters": [
                        {"name": "status", "in": "query", "schema": {"type": "string", "default": "all", "enum": [
                            "all", "active", "open", "acknowledged", "snoozed", "resolved"]}},
                        {"name": "page", "in": "query", "schema": {"type": "integer", "minimum": 1, "default": 1}},
                        {"name": "page_size", "in": "query", "schema": {"type": "integer", "default": 20,
                                                                         "maximum": 100}}],
                    "responses": {"200": {"description": "Page d'alertes.", "content": {"application/json": {
                        "schema": {"type": "object", "properties": {
                            "total": {"type": "integer"}, "page": {"type": "integer"}, "page_size": {"type": "integer"},
                            "alerts": {"type": "array", "items": {"$ref": "#/components/schemas/Alert"}}}}}}},
                        "400": _err("Parametre invalide (invalid_status, invalid_page)."), **_COMMON}}},
        "/api/v1/alerts/stats": {
            "get": {"tags": ["Alertes"], "summary": "Statistiques des alertes",
                    "description": ("Sur 30 jours : alertes par jour (14 derniers jours), top 10 des regles les plus "
                                    "frequentes, MTTR (temps moyen de resolution, en minutes)."),
                    "responses": {"200": {"description": "Statistiques.", "content": {"application/json": {
                        "schema": {"type": "object", "properties": {
                            "active": {"type": "integer"}, "total": {"type": "integer"}, "resolved": {"type": "integer"},
                            "mttr_minutes": {"type": "number", "nullable": True},
                            "per_day": {"type": "array", "items": {"type": "object", "properties": {
                                "date": {"type": "string"}, "count": {"type": "integer"}}}},
                            "top_rules": {"type": "array", "items": {"type": "object", "properties": {
                                "rule_name": {"type": "string"}, "count": {"type": "integer"}}}}}}}}},
                        **_COMMON}}},
        "/api/v1/alerts/{alert_id}": {
            "get": {"tags": ["Alertes"], "summary": "Detail d'une alerte",
                    "parameters": [{"name": "alert_id", "in": "path", "required": True, "schema": {"type": "string"}}],
                    "responses": {"200": {"description": "Alerte.", "content": {"application/json": {
                        "schema": {"$ref": "#/components/schemas/Alert"}}}},
                        "404": _err("Alerte introuvable (alert_not_found)."), **_COMMON}}},
        "/api/v1/alerts/{alert_id}/acknowledge": {
            "post": {"tags": ["Alertes"], "summary": "Acknowledge : marquer l'alerte comme vue",
                     "description": "Roles devops et admin. Depuis open ou snoozed.",
                     "parameters": [{"name": "alert_id", "in": "path", "required": True, "schema": {"type": "string"}}, {"name": "X-CSRFToken", "in": "header", "required": True, "schema": {"type": "string"}}],
                     "responses": {"200": {"description": "Alerte mise a jour.", "content": {"application/json": {
                         "schema": {"$ref": "#/components/schemas/Alert"}}}},
                         "404": _err("Alerte introuvable (alert_not_found)."),
                         "409": _err("Action impossible dans le statut actuel (invalid_transition)."), **_COMMON}}},
        "/api/v1/alerts/{alert_id}/resolve": {
            "post": {"tags": ["Alertes"], "summary": "Resolve : resoudre l'alerte",
                     "description": "Roles devops et admin. Termine l'incident (sert au calcul du MTTR).",
                     "parameters": [{"name": "alert_id", "in": "path", "required": True, "schema": {"type": "string"}}, {"name": "X-CSRFToken", "in": "header", "required": True, "schema": {"type": "string"}}],
                     "responses": {"200": {"description": "Alerte mise a jour.", "content": {"application/json": {
                         "schema": {"$ref": "#/components/schemas/Alert"}}}},
                         "404": _err("Alerte introuvable (alert_not_found)."),
                         "409": _err("Action impossible dans le statut actuel (invalid_transition)."), **_COMMON}}},
        "/api/v1/alerts/{alert_id}/snooze": {
            "post": {"tags": ["Alertes"], "summary": "Snooze : mettre l'alerte en pause",
                     "description": "Roles devops et admin. Pause de 5 a 1440 minutes (60 par defaut) ; l'alerte redevient ouverte ensuite.",
                     "parameters": [{"name": "alert_id", "in": "path", "required": True, "schema": {"type": "string"}}, {"name": "X-CSRFToken", "in": "header", "required": True, "schema": {"type": "string"}}],
                     "requestBody": {"content": {"application/json": {"schema": {"type": "object", "properties": {
                         "minutes": {"type": "integer", "minimum": 5, "maximum": 1440, "default": 60}}}}}},
                     "responses": {"200": {"description": "Alerte mise a jour.", "content": {"application/json": {
                         "schema": {"$ref": "#/components/schemas/Alert"}}}},
                         "404": _err("Alerte introuvable (alert_not_found)."),
                         "409": _err("Action impossible dans le statut actuel (invalid_transition)."), **_COMMON}}},
        "/api/v1/alerts/{alert_id}/comments": {
            "post": {"tags": ["Alertes"], "summary": "Commenter une alerte",
                     "description": "Roles devops et admin. Commentaire de 1 a 1000 caracteres.",
                     "parameters": [{"name": "alert_id", "in": "path", "required": True, "schema": {"type": "string"}}, {"name": "X-CSRFToken", "in": "header", "required": True, "schema": {"type": "string"}}],
                     "requestBody": {"required": True, "content": {"application/json": {"schema": {
                         "type": "object", "required": ["text"], "properties": {"text": {"type": "string"}}}}}},
                     "responses": {"201": {"description": "Commentaire ajoute (alerte renvoyee).", "content": {
                         "application/json": {"schema": {"$ref": "#/components/schemas/Alert"}}}},
                         "400": _err("Commentaire invalide (invalid_comment)."),
                         "404": _err("Alerte introuvable (alert_not_found)."), **_COMMON}}},
        "/users": {
            "get": {"tags": ["Utilisateurs"], "summary": "Liste des utilisateurs",
                    "description": "Reserve au role admin. Le mot de passe n'est jamais renvoye.",
                    "responses": {"200": {"description": "Utilisateurs.", "content": {"application/json": {
                        "schema": {"type": "object", "properties": {"users": {
                            "type": "array", "items": {"$ref": "#/components/schemas/UserFull"}}}}}}},
                        **_COMMON}},
            "post": {"tags": ["Utilisateurs"], "summary": "Creer un utilisateur",
                     "description": "Reserve au role admin. Le mot de passe est hache (bcrypt) avant stockage.",
                     "parameters": [{"name": "X-CSRFToken", "in": "header", "required": True,
                                     "schema": {"type": "string"}}],
                     "requestBody": {"required": True, "content": {"application/json": {"schema": {
                         "type": "object", "required": ["username", "password", "role"],
                         "properties": {"username": {"type": "string"},
                                        "password": {"type": "string", "format": "password"},
                                        "role": {"type": "string", "enum": ["devops", "analyste", "admin"]},
                                        "email": {"type": "string"}}}}}},
                     "responses": {"201": {"description": "Utilisateur cree.", "content": {"application/json": {
                         "schema": {"$ref": "#/components/schemas/UserFull"}}}},
                         "400": _err("Donnees invalides (mot de passe trop faible, role inconnu...)."),
                         "409": _err("Nom d'utilisateur deja pris (username_taken)."), **_COMMON}}},
        "/users/{user_id}": {
            "patch": {"tags": ["Utilisateurs"], "summary": "Modifier un utilisateur",
                      "description": "Reserve au role admin. Champs modifiables : role, email, password.",
                      "parameters": [{"name": "user_id", "in": "path", "required": True, "schema": {"type": "string"}},
                                     {"name": "X-CSRFToken", "in": "header", "required": True,
                                      "schema": {"type": "string"}}],
                      "requestBody": {"required": True, "content": {"application/json": {"schema": {
                          "type": "object", "properties": {
                              "role": {"type": "string", "enum": ["devops", "analyste", "admin"]},
                              "email": {"type": "string"},
                              "password": {"type": "string", "format": "password"}}}}}},
                      "responses": {"200": {"description": "Utilisateur modifie.", "content": {"application/json": {
                          "schema": {"$ref": "#/components/schemas/UserFull"}}}},
                          "400": _err("Donnees invalides ou modification de son propre role (cannot_modify_self)."),
                          "404": _err("Utilisateur introuvable (user_not_found)."), **_COMMON}},
            "delete": {"tags": ["Utilisateurs"], "summary": "Supprimer un utilisateur",
                       "description": "Reserve au role admin. On ne peut pas supprimer son propre compte.",
                       "parameters": [{"name": "user_id", "in": "path", "required": True, "schema": {"type": "string"}},
                                      {"name": "X-CSRFToken", "in": "header", "required": True,
                                       "schema": {"type": "string"}}],
                       "responses": {"200": {"description": "Utilisateur supprime."},
                                     "400": _err("Suppression de son propre compte (cannot_modify_self)."),
                                     "404": _err("Utilisateur introuvable (user_not_found)."), **_COMMON}}},
        "/search/export": {"get": {
            "tags": ["Logs"], "summary": "Exporter les resultats en CSV",
            "description": ("Memes filtres et tri que la recherche, sans pagination (10 000 lignes maximum, "
                            "en-tete X-Total-Count = total reel). Colonnes : Date/Heure, Niveau, Service, Message."),
            "parameters": [p for p in _LOG_PARAMS if p["name"] != "page"],
            "responses": {"200": {"description": "Fichier CSV.", "content": {"text/csv": {
                "schema": {"type": "string"}}}},
                "400": _err("Parametre invalide."), **_COMMON}}},
        "/api/v1/logs": {"get": {
            "tags": ["Logs"], "summary": "Liste paginee des logs",
            "description": "Memes filtres, tri et pagination que la page de recherche (50 logs par page).",
            "parameters": _LOG_PARAMS,
            "responses": {"200": {"description": "Page de logs.", "headers": _CACHE_HEADER, "content": {
                "application/json": {"schema": {"$ref": "#/components/schemas/LogPage"}}}},
                "400": _err("Parametre invalide (invalid_level, invalid_date, invalid_sort, page_too_deep...)."),
                **_COMMON}}},
        "/api/v1/logs/{id}": {"get": {
            "tags": ["Logs"], "summary": "Detail d'un log",
            "parameters": [{"name": "id", "in": "path", "required": True, "schema": {"type": "string"},
                            "description": "Identifiant du log (champ id des resultats)."}],
            "responses": {"200": {"description": "Log complet.", "content": {"application/json": {
                "schema": {"$ref": "#/components/schemas/LogDetail"}}}},
                "404": _err("Log introuvable (log_not_found)."), **_COMMON}}},
        "/api/v1/files": {"get": {
            "tags": ["Fichiers"], "summary": "Liste des fichiers televerses",
            "parameters": [
                {"name": "status", "in": "query", "schema": {"type": "string", "enum": FILE_STATUSES}},
                {"name": "date_from", "in": "query", "schema": {"type": "string"},
                 "description": "Date de televersement minimale (AAAA-MM-JJ)."},
                {"name": "date_to", "in": "query", "schema": {"type": "string"},
                 "description": "Date de televersement maximale (AAAA-MM-JJ)."},
                {"name": "sort", "in": "query", "schema": {
                    "type": "string", "enum": ["name", "date", "size", "status", "logs"], "default": "date"}},
                {"name": "order", "in": "query", "schema": {"type": "string", "enum": ["asc", "desc"],
                                                              "default": "desc"}},
                {"name": "page", "in": "query", "schema": {"type": "integer", "minimum": 1, "default": 1}},
                {"name": "page_size", "in": "query", "schema": {
                    "type": "integer", "minimum": 1, "maximum": 100, "default": 20}}],
            "responses": {"200": {"description": "Page de fichiers.", "content": {"application/json": {
                "schema": {"$ref": "#/components/schemas/FilePage"}}}},
                "400": _err("Parametre invalide (invalid_status, invalid_sort, invalid_date...)."), **_COMMON}}},
        "/api/v1/history": {"get": {
            "tags": ["Historique"], "summary": "Historique de mes recherches",
            "description": "Recherches de l'utilisateur connecte (une entree par recherche), les plus recentes d'abord.",
            "parameters": [
                {"name": "page", "in": "query", "schema": {"type": "integer", "minimum": 1, "default": 1}},
                {"name": "page_size", "in": "query", "schema": {
                    "type": "integer", "minimum": 1, "maximum": 100, "default": 20}}],
            "responses": {"200": {"description": "Page d'historique.", "content": {"application/json": {
                "schema": {"$ref": "#/components/schemas/HistoryPage"}}}},
                "400": _err("Parametre invalide."), **_COMMON}}},
        "/api/v1/services": {"get": {
            "tags": ["Logs"], "summary": "Liste des services",
            "description": "Services presents dans les logs (filtre de la page de recherche).",
            "responses": {"200": {"description": "Services.", "content": {"application/json": {
                "schema": {"type": "object", "properties": {"services": {"type": "array", "items": {"type": "string"}}}}}}},
                **_COMMON}}},
        "/api/v1/stats": {"get": {
            "tags": ["Statistiques"], "summary": "Statistiques globales",
            "description": "Jours calcules en UTC ; error_logs = niveaux ERROR et CRITICAL.",
            "responses": {"200": {"description": "Statistiques.", "content": {"application/json": {
                "schema": {"$ref": "#/components/schemas/Stats"}}}}, **_COMMON}}},
    },
    "components": {"schemas": {
        "Error": {"type": "object", "properties": {"error": {"type": "string", "description": "Code d'erreur (ex. not_authenticated, forbidden, service_unavailable)."},
                                                      "message": {"type": "string"}}},
        "User": {"type": "object", "properties": {
            "user_id": {"type": "string"}, "username": {"type": "string"},
            "role": {"type": "string", "enum": ["devops", "analyste", "admin"]}}},
        "UserFull": {"type": "object", "properties": {
            "user_id": {"type": "string"}, "username": {"type": "string"},
            "role": {"type": "string", "enum": ["devops", "analyste", "admin"]},
            "email": {"type": "string", "nullable": True},
            "created_at": {"type": "string", "format": "date-time"}}},
        "UploadResult": {"type": "object", "properties": {
            "file_id": {"type": "string"}, "original_name": {"type": "string"},
            "file_type": {"type": "string", "enum": ["csv", "json", "txt"]},
            "size_bytes": {"type": "integer"}, "rows": {"type": "integer"},
            "status": {"type": "string", "enum": FILE_STATUSES}, "message": {"type": "string"}}},
        "LogLine": {"type": "object", "properties": {
            "id": {"type": "string"}, "timestamp": {"type": "string", "format": "date-time"},
            "level": {"type": "string", "enum": LEVELS}, "service": {"type": "string"},
            "message": {"type": "string"}}},
        "LogPage": {"type": "object", "properties": {
            "total": {"type": "integer"}, "page": {"type": "integer"}, "page_size": {"type": "integer"},
            "pages": {"type": "integer"}, "took_ms": {"type": "integer"}, "sort": {"type": "string"},
            "order": {"type": "string"},
            "results": {"type": "array", "items": {"$ref": "#/components/schemas/LogLine"}}}},
        "LogDetail": {"type": "object", "properties": {
            "id": {"type": "string"}, "index": {"type": "string", "example": "logs-saas-2026.11.08"},
            "log": {"type": "object", "additionalProperties": True}}},
        "FileItem": {"type": "object", "properties": {
            "file_id": {"type": "string"}, "original_name": {"type": "string"},
            "file_type": {"type": "string", "enum": ["csv", "json", "txt"]}, "size_bytes": {"type": "integer"},
            "rows_total": {"type": "integer"}, "status": {"type": "string", "enum": FILE_STATUSES},
            "logs_count": {"type": "integer"}, "error_message": {"type": "string", "nullable": True},
            "uploaded_by": {"type": "string"}, "uploaded_at": {"type": "string", "format": "date-time"}}},
        "FilePage": {"type": "object", "properties": {
            "total": {"type": "integer"}, "page": {"type": "integer"}, "page_size": {"type": "integer"},
            "pages": {"type": "integer"}, "sort": {"type": "string"}, "order": {"type": "string"},
            "files": {"type": "array", "items": {"$ref": "#/components/schemas/FileItem"}}}},
        "HistoryItem": {"type": "object", "properties": {
            "query_text": {"type": "string"},
            "filters": {"type": "object", "properties": {
                "level": {"type": "array", "items": {"type": "string"}},
                "service": {"type": "array", "items": {"type": "string"}},
                "date_from": {"type": "string", "nullable": True},
                "date_to": {"type": "string", "nullable": True}}},
            "results_count": {"type": "integer"}, "duration_ms": {"type": "integer"},
            "executed_at": {"type": "string", "format": "date-time"}}},
        "HistoryPage": {"type": "object", "properties": {
            "total": {"type": "integer"}, "page": {"type": "integer"}, "page_size": {"type": "integer"},
            "pages": {"type": "integer"},
            "history": {"type": "array", "items": {"$ref": "#/components/schemas/HistoryItem"}}}},
        "AlertRule": {"type": "object", "required": ["name", "condition", "window", "severity"], "properties": {
            "rule_id": {"type": "string", "readOnly": True},
            "name": {"type": "string", "example": "Temps de reponse trop eleve"},
            "description": {"type": "string"},
            "condition": {"type": "object", "required": ["type"], "properties": {
                "type": {"type": "string", "enum": ["threshold", "pattern", "absence", "anomaly"]},
                "agg": {"type": "string", "enum": ["count", "avg", "max", "min", "sum"]},
                "field": {"type": "string", "example": "response_time_ms"},
                "operator": {"type": "string", "enum": [">", ">=", "<", "<=", "=="]},
                "threshold": {"type": "number", "example": 3000},
                "pattern": {"type": "string"}, "min_matches": {"type": "integer"},
                "factor": {"type": "number"}}},
            "window": {"type": "string", "enum": ["5m", "15m", "1h", "24h"]},
            "severity": {"type": "string", "enum": ["Low", "Medium", "High", "Critical"]},
            "es_query": {"type": "string", "description": "Requete Elasticsearch (query_string) optionnelle."},
            "cooldown_minutes": {"type": "integer", "default": 30},
            "channels": {"type": "array", "items": {"type": "string", "enum": ["email", "webhook"]}},
            "email_recipients": {"type": "array", "maxItems": 10, "items": {"type": "string", "format": "email"},
                                 "description": "Destinataires de l'email (sinon ALERT_EMAIL_TO)."},
            "email_subject": {"type": "string", "maxLength": 200, "example": "[LogWatch] [{severity}] {rule_name}",
                              "description": "Objet personnalise. Variables : {rule_name} {severity} {window} {value} {message}."},
            "email_body": {"type": "string", "maxLength": 2000,
                           "description": "Message personnalise. Variables : {rule_name} {description} {severity} "
                                          "{triggered_at} {window} {value} {message} {search_link} {alerts_link} {samples}."},
            "enabled": {"type": "boolean", "default": True},
            "created_by": {"type": "string", "readOnly": True},
            "created_at": {"type": "string", "format": "date-time", "readOnly": True}}},
        "Alert": {"type": "object", "properties": {
            "alert_id": {"type": "string"}, "rule_id": {"type": "string"}, "rule_name": {"type": "string"},
            "severity": {"type": "string", "enum": ["Low", "Medium", "High", "Critical"]},
            "status": {"type": "string", "enum": ["open", "acknowledged", "snoozed", "resolved"]},
            "level": {"type": "integer", "description": "Niveau d'escalade (1 a 3)."},
            "value": {"type": "number", "nullable": True}, "message": {"type": "string"},
            "occurrences": {"type": "integer"},
            "triggered_at": {"type": "string", "format": "date-time"},
            "last_seen_at": {"type": "string", "format": "date-time"},
            "acknowledged_by": {"type": "string", "nullable": True},
            "acknowledged_at": {"type": "string", "format": "date-time", "nullable": True},
            "resolved_at": {"type": "string", "format": "date-time", "nullable": True},
            "snoozed_until": {"type": "string", "format": "date-time", "nullable": True},
            "comments": {"type": "array", "items": {"type": "object", "properties": {
                "comment_id": {"type": "string"}, "username": {"type": "string"}, "text": {"type": "string"},
                "at": {"type": "string", "format": "date-time"}}}}}},
        "AlertTestResult": {"type": "object", "properties": {
            "triggered": {"type": "boolean"}, "value": {"type": "number", "nullable": True},
            "window": {"type": "string"}, "message": {"type": "string"},
            "samples": {"type": "array", "items": {"type": "object"}}}},
        "Stats": {"type": "object", "properties": {
            "generated_at": {"type": "string", "format": "date-time"},
            "total_logs": {"type": "integer"}, "logs_today": {"type": "integer"},
            "error_logs": {"type": "integer"}, "files_uploaded": {"type": "integer"},
            "logs_by_level": {"type": "object", "additionalProperties": {"type": "integer"}},
            "logs_per_day": {"type": "array", "items": {"type": "object", "properties": {
                "date": {"type": "string"}, "count": {"type": "integer"}}}}}},
    }},
}
