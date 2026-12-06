#!/usr/bin/env python3
"""Rebuild the AQHTI repository in GraphDB from data/snapshot/ (made by tools/export_snapshot.py).

    docker compose up -d graphdb          # then wait ~30 s
    python3 tools/load_snapshot.py        # creates repository AQHTI if missing, loads every graph

    python3 tools/load_snapshot.py --clear            # empty the repository first (exact copy of the snapshot)
    REPO=AQHTI_TEST python3 tools/load_snapshot.py    # another repository
    GDB_USER=admin GDB_PASSWORD=... python3 tools/load_snapshot.py   # if the admin password isn't the default

Logs in as GraphDB's default admin (admin / root) unless GDB_USER and GDB_PASSWORD are set.
Creating, deleting (--clear) and loading a repository need an admin when GraphDB security is on.
With security off (a new GraphDB), no login is needed and a failed default login is ignored.

Before each file is loaded, the graphs it holds (listed in manifest.tsv) are emptied, so a
rerun replaces them instead of duplicating them. Afterwards the statement count of every graph is
compared with the manifest. Creating the repository uses graphdb/repo-config.ttl and needs an
admin (or repository-manager) user when security is on. Standard library only.
"""
import argparse
import gzip
import json
import os
import shutil
import sys
import time
import urllib.error
import urllib.parse
import urllib.request
import uuid

# GraphDB's out-of-the-box admin account; override with GDB_USER / GDB_PASSWORD
DEFAULT_USER, DEFAULT_PASSWORD = "admin", "root"

HERE = os.path.dirname(os.path.abspath(__file__))
ROOT = os.path.dirname(HERE)


class GraphDB:
    def __init__(self, url, repo):
        self.url, self.repo, self.token = url.rstrip("/"), repo, None

    def login(self, user, pw):
        req = urllib.request.Request(f"{self.url}/rest/login", method="POST",
                                     data=json.dumps({"username": user, "password": pw}).encode(),
                                     headers={"Content-Type": "application/json"})
        with self.open(req) as r:
            self.token = r.headers.get("Authorization")
        if not self.token:
            sys.exit(f"GraphDB login as {user} returned no token")

    def open(self, req, timeout=1800, quiet=False):
        if self.token:
            req.add_header("Authorization", self.token)
        try:
            return urllib.request.urlopen(req, timeout=timeout)
        except urllib.error.HTTPError as e:
            if quiet:
                raise
            hint = (" (GraphDB security is on: set GDB_USER and GDB_PASSWORD)" if e.code == 401 else
                    f" (user {os.environ.get('GDB_USER')} isn't allowed to do this; creating a repository needs "
                    "an admin, e.g. GDB_USER=admin)" if e.code == 403 else "")
            sys.exit(f"GraphDB {req.get_method()} {req.full_url} failed: HTTP {e.code}{hint}\n"
                     f"{e.read()[:400].decode(errors='replace')}")
        except urllib.error.URLError as e:
            sys.exit(f"GraphDB isn't answering at {self.url}: {e.reason}. Start it with: docker compose up -d graphdb")

    def repo_url(self, path=""):
        return f"{self.url}/repositories/{self.repo}{path}"

    def repositories(self):
        with self.open(urllib.request.Request(f"{self.url}/rest/repositories",
                                              headers={"Accept": "application/json"})) as r:
            return {x["id"] for x in json.loads(r.read())}

    def create_repository(self, config_path):
        cfg = open(config_path, "rb").read().replace(b"__REPO__", self.repo.encode())
        boundary = uuid.uuid4().hex
        body = (f"--{boundary}\r\nContent-Disposition: form-data; name=\"config\"; filename=\"repo-config.ttl\"\r\n"
                f"Content-Type: text/turtle\r\n\r\n").encode() + cfg + f"\r\n--{boundary}--\r\n".encode()
        req = urllib.request.Request(f"{self.url}/rest/repositories", data=body, method="POST",
                                     headers={"Content-Type": f"multipart/form-data; boundary={boundary}"})
        self.open(req).close()

    def size(self, graph):
        ctx = "null" if graph is None else urllib.parse.quote(f"<{graph}>", safe="")
        with self.open(urllib.request.Request(self.repo_url(f"/size?context={ctx}"),
                                              headers={"Accept": "text/plain"})) as r:
            return int(r.read().decode().strip() or 0)

    def drop(self, graphs, progress=None):
        """Empty several graphs, 25 per SPARQL update (the default graph separately)."""
        named = [g for g in graphs if g]
        for i in range(0, len(named), 25):
            if progress:
                progress.update(i, f"emptying {named[i].rsplit('/graph/', 1)[-1]}", "graphs")
            update = " ;\n".join(f"DROP SILENT GRAPH <{g}>" for g in named[i:i + 25])
            self.open(urllib.request.Request(self.repo_url("/statements"),
                                             data=urllib.parse.urlencode({"update": update}).encode(),
                                             headers={"Content-Type": "application/x-www-form-urlencoded"})).close()
        if None in graphs:
            self.open(urllib.request.Request(self.repo_url("/statements?context=null"), method="DELETE")).close()

    def load_file(self, name, data):
        if name.endswith(".nt.gz"):                # default graph: added to the null context explicitly
            url, ctype = self.repo_url("/statements?context=null"), "application/n-triples"
        else:                                      # each statement goes into the graph named on its line
            url, ctype = self.repo_url("/statements"), "application/n-quads"
        self.open(urllib.request.Request(url, data=data, method="POST", headers={"Content-Type": ctype})).close()

    def clear(self):
        self.open(urllib.request.Request(self.repo_url("/statements"), method="DELETE")).close()

    def delete_repository(self):
        """True if deleted; False if this user may not delete repositories."""
        try:
            self.open(urllib.request.Request(f"{self.url}/rest/repositories/{self.repo}", method="DELETE"),
                      quiet=True).close()
            return True
        except urllib.error.HTTPError as e:
            if e.code in (401, 403):
                return False
            raise


