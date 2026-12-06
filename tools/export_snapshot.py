#!/usr/bin/env python3
"""Export the AQHTI repository from GraphDB into data/snapshot/ as a handful of gzipped N-Quads files.

    python3 tools/export_snapshot.py                  # from http://localhost:7200, repository AQHTI
    GDB_USER=aqhti-loader GDB_PASSWORD=... python3 tools/export_snapshot.py   # when reads need a login

Writes, replacing what was there (about six files, however many graphs the repository has):
    data/snapshot/manifest.tsv            file <TAB> graph IRI <TAB> statements, in load order
    data/snapshot/ontology.nq.gz          the ontology graph
    data/snapshot/core.nq.gz              source files, EPHT data, CHAA links, sites, watermark
    data/snapshot/aqs.nq.gz               every monthly pollutant graph from the AQS loader
    data/snapshot/derived-*.nq.gz         the CHAA daily AQI and monthly summaries
    data/snapshot/default.nt.gz           statements outside any named graph, if there are any
N-Quads keeps each statement's graph on its line, so a file holds many graphs and loads back
into the same ones. Only explicit statements are exported; GraphDB re-infers the rest.

Load it on a fresh clone with tools/load_snapshot.py. Standard library only.
"""
import argparse
import gzip
import json
import os
import re
import shutil
import sys
import tempfile
import time
import urllib.error
import urllib.parse
import urllib.request

HERE = os.path.dirname(os.path.abspath(__file__))
ROOT = os.path.dirname(HERE)
GRAPH_BASE = "http://example.org/aqhti/graph/"
ONTOLOGY_GRAPH = GRAPH_BASE + "aqhti-ontology"


class GraphDB:
    def __init__(self, url, repo):
        self.url, self.repo, self.token = url.rstrip("/"), repo, None
        user, pw = os.environ.get("GDB_USER"), os.environ.get("GDB_PASSWORD")
        if user:
            if not pw:
                sys.exit("GDB_USER is set but GDB_PASSWORD isn't")
            req = urllib.request.Request(f"{self.url}/rest/login", method="POST",
                                         data=json.dumps({"username": user, "password": pw}).encode(),
                                         headers={"Content-Type": "application/json"})
            with self.open(req) as r:
                self.token = r.headers.get("Authorization")
            if not self.token:
                sys.exit(f"GraphDB login as {user} returned no token")

    def open(self, req, timeout=900):
        if self.token:
            req.add_header("Authorization", self.token)
        try:
            return urllib.request.urlopen(req, timeout=timeout)
        except urllib.error.HTTPError as e:
            hint = " (set GDB_USER and GDB_PASSWORD)" if e.code == 401 else ""
            sys.exit(f"GraphDB {req.get_method()} {req.full_url} failed: HTTP {e.code}{hint}\n"
                     f"{e.read()[:400].decode(errors='replace')}")
        except urllib.error.URLError as e:
            sys.exit(f"GraphDB isn't answering at {self.url}: {e.reason}")

    def get(self, path, accept):
        return self.open(urllib.request.Request(f"{self.url}/repositories/{self.repo}{path}",
                                                headers={"Accept": accept}))


def ctx_param(graph):
    return "null" if graph is None else urllib.parse.quote(f"<{graph}>", safe="")


def bundle(graph):
    """File a graph goes into: one per kind, so the count stays small as months are added."""
    if graph is None:
        return "default.nt.gz"                     # statements outside any named graph (N-Triples)
    rest = graph[len(GRAPH_BASE):] if graph and graph.startswith(GRAPH_BASE) else ""
    if graph == ONTOLOGY_GRAPH:
        return "ontology.nq.gz"
    if re.match(r"aqs/\d+/\d{4}-\d{2}$", rest):
        return "aqs.nq.gz"
    if rest.startswith("derived/"):
        return f"derived-{re.sub(r'[^A-Za-z0-9-]+', '-', rest.split('/')[1])}.nq.gz"
    return "core.nq.gz"


class Progress:
    """One status line, redrawn in place on a terminal; a line every 10% when output is redirected."""
    def __init__(self, total):
        self.total, self.start, self.tty, self.shown = total, time.time(), sys.stderr.isatty(), -1

    def update(self, done, label, statements):
        frac = done / self.total if self.total else 1
        took = time.time() - self.start
        left = took / done * (self.total - done) if done else 0
        bar = "#" * int(frac * 30) + "-" * (30 - int(frac * 30))
        line = (f"[{bar}] {done}/{self.total} graphs  {statements:,} statements  "
                f"{self.clock(took)} elapsed" + (f", ~{self.clock(left)} left" if 0 < done < self.total else ""))
        if self.tty:
            width = shutil.get_terminal_size((100, 20)).columns
            tail = f"  {label}"
            sys.stderr.write("\r" + (line + tail)[:width - 1].ljust(width - 1))
            sys.stderr.flush()
        elif int(frac * 10) > self.shown:
            self.shown = int(frac * 10)
            print(line, file=sys.stderr, flush=True)

    def finish(self):
        if self.tty:
            sys.stderr.write("\n")

    @staticmethod
    def clock(sec):
        sec = int(sec)
        return f"{sec // 60}:{sec % 60:02d}"


