"""
Download Arizona Community Health Analysis Area (CHAA) boundaries as GeoJSON for the AQHTI dashboard.

    python3 get_chaa_boundaries.py                      # writes chaa_boundaries.geojson
    python3 get_chaa_boundaries.py --maricopa-only      # only the 51 Maricopa health areas (smaller file)
    python3 get_chaa_boundaries.py --url "<ArcGIS layer URL>"   # use a different CHAA layer

Uses only Python's standard library. Put the output next to aqhti-dashboard.html
(and serve_dashboard.py), or in site/ on the EC2 server; the page loads it automatically.
"""
import argparse
import json
import sys
import urllib.parse
import urllib.request

# ADHS EPHT layer of the 126 health areas, numbered by the same GeogID as the EPHT data
# (fields: GeogID, PCA_ID, NAME, PCA, County). 29 = North Gateway/Rio Vista, 34 = Camelback East.
DEFAULT_LAYER = "https://gis.azdhs.gov/arcgis/rest/services/EPHT/PCAsEPHT/MapServer/0"
# Do NOT use the medical-marijuana CHAA layer (MMCHAAs/FeatureServer/1): it numbers areas
# differently (its 29 is Prescott Valley), so its IDs don't match the EPHT data.
# Older copy (now offline): https://maps2.tucsonaz.gov/arcgis/rest/services/Geocortex/geoctxPermits/MapServer/13
MARICOPA = {str(i) for i in [*range(29, 70), 71, 72, *range(74, 82)]}
ID_FIELDS = ("CHAA_ID", "CHAAID", "GEOGID")


def get_json(url, params):
    full = url + "?" + urllib.parse.urlencode(params)
    req = urllib.request.Request(full, headers={"User-Agent": "aqhti-dashboard/1.0"})
    with urllib.request.urlopen(req, timeout=60) as r:
        return json.load(r)


def download(layer, simplify):
    """Fetch every feature, following ArcGIS paging if the server caps results per request."""
    features, offset = [], 0
    while True:
        params = {"where": "1=1", "outFields": "*", "outSR": 4326, "f": "geojson",
                  "resultOffset": offset, "resultRecordCount": 1000, "geometryPrecision": 5}
        if simplify:
            params["maxAllowableOffset"] = simplify      # degrees; 0.0005 is about 50 m
        page = get_json(layer.rstrip("/") + "/query", params)
        if "error" in page:
            raise SystemExit(f"Server error: {page['error']}")
        batch = page.get("features", [])
        features += batch
        more = page.get("exceededTransferLimit") or page.get("properties", {}).get("exceededTransferLimit")
        if not batch or not more:
            return features
        offset += len(batch)


def chaa_id(props):
    key = next((k for k in props if k.upper() in ID_FIELDS), None)
    return None if key is None else str(props[key]).split(".")[0]


def main():
    ap = argparse.ArgumentParser()
    ap.add_argument("--url", default=DEFAULT_LAYER, help="ArcGIS MapServer/FeatureServer layer URL")
    ap.add_argument("--out", default="chaa_boundaries.geojson")
    ap.add_argument("--maricopa-only", action="store_true")
    ap.add_argument("--simplify", type=float, default=0.0005, help="geometry tolerance in degrees (0 = full detail)")
    a = ap.parse_args()

    print(f"Downloading CHAA boundaries from {a.url} …")
    try:
        feats = download(a.url, a.simplify or None)
    except Exception as e:  # network / HTTP problems
        sys.exit(f"Download failed: {e}")

    keep = []
    for f in feats:
        cid = chaa_id(f.get("properties") or {})
        if cid is None or not f.get("geometry"):
            continue
        props = f["properties"]
        props["CHAA_ID"] = cid                            # the field name the dashboard looks for
        props.setdefault("CHAA", props.get("NAME") or props.get("PCA") or "")
        if a.maricopa_only and cid not in MARICOPA:
            continue
        keep.append(f)
    if not keep:
        sys.exit("No usable features (no CHAA_ID field or no geometry). Check the layer URL.")

    found = {chaa_id(f["properties"]) for f in keep}
    with open(a.out, "w") as fh:
        json.dump({"type": "FeatureCollection", "features": keep}, fh, separators=(",", ":"))
    print(f"Wrote {a.out}: {len(keep)} health areas "
          f"({len(found & MARICOPA)} of 51 Maricopa areas present).")
    missing = sorted(MARICOPA - found, key=int)
    if missing:
        print("Maricopa CHAA IDs not in this layer:", ", ".join(missing))
    names = sorted((f["properties"].get("CHAA") or f["properties"].get("NAME") or "", chaa_id(f["properties"]))
                   for f in keep if chaa_id(f["properties"]) in {"34", "36", "65", "71"})
    if names:
        print("Spot-check (should be Camelback East, Maryvale, Mesa North, Tempe North):",
              "; ".join(f"{i}={n}" for n, i in sorted(names, key=lambda x: int(x[1]))))


if __name__ == "__main__":
    main()