class Progress:
    """One status line redrawn in place on a terminal; a line every 10% when output is redirected."""
    def __init__(self, total):
        self.total, self.start, self.tty, self.shown = total, time.time(), sys.stderr.isatty(), -1

    def update(self, done, label, unit="statements"):
        self.unit = unit
        frac = min(done / self.total, 1) if self.total else 1
        took = time.time() - self.start
        rate = done / took if took else 0
        left = (self.total - done) / rate if rate else 0
        bar = "#" * int(frac * 30) + "-" * (30 - int(frac * 30))
        line = (f"[{bar}] {done:,}/{self.total:,} {self.unit}  {rate:,.0f}/s  {clock(took)} elapsed"
                + (f", ~{clock(left)} left" if 0 < done < self.total else "") + f"  {label}")
        if self.tty:
            width = shutil.get_terminal_size((100, 20)).columns
            sys.stderr.write("\r" + line[:width - 1].ljust(width - 1)); sys.stderr.flush()
        elif int(frac * 10) > self.shown:
            self.shown = int(frac * 10); print(line, file=sys.stderr, flush=True)

    def finish(self):
        if self.tty:
            sys.stderr.write("\n")


def clock(sec):
    sec = int(sec)
    return f"{sec // 3600}:{sec % 3600 // 60:02d}:{sec % 60:02d}" if sec >= 3600 else f"{sec // 60}:{sec % 60:02d}"


def chunks(path, size):
    """Yield the file's lines in batches of `size`. N-Quads lines are independent, except for blank
    nodes (a label means the same node only within one request), so a file with any is sent whole."""
    with gzip.open(path, "rt", encoding="utf-8") as fh:
        lines = fh.readlines()
    if any("_:" in ln for ln in lines):
        size = len(lines) or 1
    for i in range(0, len(lines), size):
        yield i, "".join(lines[i:i + size]).encode("utf-8")


def read_manifest(path):
    rows = []
    for line in open(path):
        if not line.strip() or line.startswith("#"):
            continue
        name, graph, n = line.rstrip("\n").split("\t")
        rows.append((name, graph or None, int(n)))
    return rows


