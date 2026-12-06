# Data

- `raw/` holds the cleaned source files: five EPA CSVs and the combined EPHT CSV.
- `ttl/` holds the RDF exported from Ontotext Refine. `init_graphdb.sh` loads this folder.

To rebuild `ttl/` from `raw/`, follow step 0 in the main README.

## Sources

| File | Source | Filters |
|---|---|---|
| `Daily_AQI_Level_Maricopa.csv` | EPA AirData, Daily AQI by CBSA: https://www.epa.gov/outdoor-air-quality-data | Phoenix-Mesa-Scottsdale CBSA, 2020–2025 |
| `Daily_PM10_Level_Maricopa.csv`, `Daily_Ozone_…`, `Daily_NO2_…`, `Daily_SO2_…` | EPA AirData, Download Daily Data | Arizona, Maricopa County, all sites, 2020–2025 |
| `EPHT_asthma_ED_pca_2010-2020.csv` | Arizona EPHT Explorer: https://gis.azdhs.gov/ephtexplorer/ | Asthma, ED visits (indicator 90, measure 437), CHAA level, monthly, 2010–2020, every month pulled on 2026-12-05 |

## Snapshot in `data/snapshot/`

The complete repository as it stands, written by `tools/export_snapshot.py` and loaded by `tools/load_snapshot.py`:

- `manifest.tsv`: one line per named graph (file, graph IRI, statement count), in load order: ontology first, derived graphs last.
- About six gzipped N-Quads files, each holding many graphs (N-Quads names the graph on every line): `ontology.nq.gz`; `core.nq.gz` (the files from `ttl/`, the CHAA links, sites added by the AQS loader and its watermark); `aqs.nq.gz` (every monthly pollutant graph); `derived-chaa-daily-aqi.nq.gz` and `derived-chaa-monthly.nq.gz`; and `default.nt.gz` if anything sits outside a named graph. The file count stays the same as months are added.
- Only explicit statements are exported; GraphDB recomputes the inferred ones on load.

This is what a fresh clone should load. The folders below are the sources it was built from.

## Turtle files in `data/ttl/`

| File | Made from |
|---|---|
| `AQI_Levels_Triple.ttl` | `raw/Daily_AQI_Level_Maricopa.csv` (EPA daily AQI for the Phoenix CBSA), via `mappings/daily-aqi-mapping.json` |
| `PM10_Levels_Triple.ttl`, `Ozone_…`, `NO2_…`, `SO2_…` | The matching `raw/Daily_<pollutant>_Level_Maricopa.csv`, via `mappings/daily-pollutant-mapping.json` |
| `EPHT_Asthma_Triple.ttl` | `raw/EPHT_asthma_ED_pca_2010-2020.csv` (asthma ED visits, age-adjusted rate per 10,000, every CHAA and month 2010–2020, pulled from the EPHT Explorer on 2026-12-05), via `tools/epht_to_ttl.py`. It replaces an earlier export that was cut off at 1,000 records per year. |
| `chaa_links.ttl` | Written by `tools/build_chaa_links.py`: site → CHAA links and each CHAA's nearest site |

Each file is named for what it holds (renamed 2026-12-05; before that the five air-quality files carried each other's names).
Air-quality data loaded through the AQS API by `tools/incremental_load.py` goes into monthly graphs instead of these files; with `--save-dir data/aqs` it also keeps a Turtle copy per pollutant and month under `data/aqs/`.

The script loads every `.ttl` in the folder, so the names only need to be unique.

The ZIP-code extension (`mappings/refine-zip-mappings.rq`) needs a CHAA-to-ZIP crosswalk CSV, which isn't included here.

Together the Turtle files are about 85 MB. The largest, `Ozone_Levels_Triple.ttl`, is 35 MB, which is under GitHub's 50 MB warning and 100 MB limit, so plain git works without Git LFS.

## Terms of use for the EPHT data
EPA AirData is public domain. The Arizona EPHT data comes with terms of use, which are in `raw/EPHT_Disclaimer.txt`. They allow statistical reporting and analysis, require crediting the source, and prohibit trying to identify individuals. Suggested citation:

> Arizona Department of Health Services. Arizona Environmental Public Health Tracking Network. Accessed 2026. www.azdhs.gov/epht.
