#!/usr/bin/env python3
"""Load EPA AQS daily data for Maricopa County into GraphDB, one named graph per pollutant per month.

    # one-off backfill of whole years (fetched by sample date)
    python3 tools/incremental_load.py --backfill 2015-2019

    # regular run: only rows AQS changed since the last run (watermark in GraphDB)
    python3 tools/incremental_load.py

    # options
    --params 44201,81102,42602,42401,88101   pollutants (default: ozone, PM10, NO2, SO2, PM2.5)
    --save-dir data/aqs                also write each month's Turtle there
    --no-derive                        skip rebuilding CHAA links and CHAA AQI afterwards
    --fresh                            skip looking for older copies to delete (empty repository)
    --dry-run                          fetch and convert, but change nothing in GraphDB

Environment: AQS_EMAIL, AQS_KEY (EPA AQS API) and GDB_USER, GDB_PASSWORD (a GraphDB user
with write access to the repository, e.g. aqhti-loader).

Graphs:
  http://example.org/aqhti/graph/aqs/{param}/{YYYY-MM}   observations, replaced with PUT
  http://example.org/aqhti/graph/aqs/sites               sites and monitors new to the graph
  http://example.org/aqhti/graph/meta                    aqh:AQSLoad aqh:lastChangeDate (watermark)
Before a month graph is written, copies of the same observations in any other graph (such as
the original per-file graphs) are deleted, so values never appear twice.

Afterwards it runs tools/build_chaa_links.py --load (when new sites arrived) and
tools/build_chaa_aqi.py for every year it touched. Standard library only.
"""
import argparse
import datetime as dt
import gzip
import json
import os
import re
import subprocess
import sys
import time
import urllib.error
import urllib.parse
import urllib.request
from collections import defaultdict

HERE = os.path.dirname(os.path.abspath(__file__))
ROOT = os.path.dirname(HERE)
RES = "http://example.org/aqhti/resource/"
GRAPH = "http://example.org/aqhti/graph/"
META = f"{GRAPH}meta"
SITES_GRAPH = f"{GRAPH}aqs/sites"
AQS = "https://aqs.epa.gov/data/api/dailyData/byCounty"
STATE, COUNTY = "04", "013"
DEFAULT_PARAMS = "44201,81102,42602,42401,88101"
FIRST_YEAR = 2015
AQS_PAUSE = 6          # seconds between AQS requests (EPA asks for a pause between calls)

POLLUTANT = {"44201": "Ozone", "81102": "PM10", "42602": "NO2", "42401": "SO2",
             "88101": "PM2_5", "42101": "CO"}
# Sample durations kept per pollutant: the same ones as the AirData files already loaded.
DURATIONS = {"44201": {"8-HR RUN AVG BEGIN HOUR"},
             "81102": {"24-HR BLK AVG"},
             "42602": {"1 HOUR"},
             "42401": {"1 HOUR", "3-HR BLK AVG"},
             "88101": {"24 HOUR", "24-HR BLK AVG"}}
STANDARDS = {"PM10 24-hour 2006": "PM10_24hr_2006", "Ozone 8-hour 2015": "Ozone_8hr_2015",
             "NO2 1-hour 2010": "NO2_1hr_2010", "SO2 1-hour 2010": "SO2_1hr_2010",
             "SO2 3-hour 1971": "SO2_3hr_1971",
             "PM25 24-hour 2012": "PM25_24hr_2012", "PM25 24-hour 2024": "PM25_24hr_2024"}
# PM2.5 rows come once per standard (e.g. 2012 and 2024) with different AQI values; keep only
# the newest 24-hour standard for each monitor and day, and drop the annual-standard rows.
PM25_24H = re.compile(r"^PM25 24-hour (\d{4})$")
UNITS = {"parts per million": "PPM", "parts per billion": "PPB"}
CBSA_SLUG = {"38060": "Phoenix-Mesa-Scottsdale-AZ"}   # keep the IRI the graph already uses
EVENT_RANK = {"None": 0, "Included": 1, "Excluded": 2}

