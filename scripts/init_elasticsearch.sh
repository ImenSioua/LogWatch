#!/usr/bin/env bash
# Cree la politique ILM puis l'index template logs-saas (LW-44).
# Usage : ./scripts/init_elasticsearch.sh [http://localhost:9200]
set -euo pipefail
ES="${1:-http://localhost:9200}"
H='Content-Type: application/json'

curl -fsS -X PUT "$ES/_ilm/policy/logs-saas-policy" -H "$H" \
  --data-binary @elasticsearch/ilm-policy-logs-saas.json; echo
curl -fsS -X PUT "$ES/_index_template/logs-saas" -H "$H" \
  --data-binary @elasticsearch/index-template-logs-saas.json; echo
