#!/usr/bin/env python3
"""Link AQHTI monitoring sites to the CHAA (Community Health Analysis Area) they sit in.

    python3 tools/build_chaa_links.py                      # writes data/ttl/chaa_links.ttl
    python3 tools/build_chaa_links.py --load               # ...and PUTs it into GraphDB
    python3 tools/build_chaa_links.py --boundaries other.geojson --max-km 15

What it writes (named graph http://example.org/aqhti/graph/chaa_links with --load):
    <site/04-013-3002> aqh:locatedIn <chaa/67> .            # point-in-polygon
    <chaa/67> aqh:locatedIn <county/04013> .                # CHAAs whose County is Maricopa
    <chaa/40> aqh:nearestSite <site/04-013-4003> ;          # every Maricopa CHAA, monitored or not
              aqh:nearestSiteDistanceKm 6.3 .               # from the CHAA's centroid

Site coordinates: read from GraphDB (the sites already carry aqh:latitude/longitude).
If AQS_EMAIL and AQS_KEY are set, sites that AQS lists for Maricopa County but GraphDB
lacks are added from the AQS monitors/byCounty service.

GraphDB login: set GDB_USER and GDB_PASSWORD when security is on and reads need a login.

Safety check: the boundary file's CHAA IDs must be the same IDs the EPHT data uses.
The script compares each boundary name with the EPHT label of the same ID and stops
if they disagree (use --force to write anyway). Standard library only.
"""
import argparse
import datetime as dt
import difflib
import json
import math
import os
import re
import sys
import time
import urllib.parse
import urllib.request

HERE = os.path.dirname(os.path.abspath(__file__))
ROOT = os.path.dirname(HERE)
RES = "http://example.org/aqhti/resource/"
GRAPH = "http://example.org/aqhti/graph/chaa_links"
MARICOPA_COUNTY = "county/04013"
AQS_PARAMS = "44201,81102,42602,42401,88101"   # ozone, PM10, NO2, SO2, PM2.5


# ---------------------------------------------------------------- HTTP helpers

class GraphDB:
    def __init__(self, url, repo):
        self.url, self.repo, self.token = url.rstrip("/"), repo, None
        user, pw = os.environ.get("GDB_USER"), os.environ.get("GDB_PASSWORD")
        if user:
            if not pw:
                sys.exit("GDB_USER is set but GDB_PASSWORD isn't")
            self.login(user, pw)

    def login(self, user, pw):
        req = urllib.request.Request(f"{self.url}/rest/login", method="POST",
                                     data=json.dumps({"username": user, "password": pw}).encode(),
                                     headers={"Content-Type": "application/json"})
        with urllib.request.urlopen(req) as r:
            self.token = r.headers.get("Authorization")
        if not self.token:
            sys.exit(f"GraphDB login as {user} returned no token")

    def _send(self, req):
        if self.token:
            req.add_header("Authorization", self.token)
        try:
            with urllib.request.urlopen(req, timeout=120) as r:
                return r.read()
        except urllib.error.HTTPError as e:
            hint = " (security is on: set GDB_USER and GDB_PASSWORD)" if e.code == 401 else ""
            sys.exit(f"GraphDB {req.get_method()} {req.full_url} failed: HTTP {e.code}{hint}\n"
                     f"{e.read()[:400].decode(errors='replace')}")
        except urllib.error.URLError as e:
            sys.exit(f"GraphDB isn't answering at {self.url}: {e.reason}")

    def select(self, query):
        req = urllib.request.Request(f"{self.url}/repositories/{self.repo}",
                                     data=urllib.parse.urlencode({"query": query}).encode(),
                                     headers={"Accept": "application/sparql-results+json",
                                              "Content-Type": "application/x-www-form-urlencoded"})
        rows = json.loads(self._send(req))["results"]["bindings"]
        return [{k: v["value"] for k, v in row.items()} for row in rows]

    def put_graph(self, graph, turtle):
        ctx = urllib.parse.quote(f"<{graph}>", safe="")
        req = urllib.request.Request(f"{self.url}/repositories/{self.repo}/statements?context={ctx}",
                                     data=turtle.encode(), method="PUT",
                                     headers={"Content-Type": "text/turtle"})
        self._send(req)


def aqs_monitors(email, key):
    """Sites AQS lists for Maricopa County, keyed by AQS site ID (04-013-NNNN)."""
    today = dt.date.today()
    params = {"email": email, "key": key, "param": AQS_PARAMS, "state": "04", "county": "013",
              "bdate": "20150101", "edate": today.strftime("%Y%m%d")}
    url = "https://aqs.epa.gov/data/api/monitors/byCounty?" + urllib.parse.urlencode(params)
    with urllib.request.urlopen(url, timeout=180) as r:
        body = json.loads(r.read())
    header = (body.get("Header") or [{}])[0]
    if header.get("status") not in ("Success", "No data matched your selection"):
        sys.exit(f"AQS monitors request failed: {header.get('status')} {header.get('error')}")
    sites = {}
    for m in body.get("Data") or []:
        sid = f"04-013-{int(m['site_number']):04d}"
        if m.get("latitude") is None or m.get("longitude") is None:
            continue
        sites[sid] = {"lat": float(m["latitude"]), "lon": float(m["longitude"]),
                      "name": m.get("local_site_name") or "", "datum": m.get("datum") or ""}
    return sites


