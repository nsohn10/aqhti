#!/usr/bin/env bash
# Create the AQHTI repository in GraphDB (if missing) and load the TTL files.
#
#   ./init_graphdb.sh [ttl-folder] [--reset]
#   REPO=AQHTI2 ./init_graphdb.sh ~/ttl
#   GRAPHDB_URL=http://127.0.0.1:7200 ./init_graphdb.sh ~/ttl
#   GDB_USER=admin GDB_PASSWORD=... ./init_graphdb.sh ~/ttl   # when GraphDB security is on
#
# - Uses repo-config.ttl next to this script to create the repository
#   (__REPO__ in that file is replaced with the repository name).
# - Loads aqhti-ontology.ttl first (from the data folder, the copy next to
#   this script, or ../ontology/), then every other .ttl in the folder, except repo-config.ttl.
# - Each file goes into its own named graph http://example.org/aqhti/graph/<file-name>
#   and is loaded with PUT, so re-running REPLACES that file's triples instead of duplicating them.
# - --reset deletes the repository first (asks you to type its name).
# - Prints record counts at the end.
set -euo pipefail

GRAPHDB_URL="${GRAPHDB_URL:-http://localhost:7200}"
REPO="${REPO:-AQHTI}"
DIR="."
RESET=0
for arg in "$@"; do
  case "$arg" in
    --reset) RESET=1 ;;
    *) DIR="${arg%/}" ;;
  esac
done
HERE="$(cd "$(dirname "$0")" && pwd)"
CONFIG="$HERE/repo-config.ttl"
TMP="$(mktemp -d)"
trap 'rm -rf "$TMP"' EXIT

say() { printf '%s\n' "$*"; }
die() { printf 'Error: %s\n' "$*" >&2; exit 1; }

[ -d "$DIR" ] || die "folder not found: $DIR"
# Optional login: with GraphDB security on, set GDB_USER and GDB_PASSWORD.
# Creating the repository needs an admin (or repository-manager) user.
TOKEN=""
gdb_curl() { if [ -n "$TOKEN" ]; then curl -H "Authorization: $TOKEN" "$@"; else curl "$@"; fi; }

code=$(curl -s -o /dev/null -w '%{http_code}' "$GRAPHDB_URL/rest/repositories" || true)
[ "$code" != "000" ] || die "GraphDB isn't answering at $GRAPHDB_URL. Start it first."
if [ -n "${GDB_USER:-}" ]; then
  [ -n "${GDB_PASSWORD:-}" ] || die "GDB_USER is set but GDB_PASSWORD isn't"
  body=$(python3 -c 'import json,os;print(json.dumps({"username":os.environ["GDB_USER"],"password":os.environ["GDB_PASSWORD"]}))')
  TOKEN=$(curl -si -X POST "$GRAPHDB_URL/rest/login" -H 'Content-Type: application/json' --data "$body" \
          | tr -d '\r' | sed -n 's/^[Aa]uthorization: //p')
  [ -n "$TOKEN" ] || die "login as $GDB_USER failed (wrong username or password?)"
  say "Logged in as $GDB_USER."
elif [ "$code" = 401 ]; then
  die "GraphDB security is on. Run with GDB_USER and GDB_PASSWORD set (an admin user, to create the repository)."
fi

exists() { gdb_curl -sf "$GRAPHDB_URL/rest/repositories" | grep -q "\"id\" *: *\"$REPO\""; }

if [ "$RESET" = 1 ] && exists; then
  printf 'This permanently deletes repository "%s" and all its data. Type the name to confirm: ' "$REPO"
  read -r answer
  [ "$answer" = "$REPO" ] || die "not confirmed, nothing deleted"
  gdb_curl -sf -X DELETE "$GRAPHDB_URL/rest/repositories/$REPO" >/dev/null || die "could not delete $REPO"
  say "Deleted repository $REPO."
fi

if exists; then
  say "Repository $REPO already exists; loading into it."
else
  [ -f "$CONFIG" ] || die "missing $CONFIG"
  sed "s/__REPO__/$REPO/g" "$CONFIG" > "$TMP/repo-config.ttl"
  code=$(gdb_curl -s -o "$TMP/create.out" -w '%{http_code}' -X POST "$GRAPHDB_URL/rest/repositories" \
         -H 'Content-Type: multipart/form-data' -F "config=@$TMP/repo-config.ttl")
  [ "$code" -lt 300 ] || die "creating repository failed (HTTP $code): $(cat "$TMP/create.out")"
  exists || die "GraphDB accepted the config but there's no repository named $REPO. Check the repository id in repo-config.ttl."
  say "Created repository $REPO."
fi

urlenc() { python3 -c 'import sys,urllib.parse;print(urllib.parse.quote(sys.argv[1],safe=""))' "$1"; }

load() {
  local file="$1" name graph code
  name="$(basename "$file" .ttl)"
  graph="<http://example.org/aqhti/graph/$name>"
  printf 'Loading %-40s ' "$(basename "$file")"
  code=$(gdb_curl -s -o "$TMP/load.out" -w '%{http_code}' -X PUT \
         -H 'Content-Type: text/turtle' --data-binary "@$file" \
         "$GRAPHDB_URL/repositories/$REPO/statements?context=$(urlenc "$graph")")
  if [ "$code" -lt 300 ]; then say "ok"; else say "FAILED (HTTP $code)"; head -c 400 "$TMP/load.out"; echo; return 1; fi
}

failed=0

# Ontology: the copy in the data folder wins; otherwise the one next to this script.
ONTO="$DIR/aqhti-ontology.ttl"
[ -f "$ONTO" ] || ONTO="$HERE/aqhti-ontology.ttl"
[ -f "$ONTO" ] || ONTO="$HERE/../ontology/aqhti-ontology.ttl"
[ -f "$ONTO" ] || die "aqhti-ontology.ttl not found in $DIR, next to this script, or in ontology/"
load "$ONTO" || failed=1

shopt -s nullglob
n=0
for f in "$DIR"/*.ttl; do
  case "$(basename "$f")" in
    aqhti-ontology.ttl|repo-config.ttl) continue ;;
  esac
  load "$f" || failed=1
  n=$((n + 1))
done
[ "$n" -gt 0 ] || say "Note: no data .ttl files in $DIR (only the ontology was loaded)."

say ""
say "Record counts in $REPO:"
QUERY='PREFIX aqh: <http://example.org/aqhti/ontology#>
SELECT ?class (COUNT(DISTINCT ?s) AS ?n) WHERE {
  VALUES ?class { aqh:HealthOutcomeRecord aqh:DailyAQIRecord aqh:DailyPollutantObservation
                  aqh:CommunityHealthAnalysisArea aqh:ZipCodeArea }
  ?s a ?class .
} GROUP BY ?class ORDER BY ?class'
gdb_curl -sf -G "$GRAPHDB_URL/repositories/$REPO" -H 'Accept: text/csv' --data-urlencode "query=$QUERY" \
  | sed 's#http://example.org/aqhti/ontology\##aqh:#' | tr ',' '\t' \
  || say "(count query failed)"

if [ "$failed" = 1 ]; then
  die "some files failed to load; see messages above"
fi
say ""
say "Done."
