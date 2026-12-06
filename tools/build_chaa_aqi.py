#!/usr/bin/env python3
"""Derive a daily AQI and a monthly air-quality summary for each Maricopa CHAA in GraphDB.

    GDB_USER=aqhti-loader GDB_PASSWORD=... python3 tools/build_chaa_aqi.py            # every year in the data
    GDB_USER=aqhti-loader GDB_PASSWORD=... python3 tools/build_chaa_aqi.py --years 2024-2025
    python3 tools/build_chaa_aqi.py --dry-run          # print the SPARQL updates, change nothing

Run it after tools/build_chaa_links.py (it needs the site -> CHAA links and aqh:nearestSite).

For each year it replaces two named graphs (so re-running never duplicates anything):
  http://example.org/aqhti/graph/derived/chaa-daily-aqi/{year}
      aqh:DailyAQIRecord per CHAA per day, IRI <chaa-aqi/{GeogID}-{date}>
      value = the highest pollutant AQI among the monitors inside the CHAA that day (EPA's rule).
      CHAAs with no reporting monitor inside use their aqh:nearestSite instead and are
      flagged aqh:basedOnNearestSite true.
  http://example.org/aqhti/graph/derived/chaa-monthly/{year}
      aqh:MonthlyAirQualitySummary per CHAA per month, IRI <chaa-month/{GeogID}-{YYYY-MM}>,
      with meanAQI, maxAQI, unhealthyDayCount (category rank >= 3), dayCount and
      aqh:reportingPeriod (xsd:gYearMonth), the same key the EPHT health records use.

Note: years without PM2.5 observations (load them with tools/incremental_load.py) can sit
below EPA's CBSA daily AQI on days when PM2.5 was the defining pollutant.
Standard library only.
"""
import argparse
import json
import os
import sys
import urllib.error
import urllib.parse
import urllib.request

RES = "http://example.org/aqhti/resource/"
GRAPH_BASE = "http://example.org/aqhti/graph/derived/"
COUNTY = f"<{RES}county/04013>"

PREFIXES = """PREFIX aqh:  <http://example.org/aqhti/ontology#>
PREFIX sosa: <http://www.w3.org/ns/sosa/>
PREFIX xsd:  <http://www.w3.org/2001/XMLSchema#>
"""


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
            self.token = self._open(req).headers.get("Authorization")
            if not self.token:
                sys.exit(f"GraphDB login as {user} returned no token")

    def _open(self, req, timeout=900):
        if self.token:
            req.add_header("Authorization", self.token)
        try:
            return urllib.request.urlopen(req, timeout=timeout)
        except urllib.error.HTTPError as e:
            hint = " (security is on: set GDB_USER and GDB_PASSWORD)" if e.code == 401 else ""
            sys.exit(f"GraphDB request failed: HTTP {e.code}{hint}\n{e.read()[:600].decode(errors='replace')}")
        except urllib.error.URLError as e:
            sys.exit(f"GraphDB isn't answering at {self.url}: {e.reason}")

    def select(self, query):
        req = urllib.request.Request(f"{self.url}/repositories/{self.repo}",
                                     data=urllib.parse.urlencode({"query": PREFIXES + query}).encode(),
                                     headers={"Accept": "application/sparql-results+json",
                                              "Content-Type": "application/x-www-form-urlencoded"})
        with self._open(req) as r:
            rows = json.loads(r.read())["results"]["bindings"]
        return [{k: v["value"] for k, v in row.items()} for row in rows]

    def update(self, update):
        req = urllib.request.Request(f"{self.url}/repositories/{self.repo}/statements",
                                     data=urllib.parse.urlencode({"update": update}).encode(),
                                     headers={"Content-Type": "application/x-www-form-urlencoded"})
        with self._open(req):
            pass


def lit(s):
    return '"' + s.replace("\\", "\\\\").replace('"', '\\"') + '"'


def category_join(aqi_var):
    return f"""
  ?cat a aqh:AQICategory ; aqh:aqiLowerBound ?lo .
  OPTIONAL {{ ?cat aqh:aqiUpperBound ?hi }}
  FILTER({aqi_var} >= ?lo && (!BOUND(?hi) || {aqi_var} <= ?hi))"""


