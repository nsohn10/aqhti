# Data

- `raw/` holds the cleaned source files: five EPA CSVs and the combined EPHT CSV.
- `ttl/` holds the RDF exported from Ontotext Refine. `init_graphdb.sh` loads this folder.

To rebuild `ttl/` from `raw/`, follow step 0 in the main README.

## Sources

| File | Source | Filters |
|---|---|---|
| `Daily_AQI_Level_Maricopa.csv` | EPA AirData, Daily AQI by CBSA: https://www.epa.gov/outdoor-air-quality-data | Phoenix-Mesa-Scottsdale CBSA, 2020–2025 |
| `Daily_PM10_Level_Maricopa.csv`, `Daily_Ozone_…`, `Daily_NO2_…`, `Daily_SO2_…` | EPA AirData, Download Daily Data | Arizona, Maricopa County, all sites, 2020–2025 |
| `EPHTdata_combined.csv` | Arizona EPHT Explorer: https://gis.azdhs.gov/ephtexplorer/ | Asthma, ED visits (indicator 90, measure 437), CHAA level, monthly, 2015–2020, combined from the yearly downloads |

## Turtle files in `data/ttl/`

| File | Made from |
|---|---|
| `AQI_Levels_Triple.ttl` | Daily AQI, via `mappings/daily-aqi-mapping.json` |
| `PM10_Levels_Triple.ttl`, `Ozone_…`, `NO2_…`, `SO2_…` | Daily pollutant files, via `mappings/daily-pollutant-mapping.json` |
| `EPHT_Asthma_Triple.ttl` | EPHT file, via `mappings/epht-asthma-mapping.json` |

The script loads every `.ttl` in the folder, so the names only need to be unique.

The ZIP-code extension (`mappings/refine-zip-mappings.rq`) needs a CHAA-to-ZIP crosswalk CSV, which isn't included here.

Together the Turtle files are about 85 MB. The largest, `SO2_Levels_Triple.ttl`, is 35 MB, which is under GitHub's 50 MB warning and 100 MB limit, so plain git works without Git LFS.

## Terms of use for the EPHT data
EPA AirData is public domain. The Arizona EPHT data comes with terms of use, which are in `raw/EPHT_Disclaimer.txt`. They allow statistical reporting and analysis, require crediting the source, and prohibit trying to identify individuals. Suggested citation:

> Arizona Department of Health Services. Arizona Environmental Public Health Tracking Network. Accessed 2026. www.azdhs.gov/epht.