PREFIXES = """@base <http://example.org/aqhti/resource/> .
@prefix aqh: <http://example.org/aqhti/ontology#> .
@prefix rdfs: <http://www.w3.org/2000/01/rdf-schema#> .
@prefix xsd: <http://www.w3.org/2001/XMLSchema#> .
@prefix sosa: <http://www.w3.org/ns/sosa/> .
@prefix geo: <http://www.opengis.net/ont/geosparql#> .
"""
SPARQL_PREFIXES = """PREFIX aqh: <http://example.org/aqhti/ontology#>
PREFIX sosa: <http://www.w3.org/ns/sosa/>
PREFIX xsd: <http://www.w3.org/2001/XMLSchema#>
"""


# ---------------------------------------------------------------- GraphDB

class GraphDB:
    def __init__(self, url, repo, dry_run=False):
        self.url, self.repo, self.dry_run, self.token = url.rstrip("/"), repo, dry_run, None
        user, pw = os.environ.get("GDB_USER"), os.environ.get("GDB_PASSWORD")
        if user:
            if not pw:
                sys.exit("GDB_USER is set but GDB_PASSWORD isn't")
            req = urllib.request.Request(f"{self.url}/rest/login", method="POST",
                                         data=json.dumps({"username": user, "password": pw}).encode(),
                                         headers={"Content-Type": "application/json"})
            self.token = self._open(req).headers.get("Authorization")
            if not self.token:
                sys.exit(f"GraphDB login as {user} returned no token")

    def _open(self, req, timeout=900):
        if self.token:
            req.add_header("Authorization", self.token)
        try:
            return urllib.request.urlopen(req, timeout=timeout)
        except urllib.error.HTTPError as e:
            hint = " (set GDB_USER and GDB_PASSWORD)" if e.code == 401 else ""
            sys.exit(f"GraphDB {req.get_method()} failed: HTTP {e.code}{hint}\n"
                     f"{e.read()[:600].decode(errors='replace')}")
        except urllib.error.URLError as e:
            sys.exit(f"GraphDB isn't answering at {self.url}: {e.reason}")

    def select(self, query):
        req = urllib.request.Request(f"{self.url}/repositories/{self.repo}",
                                     data=urllib.parse.urlencode({"query": SPARQL_PREFIXES + query}).encode(),
                                     headers={"Accept": "application/sparql-results+json",
                                              "Content-Type": "application/x-www-form-urlencoded"})
        with self._open(req) as r:
            rows = json.loads(r.read())["results"]["bindings"]
        return [{k: v["value"] for k, v in row.items()} for row in rows]

    def update(self, update):
        if self.dry_run:
            return
        req = urllib.request.Request(f"{self.url}/repositories/{self.repo}/statements",
                                     data=urllib.parse.urlencode({"update": SPARQL_PREFIXES + update}).encode(),
                                     headers={"Content-Type": "application/x-www-form-urlencoded"})
        self._open(req).close()

    def write_graph(self, graph, turtle, replace=True):
        if self.dry_run:
            return
        ctx = urllib.parse.quote(f"<{graph}>", safe="")
        req = urllib.request.Request(f"{self.url}/repositories/{self.repo}/statements?context={ctx}",
                                     data=turtle.encode(), method="PUT" if replace else "POST",
                                     headers={"Content-Type": "text/turtle"})
        self._open(req).close()


# ---------------------------------------------------------------- AQS

CACHE_DIR = os.path.join(ROOT, "data", "aqs_cache")


def aqs_daily(param, bdate, edate, cbdate=None, cedate=None):
    """Rows from AQS dailyData/byCounty. Whole-year responses for years already over are kept in
    data/aqs_cache/, so a rerun doesn't fetch them again (delete the folder to force a refetch)."""
    cache = None
    if not cbdate and edate[:4] < str(dt.date.today().year):
        cache = os.path.join(CACHE_DIR, f"{param}_{bdate}_{edate}.json.gz")
        if os.path.exists(cache):
            with gzip.open(cache, "rt") as fh:
                return json.load(fh)
    rows = _aqs_daily(param, bdate, edate, cbdate, cedate)
    if cache:
        os.makedirs(CACHE_DIR, exist_ok=True)
        with gzip.open(cache, "wt") as fh:
            json.dump(rows, fh)
    return rows


