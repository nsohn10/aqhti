#!/usr/bin/env bash
# Rebuild the AQHTI repository from scratch: clear it, load the sources, pull EPA AQS data,
# derive the health-area air quality, and write the snapshot for fresh clones.
#
#   export GDB_USER=aqhti-loader GDB_PASSWORD=...        # a GraphDB user that can write
#   export AQS_EMAIL=you@example.com AQS_KEY=...         # EPA AQS API key
#   ./tools/rebuild.sh                                   # asks you to type the repository name first
#   ./tools/rebuild.sh --yes                             # no question (for scripts)
#
# Steps:
#   1. delete every statement in the repository (created first if it doesn't exist; that needs an admin)
#   2. load the ontology and every file in data/ttl/          (graphdb/init_graphdb.sh)
#   3. AQS API: ozone, PM10, NO2, SO2 for 2010-2019, PM2.5 for 2010-2025
#      (2020-2025 for the first four come from the AirData files in data/ttl/)
#   4. site -> health-area links, then daily and monthly health-area AQI
#   5. export the result to data/snapshot/
# Expect 20-40 minutes, most of it waiting on the AQS API.
set -euo pipefail

HERE="$(cd "$(dirname "$0")" && pwd)"
ROOT="$(dirname "$HERE")"
GRAPHDB_URL="${GRAPHDB_URL:-http://127.0.0.1:7200}"
REPO="${REPO:-AQHTI}"
export GRAPHDB_URL REPO
YES=0
[ "${1:-}" = "--yes" ] && YES=1

die() { printf 'Error: %s\n' "$*" >&2; exit 1; }
step() { printf '\n== %s  (%s)\n' "$1" "$(date +%H:%M:%S)"; }

[ -n "${AQS_EMAIL:-}" ] && [ -n "${AQS_KEY:-}" ] || die "set AQS_EMAIL and AQS_KEY"
cd "$ROOT"

# login (optional: GraphDB security may be off)
AUTH=()
if [ -n "${GDB_USER:-}" ]; then
  [ -n "${GDB_PASSWORD:-}" ] || die "GDB_USER is set but GDB_PASSWORD isn't"
  body=$(python3 -c 'import json,os;print(json.dumps({"username":os.environ["GDB_USER"],"password":os.environ["GDB_PASSWORD"]}))')
  TOKEN=$(curl -si -X POST "$GRAPHDB_URL/rest/login" -H 'Content-Type: application/json' --data "$body" \
          | tr -d '\r' | sed -n 's/^[Aa]uthorization: //p')
  [ -n "$TOKEN" ] || die "login as $GDB_USER failed"
  AUTH=(-H "Authorization: $TOKEN")
fi
curl -s -o /dev/null "${AUTH[@]+"${AUTH[@]}"}" "$GRAPHDB_URL/rest/repositories" \
  || die "GraphDB isn't answering at $GRAPHDB_URL. Start it with: docker compose up -d graphdb"

step "1/5 Clear repository $REPO"
if curl -sf "${AUTH[@]+"${AUTH[@]}"}" "$GRAPHDB_URL/rest/repositories" | grep -q "\"id\" *: *\"$REPO\""; then
  n=$(curl -sf "${AUTH[@]+"${AUTH[@]}"}" "$GRAPHDB_URL/repositories/$REPO/size" || echo "?")
  if [ "$YES" != 1 ]; then
    printf 'This permanently deletes all %s statements in repository "%s". Type the name to confirm: ' "$n" "$REPO"
    read -r answer
    [ "$answer" = "$REPO" ] || die "not confirmed, nothing deleted"
  fi
  code=$(curl -s -o /dev/null -w '%{http_code}' -X DELETE "${AUTH[@]+"${AUTH[@]}"}" "$GRAPHDB_URL/repositories/$REPO/statements")
  [ "$code" -lt 300 ] || die "clearing $REPO failed (HTTP $code)"
  echo "Deleted $n statements."
else
  echo "Repository $REPO doesn't exist yet; step 2 creates it."
fi

step "2/5 Ontology and data/ttl files"
"$ROOT/graphdb/init_graphdb.sh" "$ROOT/data/ttl"

step "3/5 EPA AQS API (prints each pollutant and year)"
python3 tools/incremental_load.py --fresh --no-derive --backfill 2010-2019 --params 44201,81102,42602,42401
python3 tools/incremental_load.py --fresh --no-derive --backfill 2010-2025 --params 88101

step "4/5 Health-area links and AQI"
python3 tools/build_chaa_links.py --load
python3 tools/build_chaa_aqi.py

step "5/5 Snapshot"
python3 tools/export_snapshot.py

step "Done"
echo "Commit data/snapshot/ so a fresh clone can load this state with: python3 tools/load_snapshot.py"
