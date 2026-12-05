"""
Build the CHAA boundaries into the dashboard page, so the site needs no separate boundary file.

    python3 get_chaa_boundaries.py --maricopa-only     # 1. download (creates chaa_boundaries.geojson)
    python3 embed_boundaries.py                         # 2. build them into aqhti-dashboard.html

Options: --geo FILE (default chaa_boundaries.geojson), --page FILE (default aqhti-dashboard.html).
Keeps only the 51 Maricopa health areas and rounds coordinates to ~1 m to keep the page small.
Re-running replaces boundaries embedded earlier.
"""
import argparse
import json
import re

MARICOPA = {str(i) for i in [*range(29, 70), 71, 72, *range(74, 82)]}
MARKER = re.compile(r"const EMBEDDED_GEO = (?:/\*GEO_DATA\*/null|\{.*?\});(?=\s*// CHAA boundaries)", re.S)


def chaa_id(props):
    key = next((k for k in props if k.upper() in ("CHAA_ID", "CHAAID", "GEOGID")), None)
    return None if key is None else str(props[key]).split(".")[0]


def rounded(c):
    return [round(c[0], 5), round(c[1], 5)] if isinstance(c[0], (int, float)) else [rounded(x) for x in c]


def main():
    ap = argparse.ArgumentParser()
    ap.add_argument("--geo", default="chaa_boundaries.geojson")
    ap.add_argument("--page", default="aqhti-dashboard.html")
    a = ap.parse_args()

    gj = json.load(open(a.geo))
    feats = []
    for f in gj.get("features", []):
        cid = chaa_id(f.get("properties") or {})
        if cid in MARICOPA and f.get("geometry"):
            p = f["properties"]
            feats.append({"type": "Feature",
                          "properties": {"CHAA_ID": cid, "CHAA": p.get("CHAA") or p.get("NAME") or ""},
                          "geometry": {"type": f["geometry"]["type"], "coordinates": rounded(f["geometry"]["coordinates"])}})
    if not feats:
        raise SystemExit(f"No Maricopa health areas (CHAA_ID 29–81) found in {a.geo}.")

    page = open(a.page, encoding="utf-8").read()
    if not MARKER.search(page):
        raise SystemExit(f"{a.page} has no EMBEDDED_GEO slot. Use the latest aqhti-dashboard.html.")
    data = json.dumps({"type": "FeatureCollection", "features": feats}, separators=(",", ":"))
    page = MARKER.sub(lambda m: f"const EMBEDDED_GEO = {data};", page, count=1)
    open(a.page, "w", encoding="utf-8").write(page)
    print(f"Embedded {len(feats)} of 51 Maricopa health areas into {a.page} ({len(data) // 1024} KB).")
    missing = sorted(MARICOPA - {f['properties']['CHAA_ID'] for f in feats}, key=int)
    if missing:
        print("Not in the boundary file:", ", ".join(missing))


if __name__ == "__main__":
    main()
