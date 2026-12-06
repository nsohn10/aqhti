#!/usr/bin/env python3
"""Serve the AQHTI dashboard and forward its read-only SPARQL queries to GraphDB.

    python3 serve_dashboard.py                                   # http://127.0.0.1:8000
    python3 serve_dashboard.py --graphdb http://127.0.0.1:7200 --port 8000

Open http://localhost:8000. The page sends its queries back to this server
(repository AQHTI; use http://localhost:8000/?repo=NAME for another), so GraphDB
needs no CORS setup and is never exposed directly.

Files served: the page, and chaa_boundaries.geojson if it sits next to this
script. Nothing else in the folder is reachable.

Only SPARQL queries (SELECT/ASK/CONSTRUCT/DESCRIBE, from the dashboard and its SPARQL tab) are forwarded:
  POST /repositories/<repo>   with a form body containing query=...
Updates (update=..., /statements, PUT, DELETE) are rejected with 403.
Standard library only.
"""
import argparse
import os
import re
import urllib.error
import urllib.parse
import urllib.request
from http.server import BaseHTTPRequestHandler, ThreadingHTTPServer

HERE = os.path.dirname(os.path.abspath(__file__))
PAGE_CANDIDATES = ("index.html", "aqhti-dashboard.html")
STATIC = {"/chaa_boundaries.geojson": ("chaa_boundaries.geojson", "application/geo+json")}
REPO_PATH = re.compile(r"^/repositories/([A-Za-z0-9_\-]+)/?$")
MAX_BODY = 1_000_000  # 1 MB is far more than any dashboard query


def find_page():
    for name in PAGE_CANDIDATES:
        path = os.path.join(HERE, name)
        if os.path.isfile(path):
            return path
    raise SystemExit(f"No dashboard page found next to this script ({', '.join(PAGE_CANDIDATES)}).")


class Handler(BaseHTTPRequestHandler):
    graphdb = "http://127.0.0.1:7200"
    page = None
    server_version = "aqhti-dashboard"

    def _send(self, code, body, ctype="text/plain; charset=utf-8"):
        data = body if isinstance(body, bytes) else body.encode("utf-8")
        self.send_response(code)
        self.send_header("Content-Type", ctype)
        self.send_header("Content-Length", str(len(data)))
        self.send_header("X-Content-Type-Options", "nosniff")
        self.send_header("Cache-Control", "no-store")  # always serve the latest page
        self.end_headers()
        if self.command != "HEAD":
            self.wfile.write(data)

    def do_GET(self):
        path = urllib.parse.urlsplit(self.path).path
        if path in ("/", "/index.html"):
            with open(self.page, "rb") as f:
                self._send(200, f.read(), "text/html; charset=utf-8")
        elif path in STATIC:
            name, ctype = STATIC[path]
            full = os.path.join(HERE, name)
            if not os.path.isfile(full):
                return self._send(404, "not found")
            with open(full, "rb") as f:
                self._send(200, f.read(), ctype)
        elif path == "/health":
            self._send(200, "ok")
        else:
            self._send(404, "not found")

    do_HEAD = do_GET

    def do_POST(self):
        path = urllib.parse.urlsplit(self.path).path
        m = REPO_PATH.match(path)
        if not m:
            return self._send(403, "only POST /repositories/<repo> queries are allowed")

        try:
            length = int(self.headers.get("Content-Length") or 0)
        except ValueError:
            return self._send(400, "bad Content-Length")
        if length <= 0 or length > MAX_BODY:
            return self._send(413 if length > MAX_BODY else 400, "missing or oversized body")
        body = self.rfile.read(length)

        form = urllib.parse.parse_qs(body.decode("utf-8", "replace"))
        if "update" in form or "query" not in form:
            return self._send(403, "only SPARQL queries are allowed (no updates)")

        target = f"{self.graphdb}/repositories/{m.group(1)}"
        req = urllib.request.Request(
            target,
            data=urllib.parse.urlencode(
                {"query": form["query"][0],
                 # the SPARQL tab's "include inferred statements" switch; nothing else is passed on
                 **({"infer": form["infer"][0]} if form.get("infer", [""])[0] in ("true", "false") else {})}
            ).encode("utf-8"),
            headers={
                "Content-Type": "application/x-www-form-urlencoded",
                "Accept": self.headers.get("Accept", "application/sparql-results+json"),
            },
            method="POST",
        )
        try:
            with urllib.request.urlopen(req, timeout=300) as r:
                self._send(r.status, r.read(), r.headers.get("Content-Type", "application/octet-stream"))
        except urllib.error.HTTPError as e:
            self._send(e.code, e.read() or str(e).encode())
        except (urllib.error.URLError, TimeoutError) as e:
            self._send(502, f"GraphDB not reachable at {self.graphdb}: {e}")

    def do_PUT(self):
        self._send(403, "read-only")

    do_DELETE = do_PATCH = do_PUT


def main():
    ap = argparse.ArgumentParser(description=__doc__.splitlines()[0])
    ap.add_argument("--graphdb", default=os.environ.get("GRAPHDB_URL", "http://127.0.0.1:7200"))
    ap.add_argument("--host", default="127.0.0.1", help="interface to listen on (default 127.0.0.1)")
    ap.add_argument("--port", type=int, default=int(os.environ.get("PORT", 8000)))
    args = ap.parse_args()

    Handler.graphdb = args.graphdb.rstrip("/")
    Handler.page = find_page()
    httpd = ThreadingHTTPServer((args.host, args.port), Handler)
    print(f"Dashboard on http://{args.host}:{args.port}  ->  GraphDB {Handler.graphdb}")
    print(f"Open http://localhost:{args.port}  (repository AQHTI; ?repo=NAME for another). Ctrl+C to stop.")
    try:
        httpd.serve_forever()
    except KeyboardInterrupt:
        pass


if __name__ == "__main__":
    main()
