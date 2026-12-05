#!/usr/bin/env bash
# Runs ON the instance (deploy.sh calls it with sudo). Safe to re-run.
# - Adds 2 GiB swap
# - Installs Docker, nginx
# - Runs GraphDB in Docker, reachable only from the instance (127.0.0.1:7200),
#   with a heap sized to the instance's RAM
# - Runs serve_dashboard.py as a systemd service on 127.0.0.1:8000
# - nginx on port 80 forwards to the dashboard server
set -euo pipefail

APP_DIR="${APP_DIR:-/home/ec2-user/aqhti/app}"
APP_USER="${APP_USER:-ec2-user}"
DASH_PORT="${DASH_PORT:-8000}"
GRAPHDB_IMAGE="${GRAPHDB_IMAGE:-ontotext/graphdb:10.8.0}"

say() { printf '[setup] %s\n' "$*"; }
die() { printf '[setup] Error: %s\n' "$*" >&2; exit 1; }

[ "$(id -u)" = 0 ] || die "run with sudo"
[ -f "$APP_DIR/serve_dashboard.py" ] || die "$APP_DIR/serve_dashboard.py not found"

# --- memory: heap by instance size ---
MEM_MB=$(awk '/MemTotal/ {print int($2/1024)}' /proc/meminfo)
# Page cache is kept small so more heap is free for GROUP BY / DISTINCT queries;
# GraphDB refuses those when free heap drops below its threshold (default 250 MB).
if   [ "$MEM_MB" -lt 1500 ]; then HEAP=640m;  CACHE=128m; THRESH_MB=64    # t3.micro
elif [ "$MEM_MB" -lt 3000 ]; then HEAP=1280m; CACHE=192m; THRESH_MB=100   # t3.small
elif [ "$MEM_MB" -lt 6000 ]; then HEAP=2560m; CACHE=512m; THRESH_MB=250   # t3.medium
else HEAP=5g; CACHE=1g; THRESH_MB=250; fi
THRESH=$((THRESH_MB * 1024 * 1024))
say "RAM ${MEM_MB} MB -> GraphDB heap $HEAP, page cache $CACHE, group-by threshold ${THRESH_MB} MB"

# --- swap ---
if ! swapon --show | grep -q /swapfile; then
  [ -f /swapfile ] || { fallocate -l 2G /swapfile; chmod 600 /swapfile; mkswap /swapfile >/dev/null; }
  swapon /swapfile
  grep -q '^/swapfile' /etc/fstab || echo '/swapfile swap swap defaults 0 0' >> /etc/fstab
  say "2 GiB swap on"
else
  say "swap already on"
fi

# --- packages ---
dnf install -y -q docker nginx python3 >/dev/null
systemctl enable --now docker >/dev/null 2>&1

# --- GraphDB ---
CURRENT_OPTS=$(docker inspect -f '{{range .Config.Env}}{{println .}}{{end}}' graphdb 2>/dev/null | sed -n 's/^GDB_JAVA_OPTS=//p' || true)
# "defaut." is GraphDB's own spelling of this property; the corrected spelling is set too in case a version uses it.
WANT_OPTS="-Xms$HEAP -Xmx$HEAP -Dgraphdb.page.cache.size=$CACHE -Ddefaut.min.distinct.threshold=$THRESH -Ddefault.min.distinct.threshold=$THRESH"
if [ "$CURRENT_OPTS" != "$WANT_OPTS" ]; then
  docker rm -f graphdb >/dev/null 2>&1 || true   # data lives in the graphdb-data volume and is kept
  docker run -d --name graphdb --restart unless-stopped \
    -p 127.0.0.1:7200:7200 \
    -e GDB_JAVA_OPTS="$WANT_OPTS" \
    -v graphdb-data:/opt/graphdb/home \
    "$GRAPHDB_IMAGE" >/dev/null
  say "GraphDB container started ($GRAPHDB_IMAGE)"
else
  docker start graphdb >/dev/null 2>&1 || true
  say "GraphDB container already configured"
fi
say "waiting for GraphDB..."
for _ in $(seq 1 90); do
  curl -sf http://127.0.0.1:7200/rest/repositories >/dev/null && break
  sleep 2
done
curl -sf http://127.0.0.1:7200/rest/repositories >/dev/null || die "GraphDB didn't start; check: sudo docker logs graphdb"
say "GraphDB up"

# --- dashboard server ---
cat > /etc/systemd/system/aqhti-dashboard.service <<EOF
[Unit]
Description=AQHTI dashboard (serves page, forwards queries to GraphDB)
After=network-online.target docker.service

[Service]
User=$APP_USER
WorkingDirectory=$APP_DIR
ExecStart=/usr/bin/python3 $APP_DIR/serve_dashboard.py --graphdb http://127.0.0.1:7200
Restart=always
RestartSec=3

[Install]
WantedBy=multi-user.target
EOF
systemctl daemon-reload
systemctl enable aqhti-dashboard >/dev/null 2>&1
systemctl restart aqhti-dashboard
say "dashboard service running"

# --- nginx: port 80 -> dashboard server ---
[ -f /etc/nginx/nginx.conf.orig ] || cp /etc/nginx/nginx.conf /etc/nginx/nginx.conf.orig
cat > /etc/nginx/nginx.conf <<EOF
user nginx;
worker_processes auto;
error_log /var/log/nginx/error.log;
pid /run/nginx.pid;
events { worker_connections 1024; }
http {
    access_log /var/log/nginx/access.log;
    server_tokens off;
    server {
        listen 80 default_server;
        server_name _;
        client_max_body_size 10m;
        location / {
            proxy_pass http://127.0.0.1:$DASH_PORT;
            proxy_set_header Host \$host;
            proxy_set_header X-Forwarded-For \$proxy_add_x_forwarded_for;
            proxy_read_timeout 300s;
        }
    }
}
EOF
nginx -t -q
systemctl enable nginx >/dev/null 2>&1
systemctl restart nginx

sleep 2
code=$(curl -s -o /dev/null -w '%{http_code}' http://127.0.0.1/ || true)
[ "$code" = 200 ] && say "dashboard answers on port 80" \
  || say "Warning: port 80 returned HTTP $code; check: sudo journalctl -u aqhti-dashboard -n 50"
