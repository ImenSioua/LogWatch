"""Documentation interactive de l'API : Swagger UI sur /api/docs, spec OpenAPI sur /api/openapi.json (LW-102)."""
from flask import Blueprint, abort, jsonify, send_from_directory
from swagger_ui_bundle import swagger_ui_path

from .openapi import SPEC

bp = Blueprint("docs", __name__)

# Fichiers Swagger UI autorises (embarques dans le paquet swagger-ui-bundle : aucun CDN, fonctionne hors ligne)
ASSETS = {"swagger-ui.css", "swagger-ui-bundle.js", "swagger-ui-standalone-preset.js",
          "favicon-16x16.png", "favicon-32x32.png"}

PAGE = """<!DOCTYPE html>
<html lang="fr">
<head>
  <meta charset="UTF-8">
  <meta name="viewport" content="width=device-width, initial-scale=1">
  <title>LogWatch - API</title>
  <link rel="stylesheet" href="/api/docs/swagger-ui.css">
  <link rel="icon" type="image/png" href="/api/docs/favicon-32x32.png">
</head>
<body>
  <div id="swagger-ui"></div>
  <script src="/api/docs/swagger-ui-bundle.js"></script>
  <script src="/api/docs/swagger-ui-standalone-preset.js"></script>
  <script src="/api/docs/init.js"></script>
</body>
</html>
"""

INIT_JS = """window.onload = function () {
  window.ui = SwaggerUIBundle({
    url: "/api/openapi.json",
    dom_id: "#swagger-ui",
    deepLinking: true,
    validatorUrl: null,
    presets: [SwaggerUIBundle.presets.apis, SwaggerUIStandalonePreset],
    layout: "StandaloneLayout"
  });
};
"""


@bp.get("/api/openapi.json")
def openapi_spec():
    return jsonify(SPEC)


@bp.get("/api/docs")
def docs_page():
    return PAGE, 200, {"Content-Type": "text/html; charset=utf-8"}


@bp.get("/api/docs/init.js")
def docs_init():
    return INIT_JS, 200, {"Content-Type": "application/javascript; charset=utf-8"}


@bp.get("/api/docs/<path:filename>")
def docs_asset(filename):
    if filename not in ASSETS:
        abort(404)
    return send_from_directory(str(swagger_ui_path), filename)