def _aqs_daily(param, bdate, edate, cbdate=None, cedate=None):
    email, key = os.environ.get("AQS_EMAIL"), os.environ.get("AQS_KEY")
    if not (email and key):
        sys.exit("Set AQS_EMAIL and AQS_KEY")
    q = {"email": email, "key": key, "param": param, "state": STATE, "county": COUNTY,
         "bdate": bdate, "edate": edate}
    if cbdate:
        q.update(cbdate=cbdate, cedate=cedate)
    url = f"{AQS}?{urllib.parse.urlencode(q)}"
    for attempt in range(3):
        try:
            with urllib.request.urlopen(url, timeout=300) as r:
                body = json.loads(r.read())
            break
        except (urllib.error.URLError, TimeoutError) as e:
            if attempt == 2:
                sys.exit(f"AQS request failed for {param} {bdate}-{edate}: {e}")
            time.sleep(15 * (attempt + 1))
    time.sleep(AQS_PAUSE)
    header = (body.get("Header") or [{}])[0]
    status = header.get("status", "")
    if status == "Success":
        return body.get("Data") or []
    if "No data matched" in status:
        return []
    sys.exit(f"AQS error for {param} {bdate}-{edate}: {status} {header.get('error')}")


# ---------------------------------------------------------------- conversion

def esc(s):
    return '"' + str(s).replace("\\", "\\\\").replace('"', '\\"').replace("\n", " ") + '"'


def slug(s):
    return re.sub(r"[^A-Za-z0-9]+", "_", s).strip("_")


def site_id(r):
    return f"{r['state_code']}-{r['county_code']}-{r['site_number']}"


def keep(rows, param):
    """Allowed durations only, and ONE row per monitor/day/sample duration. AQS repeats a reading
    once per standard (ozone under 2008 and 2015, PM2.5 under 2012 and 2024) with different means
    and AQI values; the row for the newest standard is kept, so each observation has one value.
    PM2.5 annual-standard rows are dropped. Among equal standards, event type None beats
    Included beats Excluded."""
    allowed = DURATIONS.get(param)
    best = {}
    for r in rows:
        if allowed and r.get("sample_duration") not in allowed:
            continue
        std = r.get("pollutant_standard") or ""
        if param == "88101" and not PM25_24H.match(std):
            continue                                       # annual or unknown PM2.5 standard
        year = re.search(r"(\d{4})\s*$", std)
        k = (site_id(r), r["parameter_code"], str(r["poc"]), r["date_local"], r["sample_duration"])
        rank = (-int(year.group(1)) if year else 0, EVENT_RANK.get(r.get("event_type"), 3))
        if k not in best or rank < best[k][0]:
            best[k] = (rank, r)
    return [r for _, r in best.values()]


def obs_turtle(r):
    sid, p, poc = site_id(r), r["parameter_code"], str(r["poc"])
    mon = f"monitor/{sid}-{p}-{poc}"
    iri = f"obs/{sid}-{p}-{poc}-{r['date_local']}-{slug(r['sample_duration'])}"
    t = [f"<{iri}> a aqh:DailyPollutantObservation;",
         f"  sosa:madeBySensor <{mon}>;",
         f"  sosa:observedProperty aqh:{POLLUTANT[p]};",
         f"  sosa:hasFeatureOfInterest <site/{sid}>;",
         f"  aqh:observationDate \"{r['date_local']}\"^^xsd:date;",
         f"  aqh:sampleDuration {esc(r['sample_duration'])};"]
    std = STANDARDS.get(r.get("pollutant_standard") or "")
    if std:
        t.append(f"  aqh:underStandard aqh:{std};")
    for prop, key, kind in (("arithmeticMean", "arithmetic_mean", float),
                            ("firstMaxValue", "first_max_value", float),
                            ("firstMaxHour", "first_max_hour", int),
                            ("observationCount", "observation_count", int),
                            ("observationPercent", "observation_percent", float),
                            ("aqiValue", "aqi", int)):
        v = r.get(key)
        if v is not None and v != "":
            v = kind(v)
            t.append(f"  aqh:{prop} {v!r};" if kind is float else f"  aqh:{prop} {v};")
    units = (r.get("units_of_measure") or "").lower()
    unit = UNITS.get(units) or ("MicroGM-PER-M3" if units.startswith("micrograms") else None)
    if unit:
        t.append(f"  aqh:unitOfMeasure <http://qudt.org/vocab/unit/{unit}>;")
    if r.get("event_type"):
        t.append(f"  aqh:eventType {esc(r['event_type'])};")
    if r.get("date_of_last_change"):
        t.append(f"  aqh:dateOfLastChange \"{r['date_of_last_change']}\"^^xsd:date;")
    t.append("  aqh:fromSource aqh:EPA_AirData .")
    return "\n".join(t)