# ---------------------------------------------------------------- geometry

def rings_of(geometry):
    """[(outer_ring, [holes...]), ...] for a Polygon or MultiPolygon, rings as [(lon, lat)]."""
    t, c = geometry["type"], geometry["coordinates"]
    polys = [c] if t == "Polygon" else c if t == "MultiPolygon" else []
    return [([tuple(p[:2]) for p in poly[0]], [[tuple(p[:2]) for p in h] for h in poly[1:]])
            for poly in polys]


def in_ring(x, y, ring):
    inside = False
    j = len(ring) - 1
    for i in range(len(ring)):
        xi, yi = ring[i]
        xj, yj = ring[j]
        if (yi > y) != (yj > y) and x < (xj - xi) * (y - yi) / (yj - yi) + xi:
            inside = not inside
        j = i
    return inside


def contains(polys, lon, lat):
    return any(in_ring(lon, lat, outer) and not any(in_ring(lon, lat, h) for h in holes)
               for outer, holes in polys)


def centroid(polys):
    """Area-weighted centroid of the outer rings (good enough for distances in km)."""
    a_sum = cx = cy = 0.0
    for outer, _ in polys:
        a = 0.0
        x = y = 0.0
        for (x0, y0), (x1, y1) in zip(outer, outer[1:] + outer[:1]):
            cross = x0 * y1 - x1 * y0
            a += cross
            x += (x0 + x1) * cross
            y += (y0 + y1) * cross
        if a:
            a_sum += a / 2
            cx += x / 6
            cy += y / 6
    if not a_sum:
        pts = [p for outer, _ in polys for p in outer]
        return sum(p[0] for p in pts) / len(pts), sum(p[1] for p in pts) / len(pts)
    return cx / a_sum, cy / a_sum


def km(lon1, lat1, lon2, lat2):
    r = 6371.0
    p1, p2 = math.radians(lat1), math.radians(lat2)
    dp, dl = p2 - p1, math.radians(lon2 - lon1)
    a = math.sin(dp / 2) ** 2 + math.cos(p1) * math.cos(p2) * math.sin(dl / 2) ** 2
    return 2 * r * math.asin(math.sqrt(a))


# ---------------------------------------------------------------- name check

def norm(name):
    s = name.upper().replace("&", " ").replace("/", " ").replace("-", " ").replace(".", " ")
    s = re.sub(r"\bVILLAGE\b|\bCO\b|\bCOUNTY\b", " ", s)
    s = re.sub(r"\bN\b", "NORTH", s); s = re.sub(r"\bS\b", "SOUTH", s)
    s = re.sub(r"\bE\b", "EAST", s);  s = re.sub(r"\bW\b", "WEST", s)
    return set(s.split())


def names_agree(a, b):
    ta, tb = norm(a), norm(b)
    if not (ta and tb):
        return False
    if len(ta & tb) / min(len(ta), len(tb)) > 0.5:
        return True
    # tolerate spelling differences between ADHS sources, e.g. EAGAR vs EAGER
    return difflib.SequenceMatcher(None, " ".join(sorted(ta)), " ".join(sorted(tb))).ratio() >= 0.85


# ---------------------------------------------------------------- main

def ttl_str(s):
    return '"' + s.replace("\\", "\\\\").replace('"', '\\"') + '"'


