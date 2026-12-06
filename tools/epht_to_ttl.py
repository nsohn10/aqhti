#!/usr/bin/env python3
"""Convert an Arizona EPHT asthma export (CSV) into AQHTI Turtle.

    python3 tools/epht_to_ttl.py data/raw/EPHT_asthma_ED_pca_2010-2020.csv data/ttl/EPHT_Asthma_Triple.ttl

Input columns (EPHT Explorer export): Name, Domain, Indicator, Year, GeogID, Month, Measure,
Value, ts, measureName, indicatorName, contentAreaName. GeogID "ALL" is the statewide benchmark.

Output uses the same IRIs as the original Ontotext Refine mapping (mappings/epht-asthma-mapping.json):
  <health/{Measure}-{GeogID}-{Year}-{Month}>  aqh:HealthOutcomeRecord
  <chaa/{GeogID}> (or <state/04> for ALL), <measure/{Measure}>, <indicator/{Indicator}>, <content/{Domain}>
Rows with an empty Value (suppressed by ADHS) are skipped. Standard library only.
"""
import csv
import sys


def esc(s):
    return '"' + str(s).replace("\\", "\\\\").replace('"', '\\"') + '"'


def main(src, dst):
    rows = list(csv.DictReader(open(src, newline="", encoding="utf-8-sig")))
    out = ["@base <http://example.org/aqhti/resource/> .",
           "@prefix aqh: <http://example.org/aqhti/ontology#> .",
           "@prefix rdfs: <http://www.w3.org/2000/01/rdf-schema#> .",
           "@prefix xsd: <http://www.w3.org/2001/XMLSchema#> .", ""]
    areas, measures, indicators, domains = {}, {}, {}, {}
    seen, skipped = set(), 0
    for r in rows:
        if r["Value"] in ("", None) or r["Month"].upper() == "ALL":
            skipped += 1
            continue
        geo, year, month, meas = r["GeogID"].strip(), int(r["Year"]), int(r["Month"]), r["Measure"].strip()
        key = (meas, geo, year, month)
        if key in seen:
            continue
        seen.add(key)
        area = "state/04" if geo.upper() == "ALL" else f"chaa/{geo}"
        areas.setdefault(area, (r["Name"].strip(), geo))
        measures.setdefault(meas, (r.get("measureName", ""), r["Indicator"].strip()))
        indicators.setdefault(r["Indicator"].strip(), (r.get("indicatorName", ""), r["Domain"].strip()))
        domains.setdefault(r["Domain"].strip(), r.get("contentAreaName", ""))
        ts = r.get("ts", "").strip()
        out += [f"<health/{meas}-{geo}-{year}-{month}> a aqh:HealthOutcomeRecord;",
                f"  aqh:forArea <{area}>;",
                f"  aqh:hasMeasure <measure/{meas}>;",
                f"  aqh:measureValue {float(r['Value'])};",
                f"  aqh:reportingYear \"{year}\"^^xsd:gYear;",
                f"  aqh:reportingMonth {month};",
                f"  aqh:reportingPeriod \"{year}-{month:02d}\"^^xsd:gYearMonth;"]
        if ts:
            out.append(f"  aqh:retrievedAt \"{ts}\"^^xsd:dateTime;")
        out += ["  aqh:fromSource aqh:AZ_EPHT .", ""]

    for area, (name, geo) in sorted(areas.items()):
        cls = "aqh:State" if area.startswith("state/") else "aqh:CommunityHealthAnalysisArea"
        out += [f"<{area}> a {cls};", f"  rdfs:label {esc(name)};", f"  aqh:areaCode {esc(geo)} .", ""]
    for m, (name, ind) in sorted(measures.items()):
        adj = "true" if "age-adjusted" in name.lower() else "false"
        per = "\n  aqh:ratePerPopulation 10000;" if "per 10,000" in name else ""
        out += [f"<measure/{m}> a aqh:HealthMeasure;", f"  rdfs:label {esc(name)};",
                f"  aqh:measureCode {esc(m)};", f"  aqh:measureOf <indicator/{ind}>;",
                f"  aqh:isAgeAdjusted {adj};{per}".rstrip(";") + " .", ""]
    for i, (name, dom) in sorted(indicators.items()):
        out += [f"<indicator/{i}> a aqh:HealthIndicator;", f"  rdfs:label {esc(name)};",
                f"  aqh:indicatorCode {esc(i)};", f"  aqh:inContentArea <content/{dom}> .", ""]
    for d, name in sorted(domains.items()):
        out += [f"<content/{d}> a aqh:ContentArea;", f"  rdfs:label {esc(name)};",
                f"  aqh:domainCode {esc(d)} .", ""]

    with open(dst, "w", encoding="utf-8") as fh:
        fh.write("\n".join(out))
    years = sorted({k[2] for k in seen})
    print(f"{len(seen)} records ({years[0]}-{years[-1]}), {len(areas)} areas; "
          f"{skipped} suppressed/annual rows skipped -> {dst}")


if __name__ == "__main__":
    if len(sys.argv) != 3:
        sys.exit(__doc__)
    main(sys.argv[1], sys.argv[2])