def site_turtle(r):
    sid = site_id(r)
    lat, lon = float(r["latitude"]), float(r["longitude"])
    cbsa = r.get("cbsa_code")
    cbsa_iri = f"cbsa/{CBSA_SLUG.get(cbsa) or slug(r.get('cbsa') or cbsa or 'unknown')}" if cbsa else None
    located = f"<county/{STATE}{COUNTY}>" + (f", <{cbsa_iri}>" if cbsa_iri else "")
    return "\n".join([
        f"<site/{sid}> a aqh:MonitoringSite;",
        f"  aqh:aqsSiteId {esc(sid)};",
        f"  aqh:siteName {esc(r.get('local_site_name') or sid)};",
        f"  aqh:address {esc(r.get('site_address') or '')};",
        f"  aqh:latitude {lat};", f"  aqh:longitude {lon};",
        f"  aqh:datum {esc(r.get('datum') or '')};",
        f"  aqh:locatedIn {located};",
        f"  geo:hasGeometry <site/{sid}/geom> .", "",
        f"<site/{sid}/geom> a geo:Geometry;",
        f"  geo:asWKT \"POINT({lon} {lat})\"^^geo:wktLiteral ."])


def monitor_turtle(r):
    sid, p, poc = site_id(r), r["parameter_code"], str(r["poc"])
    t = [f"<monitor/{sid}-{p}-{poc}> a aqh:Monitor;", f"  sosa:isHostedBy <site/{sid}>;",
         f"  aqh:measures aqh:{POLLUTANT[p]};", f"  aqh:poc {int(poc)};"]
    if r.get("method_code"):
        t.append(f"  aqh:methodCode {esc(r['method_code'])};")
    if r.get("method"):
        t.append(f"  aqh:methodName {esc(r['method'])};")
    t[-1] = t[-1][:-1] + " ."
    return "\n".join(t)


# ---------------------------------------------------------------- loading

def month_bounds(ym):
    y, m = map(int, ym.split("-"))
    start = dt.date(y, m, 1)
    end = dt.date(y + (m == 12), m % 12 + 1, 1)
    return start.isoformat(), end.isoformat()


def other_copies(gdb, param):
    """Graphs outside the aqs/{param}/ month graphs that hold this pollutant's observations, with
    the date range they cover: {graph: (first, last)}. One query per run instead of a search of
    every graph for every month."""
    rows = gdb.select(f"""SELECT ?g (MIN(STR(?d)) AS ?lo) (MAX(STR(?d)) AS ?hi) WHERE {{
  GRAPH ?g {{ ?o sosa:observedProperty aqh:{POLLUTANT[param]} ; aqh:observationDate ?d . }}
  FILTER(!STRSTARTS(STR(?g), "{GRAPH}aqs/{param}/"))
}} GROUP BY ?g""")
    return {r["g"]: (r["lo"][:10], r["hi"][:10]) for r in rows if "lo" in r}