LOAD_ORDER = lambda name: (name == "default.nt.gz", name != "ontology.nq.gz", name.startswith("derived-"),
                          name != "core.nq.gz", name)


def main():
    ap = argparse.ArgumentParser(description=__doc__, formatter_class=argparse.RawDescriptionHelpFormatter)
    ap.add_argument("--graphdb", default=os.environ.get("GRAPHDB_URL", "http://localhost:7200"))
    ap.add_argument("--repo", default=os.environ.get("REPO", "AQHTI"))
    ap.add_argument("--out", default=os.path.join(ROOT, "data", "snapshot"))
    args = ap.parse_args()

    gdb = GraphDB(args.graphdb, args.repo)
    print(f"Listing graphs in {args.repo} ...", flush=True)
    with gdb.get("/contexts", "application/sparql-results+json") as r:
        graphs = [b["contextID"]["value"] for b in json.loads(r.read())["results"]["bindings"]]
    if not graphs:
        sys.exit(f"Repository {args.repo} has no named graphs; nothing to export.")
    # load order: ontology first, then by name (derived graphs last, after what they are built from)
    graphs.sort(key=lambda g: (g != ONTOLOGY_GRAPH, "/derived/" in g, g))
    print(f"Exporting {len(graphs)} graphs to {os.path.relpath(args.out, ROOT)}/", flush=True)

    parent = os.path.dirname(os.path.abspath(args.out))
    os.makedirs(parent, exist_ok=True)
    for old in os.listdir(parent):                 # temp folders left by an interrupted run
        if old.startswith(".snapshot-"):
            shutil.rmtree(os.path.join(parent, old), ignore_errors=True)
    tmp = tempfile.mkdtemp(prefix=".snapshot-", dir=parent)
    rows, total, outs = [], 0, {}
    progress = Progress(len(graphs))
    try:
        for i, graph in enumerate(graphs + [None], 1):
            label = graph[len(GRAPH_BASE):] if graph and graph.startswith(GRAPH_BASE) else graph or "(default graph)"
            progress.update(min(i - 1, len(graphs)), label, total)
            with gdb.get(f"/size?context={ctx_param(graph)}", "text/plain") as r:
                n = int(r.read().decode().strip() or 0)
            if n == 0:
                progress.update(min(i, len(graphs)), label, total)
                continue
            name = bundle(graph)
            if name not in outs:
                outs[name] = gzip.open(os.path.join(tmp, name), "wb", compresslevel=9)
            fmt = "application/n-triples" if graph is None else "application/n-quads"
            with gdb.get(f"/statements?context={ctx_param(graph)}&infer=false", fmt) as r:
                shutil.copyfileobj(r, outs[name], 1 << 20)
            rows.append((name, graph or "", n))
            total += n
            progress.update(min(i, len(graphs)), label, total)
        progress.finish()
        for fh in outs.values():
            fh.close()
        rows.sort(key=lambda r: (LOAD_ORDER(r[0]), r[1]))
        with open(os.path.join(tmp, "manifest.tsv"), "w") as fh:
            fh.write("# file\tgraph\tstatements   (load with tools/load_snapshot.py)\n")
            for name, graph, n in rows:
                fh.write(f"{name}\t{graph}\t{n}\n")
        for name in sorted(outs, key=LOAD_ORDER):
            mine = [r for r in rows if r[0] == name]
            print(f"  {name:<28} {len(mine):>5} graph(s) {sum(r[2] for r in mine):>11,} statements")
        if os.path.isdir(args.out):
            shutil.rmtree(args.out)
        os.replace(tmp, args.out)
    except BaseException:
        for fh in outs.values():
            fh.close()
        shutil.rmtree(tmp, ignore_errors=True)
        raise
    size = sum(os.path.getsize(os.path.join(args.out, f)) for f in os.listdir(args.out))
    print(f"\n{len(rows)} graphs in {len(outs)} files, {total:,} statements, {size / 1e6:.1f} MB "
          f"-> {os.path.relpath(args.out, ROOT)}/")


if __name__ == "__main__":
    main()