def year_update(year, monitored, fallback):
    """One SPARQL update (several operations) that rebuilds both graphs for one year."""
    gd = f"<{GRAPH_BASE}chaa-daily-aqi/{year}>"
    gm = f"<{GRAPH_BASE}chaa-monthly/{year}>"
    date_filter = (f'FILTER(?date >= "{year}-01-01"^^xsd:date && '
                   f'?date < "{year + 1}-01-01"^^xsd:date)')
    rec_iri = f'BIND(IRI(CONCAT("{RES}chaa-aqi/", ?code, "-", STR(?date))) AS ?rec)'
    ops = [f"DROP SILENT GRAPH {gd}", f"DROP SILENT GRAPH {gm}"]

    if monitored:
        values = " ".join(lit(c) for c in sorted(monitored, key=int))
        ops.append(f"""INSERT {{ GRAPH {gd} {{
    ?rec a aqh:DailyAQIRecord ; aqh:forArea ?chaa ; aqh:observationDate ?date ;
         aqh:aqiValue ?aqi ; aqh:hasAQICategory ?cat ; aqh:numberOfSitesReporting ?n ;
         aqh:basedOnNearestSite false ; aqh:fromSource aqh:EPA_AirData . }} }}
WHERE {{
  {{ SELECT ?chaa ?code ?date (MAX(?v) AS ?aqi) (COUNT(DISTINCT ?site) AS ?n) WHERE {{
      VALUES ?code {{ {values} }}
      ?chaa a aqh:CommunityHealthAnalysisArea ; aqh:areaCode ?code .
      ?site a aqh:MonitoringSite ; aqh:locatedIn ?chaa .
      ?obs a aqh:DailyPollutantObservation ; sosa:hasFeatureOfInterest ?site ;
           aqh:observationDate ?date ; aqh:aqiValue ?v .
      {date_filter}
  }} GROUP BY ?chaa ?code ?date }}{category_join("?aqi")}
  {rec_iri}
}}""")

    if fallback:
        values = " ".join(f"({lit(c)} <{site}>)" for c, site in sorted(fallback.items(), key=lambda t: int(t[0])))
        ops.append(f"""INSERT {{ GRAPH {gd} {{
    ?rec a aqh:DailyAQIRecord ; aqh:forArea ?chaa ; aqh:observationDate ?date ;
         aqh:aqiValue ?aqi ; aqh:hasAQICategory ?cat ; aqh:numberOfSitesReporting 1 ;
         aqh:definingSite ?site ; aqh:basedOnNearestSite true ; aqh:fromSource aqh:EPA_AirData . }} }}
WHERE {{
  {{ SELECT ?chaa ?code ?site ?date (MAX(?v) AS ?aqi) WHERE {{
      VALUES (?code ?site) {{ {values} }}
      ?chaa a aqh:CommunityHealthAnalysisArea ; aqh:areaCode ?code .
      ?obs a aqh:DailyPollutantObservation ; sosa:hasFeatureOfInterest ?site ;
           aqh:observationDate ?date ; aqh:aqiValue ?v .
      {date_filter}
  }} GROUP BY ?chaa ?code ?site ?date }}{category_join("?aqi")}
  {rec_iri}
}}""")

    ops.append(f"""INSERT {{ GRAPH {gm} {{
    ?sum a aqh:MonthlyAirQualitySummary ; aqh:forArea ?chaa ; aqh:reportingPeriod ?period ;
         aqh:meanAQI ?mean ; aqh:maxAQI ?max ; aqh:unhealthyDayCount ?bad ; aqh:dayCount ?days ;
         aqh:basedOnNearestSite ?nb ; aqh:fromSource aqh:EPA_AirData . }} }}
WHERE {{
  {{ SELECT ?chaa ?code ?ym ?nb (AVG(?a) AS ?mean0) (MAX(?a) AS ?max)
           (SUM(IF(?rank >= 3, 1, 0)) AS ?bad) (COUNT(?rec) AS ?days) WHERE {{
      GRAPH {gd} {{ ?rec aqh:forArea ?chaa ; aqh:observationDate ?date ; aqh:aqiValue ?a ;
                       aqh:hasAQICategory ?cat ; aqh:basedOnNearestSite ?nb . }}
      ?cat aqh:severityRank ?rank .
      ?chaa aqh:areaCode ?code .
      BIND(SUBSTR(STR(?date), 1, 7) AS ?ym)
  }} GROUP BY ?chaa ?code ?ym ?nb }}
  BIND(STRDT(?ym, xsd:gYearMonth) AS ?period)
  BIND(xsd:decimal(ROUND(?mean0 * 10) / 10) AS ?mean)
  BIND(IRI(CONCAT("{RES}chaa-month/", ?code, "-", ?ym)) AS ?sum)
}}""")

    ops.append(f"""INSERT {{ GRAPH {gm} {{ ?sum aqh:summarizes ?rec }} }}
WHERE {{
  GRAPH {gd} {{ ?rec aqh:forArea ?chaa ; aqh:observationDate ?date . }}
  ?chaa aqh:areaCode ?code .
  BIND(IRI(CONCAT("{RES}chaa-month/", ?code, "-", SUBSTR(STR(?date), 1, 7))) AS ?sum)
}}""")
    return PREFIXES + " ;\n\n".join(ops)