def main():
    ap = argparse.ArgumentParser(description=__doc__, formatter_class=argparse.RawDescriptionHelpFormatter)
    ap.add_argument("--graphdb", default=os.environ.get("GRAPHDB_URL", "http://127.0.0.1:7200"))
    ap.add_argument("--repo", default=os.environ.get("REPO", "AQHTI"))
    ap.add_argument("--snapshot", default=os.path.join(ROOT, "data", "snapshot"))
    ap.add_argument("--config", default=os.path.join(ROOT, "graphdb", "repo-config.ttl"))
    ap.add_argument("--clear", action="store_true", help="delete every statement in the repository first")
    ap.add_argument("--batch", type=int, default=100_000, help="statements per request (default 100,000)")
    ap.add_argument("--skip", action="append", default=[], metavar="FILE",
                    help="leave out a snapshot file (wildcards allowed, e.g. 'derived-*'); repeatable")
    args = ap.parse_args()

    manifest = os.path.join(args.snapshot, "manifest.tsv")
    if not os.path.exists(manifest):
        sys.exit(f"No {os.path.relpath(manifest, ROOT)}. Make one with tools/export_snapshot.py.")
    rows = read_manifest(manifest)
    if args.skip:
        import fnmatch
        skipped = sorted({f for f, _, _ in rows if any(fnmatch.fnmatch(f, pat) for pat in args.skip)})
        rows = [r for r in rows if r[0] not in skipped]
        print("Leaving out: " + (", ".join(skipped) or "(nothing matched)"))

    gdb = GraphDB(args.graphdb, args.repo)
    print(f"Connecting to GraphDB at {gdb.url} (repository {args.repo}) ...", flush=True)
    deadline = time.time() + 300                   # GraphDB can take a minute or two after docker compose up
    while True:
        try:
            with urllib.request.urlopen(f"{gdb.url}/rest/repositories", timeout=5):
                pass
            break
        except urllib.error.HTTPError as e:
            if e.code in (401, 403):
                break                                # security on: it answers, it just needs a login
            reason = f"HTTP {e.code}"
        except Exception as e:                       # refused, reset or no answer within 5 s
            reason = getattr(e, "reason", None) or type(e).__name__
        if time.time() > deadline:
            sys.exit(f"GraphDB at {gdb.url} still isn't answering after 5 minutes ({reason}). "
                     "Check: docker compose ps   and   docker logs aqhti-graphdb")
        print(f"  GraphDB isn't ready yet ({reason}); retrying in 5 s ...", flush=True)
        time.sleep(5)
    print("GraphDB is answering.", flush=True)
    user, pw = os.environ.get("GDB_USER"), os.environ.get("GDB_PASSWORD")
    if user:
        if not pw:
            sys.exit("GDB_USER is set but GDB_PASSWORD isn't")
        gdb.login(user, pw)
        print(f"Logged in as {user}.")
    else:
        try:                                         # default admin; harmless when security is off
            gdb.login(DEFAULT_USER, DEFAULT_PASSWORD)
            print(f"Logged in as the default admin ({DEFAULT_USER}).")
        except SystemExit:
            gdb.token = None
            print(f"Default admin login ({DEFAULT_USER} / {DEFAULT_PASSWORD}) didn't work; continuing without "
                  "a login. If GraphDB security is on, set GDB_USER and GDB_PASSWORD to an admin account.")

    fresh = False
    if args.repo not in gdb.repositories():
        fresh = True
        gdb.create_repository(args.config)
        if args.repo not in gdb.repositories():
            sys.exit(f"GraphDB accepted the config but there's no repository {args.repo}; check {args.config}")
        print(f"Created repository {args.repo}")
    elif args.clear:
        print(f"Clearing repository {args.repo}: deleting it and creating it again empty ...", flush=True)
        if gdb.delete_repository():
            gdb.create_repository(args.config)
            if args.repo not in gdb.repositories():
                sys.exit(f"Deleted {args.repo} but couldn't create it again; check {args.config}")
            print(f"Recreated repository {args.repo} (empty)")
        else:
            print(f"  user {os.environ.get('GDB_USER')} may not delete repositories, so deleting every statement "
                  "instead. With a large repository this takes several minutes, with no progress to show "
                  "(use an admin, GDB_USER=admin, to make it instant) ...", flush=True)
            t0 = time.time()
            gdb.clear()
            print(f"Emptied repository {args.repo} in {clock(time.time() - t0)}")
        fresh = True

    started = time.time()
    files = list(dict.fromkeys(name for name, _, _ in rows))       # manifest order = load order
    if not fresh:                                                  # replace, don't add to, what's there
        graphs = [g for _, g, _ in rows]
        print(f"Emptying the {len(graphs)} graphs the snapshot will replace (slow when they hold data; "
              f"--clear is faster for a full reload) ...", flush=True)
        dp = Progress(len([g for g in graphs if g]))
        dp.update(0, "starting", "graphs")
        gdb.drop(graphs, dp)
        dp.update(dp.total, "done", "graphs")
        dp.finish()
    total = sum(n for _, _, n in rows)
    print(f"Loading {total:,} statements from {len(files)} files "
          f"(GraphDB also infers statements as it goes, so expect several minutes)", flush=True)
    progress, done = Progress(total), 0
    progress.update(0, "starting")
    for name in files:
        expected = sum(n for f, _, n in rows if f == name)
        sent_lines = 0
        progress.update(done, f"{name}: reading")
        for _, data in chunks(os.path.join(args.snapshot, name), args.batch):
            progress.update(done + min(sent_lines, expected), f"{name}: GraphDB loading")
            gdb.load_file(name, data)
            sent_lines += data.count(b"\n")
            progress.update(done + min(sent_lines, expected), name)
        done += expected
        progress.update(done, name)
    progress.finish()

    print("Checking statement counts ...", flush=True)
    bad = [(name, n, got) for name, graph, n in rows for got in [gdb.size(graph)] if got != n]
    print(f"Loaded {len(rows)} graphs from {len(files)} files, {total:,} statements into {args.repo} "
          f"in {clock(time.time() - started)}")
    if bad:
        print("Statement counts that differ from the manifest:")
        for name, want, got in bad:
            print(f"  {name}: expected {want:,}, repository has {got:,}")
        sys.exit(1)
    print("Every graph matches the snapshot.")


if __name__ == "__main__":
    main()