def main():
    ap = argparse.ArgumentParser(description=__doc__, formatter_class=argparse.RawDescriptionHelpFormatter)
    ap.add_argument("--boundaries", default=os.path.join(ROOT, "app", "chaa_boundaries.geojson"))
    ap.add_argument("--out", default=os.path.join(ROOT, "data", "ttl", "chaa_links.ttl"))
    ap.add_argument("--graphdb", default=os.environ.get("GRAPHDB_URL", "http://localhost:7200"))
    ap.add_argument("--repo", default=os.environ.get("REPO", "AQHTI"))
    ap.add_argument("--max-km", type=float, default=15.0,
                    help="only record a nearest site within this distance of a CHAA's centroid")
    ap.add_argument("--load", action="store_true", help=f"PUT the result into graph <{GRAPH}>")
    ap.add_argument("--force", action="store_true", help="write even if boundary names don't match EPHT")
    args = ap.parse_args()

    gdb = GraphDB(args.graphdb, args.repo)

    # 1. Sites and their coordinates
    rows = gdb.select("""
        PREFIX aqh: <http://example.org/aqhti/ontology#>
        SELECT ?id ?lat ?lon WHERE { ?s a aqh:MonitoringSite ; aqh:aqsSiteId ?id ;
                                        aqh:latitude ?lat ; aqh:longitude ?lon . }""")
    sites = {r["id"]: {"lat": float(r["lat"]), "lon": float(r["lon"]), "new": False} for r in rows}
    print(f"{len(sites)} sites with coordinates in GraphDB")
    email, key = os.environ.get("AQS_EMAIL"), os.environ.get("AQS_KEY")
    if email and key:
        added = 0
        for sid, m in aqs_monitors(email, key).items():
            if sid not in sites:
                sites[sid] = {**m, "new": True}
                added += 1
        print(f"{added} more sites from AQS monitors/byCounty")
    else:
        print("AQS_EMAIL/AQS_KEY not set: using GraphDB sites only")
    if not sites:
        sys.exit("no sites found; load the AirData TTL files first")

    # 2. Boundaries, and a check that their IDs mean the same areas as the EPHT IDs
    features = json.load(open(args.boundaries))["features"]
    labels = {r["code"]: r["label"] for r in gdb.select("""
        PREFIX aqh: <http://example.org/aqhti/ontology#>
        PREFIX rdfs: <http://www.w3.org/2000/01/rdf-schema#>
        SELECT ?code ?label WHERE { ?c a aqh:CommunityHealthAnalysisArea ;
                                       aqh:areaCode ?code ; rdfs:label ?label . }""")}
    chaas, mismatches = [], []
    for f in features:
        p = f["properties"]
        cid = str(p.get("CHAA_ID") or p.get("CHAAID") or p.get("GEOGID"))
        name = p.get("CHAA") or p.get("NAME") or p.get("PCA") or ""
        county = p.get("County") or ""
        if labels and not names_agree(name, labels.get(cid, "")):
            mismatches.append((cid, name, labels.get(cid, "(no EPHT area with this ID)")))
        chaas.append({"id": cid, "name": name, "county": county, "polys": rings_of(f["geometry"])})
    if labels and mismatches:
        print(f"\n{len(mismatches)} of {len(chaas)} boundary areas don't match the EPHT area with the same ID:")
        for cid, name, label in mismatches[:12]:
            print(f"  ID {cid:>4}: boundary '{name}'  vs  EPHT '{label}'")
        if len(mismatches) > 12:
            print(f"  ... and {len(mismatches) - 12} more")
        if not args.force:
            sys.exit("\nStopped: links from these boundaries would attach sites to the wrong health areas.\n"
                     "Use a boundary file numbered like the EPHT data, or --force to write anyway.")
        print("--force given: writing anyway\n")

    # 3. Point-in-polygon and nearest site
    out = ["@base <http://example.org/aqhti/resource/> .",
           "@prefix aqh: <http://example.org/aqhti/ontology#> .",
           "@prefix geo: <http://www.opengis.net/ont/geosparql#> .",
           "@prefix xsd: <http://www.w3.org/2001/XMLSchema#> .",
           f"# Generated by tools/build_chaa_links.py on {dt.datetime.now():%Y-%m-%d %H:%M}",
           f"# Boundaries: {os.path.basename(args.boundaries)}", ""]
    placed = 0
    for sid in sorted(sites):
        s = sites[sid]
        if s.get("new"):
            out += [f"<site/{sid}> a aqh:MonitoringSite ;", f"  aqh:aqsSiteId {ttl_str(sid)} ;",
                    f"  aqh:siteName {ttl_str(s['name'])} ;",
                    f"  aqh:latitude {s['lat']} ; aqh:longitude {s['lon']} ;",
                    f"  aqh:locatedIn <{MARICOPA_COUNTY}> ;",
                    f"  aqh:fromSource aqh:EPA_AirData .", ""]
        hits = [c for c in chaas if contains(c["polys"], s["lon"], s["lat"])]
        for c in hits:
            out.append(f"<site/{sid}> aqh:locatedIn <chaa/{c['id']}> .")
            placed += 1
        if not hits:
            out.append(f"# site {sid} is not inside any boundary in the file")
    out.append("")

    maricopa = [c for c in chaas if c["county"].strip().lower() == "maricopa"]
    covered = 0
    for c in maricopa:
        out.append(f"<chaa/{c['id']}> aqh:locatedIn <{MARICOPA_COUNTY}> .")
        cx, cy = centroid(c["polys"])
        sid, d = min(((sid, km(cx, cy, s["lon"], s["lat"])) for sid, s in sites.items()), key=lambda t: t[1])
        if d <= args.max_km:
            out.append(f"<chaa/{c['id']}> aqh:nearestSite <site/{sid}> ; "
                       f"aqh:nearestSiteDistanceKm \"{d:.1f}\"^^xsd:decimal .")
            covered += 1
        else:
            out.append(f"# chaa {c['id']} ({c['name']}): nearest site {sid} is {d:.0f} km away, over --max-km")
    turtle = "\n".join(out) + "\n"

    os.makedirs(os.path.dirname(args.out), exist_ok=True)
    with open(args.out, "w") as fh:
        fh.write(turtle)
    print(f"{placed} site-to-CHAA links; {len(maricopa)} Maricopa CHAAs, "
          f"{covered} with a site within {args.max_km:g} km")
    print(f"Wrote {os.path.relpath(args.out, ROOT)}")

    if args.load:
        gdb.put_graph(GRAPH, turtle)
        print(f"Loaded into <{GRAPH}> in {args.repo}")


if __name__ == "__main__":
    main()