def load_month(gdb, param, ym, rows, save_dir, copies):
    graph = f"{GRAPH}aqs/{param}/{ym}"
    start, end = month_bounds(ym)
    # remove copies of these observations held in other graphs (e.g. the original per-file graphs),
    # only in the graphs whose dates overlap this month
    for g, (lo, hi) in copies.items():
        if lo < end and hi >= start:
            gdb.update(f"""DELETE {{ GRAPH <{g}> {{ ?o ?pp ?v }} }}
WHERE {{
  GRAPH <{g}> {{ ?o sosa:observedProperty aqh:{POLLUTANT[param]} ; aqh:observationDate ?d ; ?pp ?v . }}
  FILTER(?d >= "{start}"^^xsd:date && ?d < "{end}"^^xsd:date)
}}""")
    turtle = PREFIXES + "\n" + "\n\n".join(obs_turtle(r) for r in rows) + "\n"
    gdb.write_graph(graph, turtle)
    if save_dir:
        path = os.path.join(save_dir, param, f"{ym}.ttl")
        os.makedirs(os.path.dirname(path), exist_ok=True)
        with open(path, "w") as fh:
            fh.write(turtle)


def add_new_sites_and_monitors(gdb, rows):
    """Site and monitor triples only for those the graph doesn't have yet (never overwrite)."""
    have_sites = {r["id"] for r in gdb.select("SELECT ?id WHERE { ?s a aqh:MonitoringSite ; aqh:aqsSiteId ?id }")}
    have_mons = {r["m"] for r in gdb.select("SELECT ?m WHERE { ?m a aqh:Monitor }")}
    sites, mons = {}, {}
    for r in rows:
        sid = site_id(r)
        if sid not in have_sites and r.get("latitude") is not None:
            sites.setdefault(sid, r)
        miri = f"{RES}monitor/{sid}-{r['parameter_code']}-{r['poc']}"
        if miri not in have_mons:
            mons.setdefault(miri, r)
    if sites or mons:
        turtle = PREFIXES + "\n" + "\n\n".join([site_turtle(r) for r in sites.values()] +
                                              [monitor_turtle(r) for r in mons.values()]) + "\n"
        gdb.write_graph(SITES_GRAPH, turtle, replace=False)
    return sorted(sites), len(mons)


def watermark(gdb):
    r = gdb.select(f"SELECT ?d WHERE {{ GRAPH <{META}> {{ aqh:AQSLoad aqh:lastChangeDate ?d }} }}")
    return max((x["d"] for x in r), default=None)


def set_watermark(gdb, day):
    gdb.update(f"""DELETE WHERE {{ GRAPH <{META}> {{ aqh:AQSLoad aqh:lastChangeDate ?d }} }} ;
INSERT DATA {{ GRAPH <{META}> {{ aqh:AQSLoad aqh:lastChangeDate "{day}"^^xsd:date }} }}""")


def run_tool(script, *args):
    print(f"\n$ python3 tools/{script} {' '.join(args)}")
    r = subprocess.run([sys.executable, os.path.join(HERE, script), *args], cwd=ROOT)
    if r.returncode:
        sys.exit(f"tools/{script} failed (exit {r.returncode})")


