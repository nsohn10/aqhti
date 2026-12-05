#!/usr/bin/env bash
# Copy the app and data to the instance, set it up, and load GraphDB.
# Run from your Mac after launch_ec2.sh. Re-run any time to push updates.
#
#   ./deploy/deploy.sh <ttl-folder>            # copy, set up, load data
#   ./deploy/deploy.sh <ttl-folder> --no-load  # copy and set up only (page/server changes)
#
# App files are taken from this repo:
#   app/aqhti-dashboard.html  app/serve_dashboard.py
#   graphdb/init_graphdb.sh   graphdb/repo-config.ttl   ontology/aqhti-ontology.ttl
#   app/chaa_boundaries.geojson
# <ttl-folder> holds the .ttl data files to load (e.g. data/ttl).
set -euo pipefail

HERE="$(cd "$(dirname "$0")" && pwd)"
ROOT="$(cd "$HERE/.." && pwd)"
STATE="$HERE/.aqhti-instance"
die() { printf 'Error: %s\n' "$*" >&2; exit 1; }
say() { printf '%s\n' "$*"; }

[ $# -ge 1 ] || die "usage: ./deploy/deploy.sh <ttl-folder> [--no-load]"
TTL="${1%/}"; LOAD=1
[ "${2:-}" = "--no-load" ] && LOAD=0
[ -f "$STATE" ] || die "no $STATE; run ./deploy/launch_ec2.sh first"
# shellcheck disable=SC1090
. "$STATE"

APP_FILES=(
  "$ROOT/app/aqhti-dashboard.html"
  "$ROOT/app/serve_dashboard.py"
  "$ROOT/graphdb/init_graphdb.sh"
  "$ROOT/graphdb/repo-config.ttl"
  "$ROOT/ontology/aqhti-ontology.ttl"
  "$ROOT/app/chaa_boundaries.geojson"
)
missing=()
for f in "${APP_FILES[@]}"; do [ -f "$f" ] || missing+=("${f#$ROOT/}"); done
[ ${#missing[@]} -eq 0 ] || die "missing in repo: ${missing[*]}"
[ -d "$TTL" ] || die "folder not found: $TTL"
ls "$TTL"/*.ttl >/dev/null 2>&1 || die "no .ttl files in $TTL"

SSH_OPTS=(-i "$KEY_FILE" -o StrictHostKeyChecking=accept-new -o ConnectTimeout=10)
REMOTE="ec2-user@$PUBLIC_IP"

say "Waiting for SSH on $PUBLIC_IP (up to ~3 min)..."
ok=0
for i in $(seq 1 12); do
  if err=$(ssh "${SSH_OPTS[@]}" -o BatchMode=yes "$REMOTE" true 2>&1); then ok=1; break; fi
  say "  attempt $i: $(printf '%s' "$err" | tail -n 1)"
  case "$err" in
    *"Permission denied"*) die "the instance rejected $KEY_FILE. It isn't the private key for the instance's key pair." ;;
  esac
  sleep 5
done
[ "$ok" = 1 ] || die "can't SSH to $PUBLIC_IP. 'timed out' = security group doesn't allow your current IP on port 22 (group $SG_ID); 'refused' = instance still booting, re-run in a minute."

say "Copying files..."
ssh "${SSH_OPTS[@]}" "$REMOTE" 'mkdir -p ~/aqhti/app ~/aqhti/ttl'
scp "${SSH_OPTS[@]}" -q "${APP_FILES[@]}" "$HERE/setup_server.sh" "$REMOTE:aqhti/app/"
scp "${SSH_OPTS[@]}" -q "$TTL"/*.ttl "$REMOTE:aqhti/ttl/"
ssh "${SSH_OPTS[@]}" "$REMOTE" 'cd ~/aqhti/app && cp aqhti-dashboard.html index.html && chmod +x init_graphdb.sh setup_server.sh'

say "Setting up the server..."
ssh "${SSH_OPTS[@]}" "$REMOTE" 'sudo bash ~/aqhti/app/setup_server.sh'

if [ "$LOAD" = 1 ]; then
  say "Loading data into GraphDB (replaces each file's graph, no duplicates)..."
  ssh "${SSH_OPTS[@]}" "$REMOTE" 'cd ~/aqhti/app && GRAPHDB_URL=http://127.0.0.1:7200 ./init_graphdb.sh ~/aqhti/ttl'
fi

say ""
say "Done. Open http://$PUBLIC_IP"