def parse_years(spec):
    a, _, b = spec.partition("-")
    return list(range(int(a), int(b or a) + 1))


def main():
    ap = argparse.ArgumentParser(description=__doc__, formatter_class=argparse.RawDescriptionHelpFormatter)
    ap.add_argument("--graphdb", default=os.environ.get("GRAPHDB_URL", "http://localhost:7200"))
    ap.add_argument("--repo", default=os.environ.get("REPO", "AQHTI"))
    ap.add_argument("--years", help="e.g. 2020-2025 or 2024 (default: every year with site observations)")
    ap.add_argument("--dry-run", action="store_true", help="print the updates instead of running them")
    args = ap.parse_args()

    gdb = GraphDB(args.graphdb, args.repo)

    # Which CHAAs have a reporting monitor inside, and which fall back to their nearest site
    monitored = {r["code"] for r in gdb.select(f"""
        SELECT DISTINCT ?code WHERE {{
          ?chaa a aqh:CommunityHealthAnalysisArea ; aqh:areaCode ?code ; aqh:locatedIn {COUNTY} .
          ?site a aqh:MonitoringSite ; aqh:locatedIn ?chaa .
          FILTER EXISTS {{ ?o a aqh:DailyPollutantObservation ; sosa:hasFeatureOfInterest ?site ; aqh:aqiValue ?v }}
        }}""")}
    nearest = {r["code"]: r["site"] for r in gdb.select(f"""
        SELECT ?code ?site WHERE {{
          ?chaa a aqh:CommunityHealthAnalysisArea ; aqh:areaCode ?code ; aqh:locatedIn {COUNTY} ;
                aqh:nearestSite ?site .
        }}""")}
    all_chaas = {r["code"] for r in gdb.select(f"""
        SELECT ?code WHERE {{ ?chaa a aqh:CommunityHealthAnalysisArea ; aqh:areaCode ?code ;
                                     aqh:locatedIn {COUNTY} . }}""")}
    if not all_chaas:
        sys.exit("No CHAAs are linked to Maricopa County: run tools/build_chaa_links.py --load first.")
    fallback = {c: s for c, s in nearest.items() if c not in monitored}
    none = sorted(all_chaas - monitored - set(fallback), key=int)
    print(f"{len(all_chaas)} Maricopa CHAAs: {len(monitored)} with a monitor inside, "
          f"{len(fallback)} using their nearest site, {len(none)} with neither")
    if none:
        print("  no air data for CHAA IDs:", ", ".join(none))

    if args.years:
        years = parse_years(args.years)
    else:
        r = gdb.select("""SELECT (MIN(?d) AS ?lo) (MAX(?d) AS ?hi) WHERE {
                            ?o a aqh:DailyPollutantObservation ; aqh:observationDate ?d }""")
        if not r or "lo" not in r[0]:
            sys.exit("No site observations found.")
        years = list(range(int(r[0]["lo"][:4]), int(r[0]["hi"][:4]) + 1))

    for year in years:
        upd = year_update(year, monitored, fallback)
        if args.dry_run:
            print(f"\n######## {year}\n{upd}")
            continue
        print(f"{year}: rebuilding ...", end=" ", flush=True)
        gdb.update(upd)
        c = gdb.select(f"""SELECT
            (COUNT(DISTINCT ?d) AS ?days) (COUNT(DISTINCT ?m) AS ?months) WHERE {{
              {{ GRAPH <{GRAPH_BASE}chaa-daily-aqi/{year}> {{ ?d a aqh:DailyAQIRecord }} }} UNION
              {{ GRAPH <{GRAPH_BASE}chaa-monthly/{year}> {{ ?m a aqh:MonthlyAirQualitySummary }} }} }}""")[0]
        print(f"{c['days']} daily records, {c['months']} monthly summaries")


if __name__ == "__main__":
    main()