def main():
    ap = argparse.ArgumentParser(description=__doc__, formatter_class=argparse.RawDescriptionHelpFormatter)
    ap.add_argument("--backfill", metavar="YEARS", help="load whole years by sample date, e.g. 2015-2019")
    ap.add_argument("--params", default=DEFAULT_PARAMS)
    ap.add_argument("--from-year", type=int, default=FIRST_YEAR,
                    help=f"first sample year an incremental run checks for changes (default {FIRST_YEAR})")
    ap.add_argument("--graphdb", default=os.environ.get("GRAPHDB_URL", "http://127.0.0.1:7200"))
    ap.add_argument("--repo", default=os.environ.get("REPO", "AQHTI"))
    ap.add_argument("--save-dir", help="also write each month's Turtle under this folder")
    ap.add_argument("--no-derive", action="store_true", help="don't rebuild CHAA links / CHAA AQI")
    ap.add_argument("--dry-run", action="store_true", help="fetch and convert only; change nothing")
    ap.add_argument("--fresh", action="store_true",
                    help="the repository holds no other copy of these observations (e.g. right after "
                         "clearing it): skip looking for copies to delete")
    args = ap.parse_args()

    params = [p.strip() for p in args.params.split(",") if p.strip()]
    unknown = [p for p in params if p not in POLLUTANT]
    if unknown:
        sys.exit(f"Unknown parameter code(s): {', '.join(unknown)}")
    gdb = GraphDB(args.graphdb, args.repo, args.dry_run)
    today = dt.date.today()

    # 1. Decide what to fetch: {(param, year): rows by sample date for the whole year}
    #    and which months of each to write.
    if args.backfill:
        a, _, b = args.backfill.partition("-")
        years = range(int(a), int(b or a) + 1)
        todo = {(p, y): None for p in params for y in years}     # None = every month with data
        mark = watermark(gdb)
    else:
        mark = watermark(gdb)
        if not mark:
            sys.exit("No watermark in GraphDB yet. Run a --backfill first (it sets one).")
        since = mark.replace("-", "")
        print(f"Looking for rows changed since {mark} ...")
        todo = {}
        for p in params:
            for y in range(args.from_year, today.year + 1):
                changed = aqs_daily(p, f"{y}0101", f"{y}1231", since, today.strftime("%Y%m%d"))
                months = {r["date_local"][:7] for r in keep(changed, p)}
                if months:
                    todo[(p, y)] = months
                    print(f"  {POLLUTANT[p]} {y}: {len(months)} month(s) changed")
        if not todo:
            print("Nothing changed.")
            if not args.dry_run:
                set_watermark(gdb, today.isoformat())
            return

    # 2. Fetch each (param, year) by sample date and write the months
    touched_years, all_rows = set(), []
    copies = {}
    for (p, y), months in sorted(todo.items()):
        if p not in copies:
            copies[p] = {} if args.fresh else other_copies(gdb, p)
            if copies[p]:
                print(f"{POLLUTANT[p]} also stored in: " + ", ".join(
                    f"{g.rsplit('/', 1)[-1]} ({lo}..{hi})" for g, (lo, hi) in copies[p].items()))
        t0 = time.time()
        print(f"{POLLUTANT[p]} {y}: fetching from AQS ...", end=" ", flush=True)
        end = min(dt.date(y, 12, 31), today)
        rows = keep(aqs_daily(p, f"{y}0101", end.strftime("%Y%m%d")), p)
        print(f"{len(rows)} observations", flush=True)
        all_rows += rows
        by_month = defaultdict(list)
        for r in rows:
            by_month[r["date_local"][:7]].append(r)
        write = sorted(by_month) if months is None else sorted(m for m in months if m in by_month)
        for i, ym in enumerate(write, 1):
            print(f"\r  writing {ym}  ({i}/{len(write)})", end="", flush=True)
            load_month(gdb, p, ym, by_month[ym], args.save_dir, copies[p])
        if write:
            touched_years.add(y)
        print(f"\r  {len(write)} month graph(s) written in {time.time() - t0:.0f} s" + " " * 10, flush=True)

    new_sites, new_mons = add_new_sites_and_monitors(gdb, all_rows) if all_rows else ([], 0)
    if new_sites or new_mons:
        print(f"Added {len(new_sites)} new site(s) and {new_mons} new monitor(s)"
              + (f": {', '.join(new_sites)}" if new_sites else ""))

    if args.dry_run:
        print("\nDry run: nothing was written to GraphDB.")
        return
    if not args.backfill or not mark:
        set_watermark(gdb, today.isoformat())
        print(f"Watermark set to {today.isoformat()}")

    # 3. Rebuild what depends on the observations
    if touched_years and not args.no_derive:
        if new_sites:
            run_tool("build_chaa_links.py", "--load")
        ys = sorted(touched_years)
        run_tool("build_chaa_aqi.py", "--years", f"{ys[0]}-{ys[-1]}")


if __name__ == "__main__":
    main()
