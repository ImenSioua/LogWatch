#!/bin/sh
# Importe dans Kibana la vue de donnees, les 11 visualisations et le dashboard LogWatch (LW-71, LW-72, LW-73).
# Usage : sh scripts/import_kibana.sh        (KIBANA_URL=http://localhost:5601 par defaut)
set -eu
KIBANA_URL="${KIBANA_URL:-http://localhost:5601}"
FILE="$(dirname "$0")/../kibana/logwatch_dashboard.ndjson"
curl -fsS -X POST "$KIBANA_URL/api/saved_objects/_import?overwrite=true" \
  -H "kbn-xsrf: true" --form "file=@$FILE"
echo
