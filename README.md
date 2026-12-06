# AQHTI: Air Quality Health Trend Indicator

A knowledge graph and web dashboard that compare daily EPA air-quality data for Maricopa County (AQI, PM2.5, PM10, ozone, NO₂, SO₂; 2010–2025) with monthly Arizona asthma emergency-department visit rates (2010–2020). You pick a region (all of Maricopa, a city, or one of 51 health areas), the pollutants and a period. The dashboard then shows how closely each pollutant tracks asthma, including correlation, seasonality and lag, with maps and daily calendars. It uses only the monitors inside the region you choose. Every chart can show the SPARQL query behind it.

The project describes patterns that occur together. It doesn't claim that pollution causes the asthma rates.

<!-- Add a screenshot: docs/dashboard.png -->

## Architecture

```
EPA AirData CSVs ── Ontotext Refine (mappings/) ──┐
EPA AQS API ─────── tools/incremental_load.py ────┤
AZ EPHT export ──── tools/epht_to_ttl.py ─────────┼──► GraphDB (repo AQHTI) ──► serve_dashboard.py ──► dashboard (app/)
ADHS boundaries ─── tools/build_chaa_links.py ────┤          │    ▲
OWL ontology (ontology/) ─────────────────────────┘          │    │
                                                             ▼    │
                                     tools/build_chaa_aqi.py (daily + monthly health-area AQI)

GraphDB ── tools/export_snapshot.py ──► data/snapshot/ ── tools/load_snapshot.py ──► GraphDB on a fresh clone
```

- **Ontology:** OWL 2, aligned with W3C SOSA (sensor observations), GeoSPARQL and KnowWhereGraph (places). The main classes are `MonitoringSite`, `Monitor`, `DailyPollutantObservation`, `DailyAQIRecord`, `MonthlyAirQualitySummary`, `AQICategory`, `HealthOutcomeRecord` and `CommunityHealthAnalysisArea`. Each record carries `aqh:fromSource` for provenance.
- **Health-area air quality:** monitoring sites are linked to the health area (CHAA) they sit in; each area's daily AQI is the highest pollutant AQI among its monitors (EPA's rule), with areas that have no monitor estimated from the nearest one and flagged. Monthly summaries join the asthma records on area and month.
- **Store:** GraphDB, using the `rdfsplus-optimized` ruleset so subclass and subproperty inference works. For example, a query for `sosa:Observation` also returns every daily pollutant observation.
- **App:** a single HTML page. `serve_dashboard.py` serves the page and forwards its read-only SPARQL queries to GraphDB. SPARQL updates are refused.

## Repository layout

| Path | Contents |
|---|---|
| `ontology/` | `aqhti-ontology.ttl` |
| `mappings/` | Ontotext Refine mappings: SPARQL CONSTRUCT queries (`*.rq`) and RDF Mapper JSON |
| `graphdb/` | `repo-config.ttl` and `init_graphdb.sh`, which creates the repository and loads the data |
| `app/` | The dashboard page, `serve_dashboard.py` and `chaa_boundaries.geojson` (the 51 Maricopa health-area outlines) |
| `tools/` | `load_snapshot.py` / `export_snapshot.py` load and save the whole repository; `incremental_load.py` pulls EPA AQS data; `build_chaa_links.py` and `build_chaa_aqi.py` derive the health-area air quality; `epht_to_ttl.py` converts the EPHT export; `get_chaa_boundaries.py` and `embed_boundaries.py` handle the health-area boundaries |
| `queries/` | Trend queries to run in the GraphDB SPARQL tab |
| `deploy/` | AWS EC2 scripts: launch, deploy, teardown |
| `data/` | `snapshot/`: the whole repository as about six gzipped N-Quads files, ready to load. Source CSVs (`raw/`) and the RDF built from them (`ttl/`). See `data/README.md` |
| `docker-compose.yml` | Local GraphDB, plus optional Ontotext Refine |

## Run it locally

### Requirements
- Docker Desktop, with at least 6 GB of memory allocated (GraphDB uses up to 4 GB)
- Python 3.9 or later (standard library only)
- `curl` and `bash`, which macOS and Linux already have
- The data, which is already in `data/snapshot/`, ready to load. Step 0 is only needed to rebuild it from the sources.

### 0. (Optional) Rebuild the RDF from the CSVs
1. The cleaned source CSVs are in `data/raw/`; their sources are listed in [`data/README.md`](data/README.md).
2. Start Refine: `docker compose --profile refine up -d`, then open http://localhost:7333.
3. Create one project per file. **Untick "Parse cell text into numbers"**, or codes like `04-013-0019` lose their leading zeros.
4. Open the project's RDF Mapper and import the matching JSON from `mappings/`. Alternatively, run the matching CONSTRUCT query from `mappings/refine-mappings.rq` in the project's SPARQL tab, after replacing `PROJECT_ID`.
5. Export each project as Turtle into `data/ttl/`.

### 1. Start GraphDB
```bash
docker compose up -d graphdb
```
Wait about 30 seconds, then check that http://127.0.0.1:7200 opens the GraphDB Workbench.

All the scripts and the dashboard talk to GraphDB at `http://127.0.0.1:7200`, the address Docker publishes it on. Use that address rather than `localhost`: on macOS `localhost` can resolve to the IPv6 address `::1`, and if another GraphDB is running (for example the GraphDB Desktop app), `localhost` and `127.0.0.1` can reach different servers. Quit GraphDB Desktop while using the Docker GraphDB. To use a different server, set `GRAPHDB_URL` for the scripts and pass the same address to `serve_dashboard.py --graphdb`.

### 2. Create the repository and load the data
```bash
python3 tools/load_snapshot.py
```
This creates the `AQHTI` repository from `graphdb/repo-config.ttl` and loads every named graph in `data/snapshot/` (about 8.8 million statements in six files): the ontology, the EPA observations (2010–2025, one graph per pollutant and month), the EPHT asthma rates, the site-to-health-area links, the derived daily and monthly health-area AQI, and the loader's watermark. It shows a progress bar, then checks every graph's statement count against `data/snapshot/manifest.tsv`. Loading takes several minutes, because GraphDB also computes inferred statements.

- The graphs a file holds are emptied before it loads, so a rerun never duplicates data. `--clear` empties the whole repository first, for an exact copy of the snapshot. `--skip FILE` leaves a file out.
- `REPO=AQHTI_TEST python3 tools/load_snapshot.py` loads into a different repository.
- **Admin credentials:** creating, clearing and loading the repository need a GraphDB admin when security is on. The script logs in with GraphDB's default admin account (`admin` / `root`) by itself. If you changed the admin password, pass it: `GDB_USER=admin GDB_PASSWORD=... python3 tools/load_snapshot.py`. A new GraphDB starts with security off, where no login is needed.
- `./graphdb/init_graphdb.sh data/ttl` is the older route: it loads only the files in `data/ttl/` (no AQS backfill and no derived health-area AQI).

### Keep the data current (optional)
With an EPA AQS key (`AQS_EMAIL`, `AQS_KEY`) and a GraphDB user that can write (`GDB_USER`, `GDB_PASSWORD`):
```bash
python3 tools/incremental_load.py      # new and revised EPA data since the last run; rebuilds the health-area AQI
python3 tools/export_snapshot.py       # write the repository back to data/snapshot/ for the next clone
```
Commit `data/snapshot/` after exporting so a fresh clone loads the same state.

To rebuild everything from scratch (clear the repository, load `data/ttl/`, pull 2010–2025 from the AQS API, derive the health-area AQI, export the snapshot), run `./tools/rebuild.sh`. It asks you to type the repository name before deleting anything and takes 20–40 minutes, mostly waiting on the AQS API.

### 3. Start the dashboard
```bash
python3 app/serve_dashboard.py
```
Open **http://localhost:8000**. The page connects to the `AQHTI` repository by itself; for another repository, use `http://localhost:8000/?repo=NAME`. When it's connected, the top right of the page reads "Live from GraphDB · 51 health areas · N monitors".

Queries go back through `serve_dashboard.py`, so GraphDB needs no CORS setup. The server makes only two files reachable, the page and `chaa_boundaries.geojson`, and it refuses SPARQL updates.

You can also open `app/aqhti-dashboard.html` straight from disk. It then queries `http://127.0.0.1:7200` directly, which works because `docker-compose.yml` turns on CORS in GraphDB. In that case the map boundaries come from the online ADHS layer instead of the local file.

### 4. Explore with SPARQL (optional)
The dashboard has a **SPARQL** tab (http://localhost:8000/#sparql) that runs read-only queries (SELECT, ASK, CONSTRUCT, DESCRIBE) on the repository through `serve_dashboard.py`. It comes with example queries, including every query the dashboard itself uses; adds the usual prefixes (`aqh:`, `sosa:`, `rdfs:`, `xsd:`) when a query doesn't declare them; limits SELECT results to 1,000 rows unless you untick that; can leave out inferred statements; and downloads results as CSV. Ctrl+Enter (⌘+Enter) runs the query. Updates are refused by the page and by the server.

The GraphDB Workbench (http://127.0.0.1:7200 → SPARQL) works too: choose the `AQHTI` repository and run the queries in `queries/trend-queries.rq`. Its SPARQL tab can chart SELECT results.

### Stop
```bash
docker compose down        # stops GraphDB and keeps the data volume
docker compose down -v     # also deletes the loaded data
```

### Troubleshooting
| Symptom | Fix |
|---|---|
| `GraphDB isn't answering at http://127.0.0.1:7200` | It's still starting. Check `docker logs aqhti-graphdb`. |
| The dashboard says `Unknown repository: AQHTI` but the load succeeded | The data went into a different GraphDB than the one the dashboard asks. Run `lsof -nP -iTCP:7200 -sTCP:LISTEN`; if two programs listen (Docker and GraphDB Desktop), quit one. Load and serve against the same address: `GRAPHDB_URL=http://127.0.0.1:7200 python3 tools/load_snapshot.py` and `python3 app/serve_dashboard.py --graphdb http://127.0.0.1:7200`, then reload the page |
| The dashboard shows saved sample data right after `load_snapshot.py --clear` | It loaded while the repository was being recreated; reload the page once loading has finished |
| GraphDB exits or crawls while loading | Give Docker at least 6 GB, or raise `-Xmx` in `GDB_JAVA_OPTS` in `docker-compose.yml`, then `docker compose up -d --force-recreate graphdb` |
| `HTTP 403` from `load_snapshot.py` | GraphDB security is on and the user can't create repositories: use an admin (`GDB_USER=admin`) |
| `Statement counts that differ from the manifest` | Graphs not in the snapshot were already in the repository; rerun with `--clear` |
| `NetworkError when attempting to fetch resource` | The page can't reach the endpoint. Open http://localhost:8000 with `serve_dashboard.py` running. If you opened the file from disk, recreate GraphDB with `docker compose up -d --force-recreate graphdb` so its CORS setting takes effect |
| The dashboard shows `HTTP 502` | GraphDB isn't running, or `--graphdb` points to the wrong address |
| The dashboard shows `HTTP 404` from GraphDB | The repository name in the page doesn't match the one you loaded (`AQHTI`) |
| Record counts are 0 | The `.ttl` files were exported with a different namespace than `http://example.org/aqhti/` |
| The map has no area outlines | Make sure `app/chaa_boundaries.geojson` is there. To refresh it: `python3 tools/get_chaa_boundaries.py --maricopa-only`, then move the file into `app/` |
| The charts or map are blank but the numbers show | The page loads Chart.js and Leaflet from cdnjs.cloudflare.com, so it needs internet access |

## Deploy to AWS EC2

Everything runs on one instance: GraphDB in Docker, `serve_dashboard.py` as a systemd service, and nginx on port 80. GraphDB and the dashboard server listen only on the instance itself. The security group allows SSH and HTTP from your current IP only.

Requirements: the AWS CLI, configured with `aws configure`.

```bash
aws sts get-caller-identity     # confirm the account
./deploy/launch_ec2.sh          # t3.small in us-east-2; creates key pair, security group, instance
./deploy/deploy.sh data/ttl     # copy app + data, install, load GraphDB
```
Open the URL the script prints. The deploy scripts still load `data/ttl/` (the AirData and EPHT files), not `data/snapshot/`, so the server has no AQS backfill or health-area AQI unless you run `tools/load_snapshot.py` against it.

- **Options:** `INSTANCE_TYPE=t3.medium ./deploy/launch_ec2.sh` or `REGION=us-west-2 ./deploy/launch_ec2.sh`. `setup_server.sh` sizes the GraphDB heap from the instance's RAM. If GraphDB gets killed while loading, use t3.medium.
- **Updates:** re-run `./deploy/deploy.sh data/ttl`. Add `--no-load` when only the page or the server changed.
- **If your IP changes:** add the new IP to the security group. Its ID is in `deploy/.aqhti-instance`.
- **Logs on the instance** (`ssh -i <key> ec2-user@<ip>`): `sudo docker logs graphdb`, `sudo journalctl -u aqhti-dashboard`, `sudo tail /var/log/nginx/error.log`
- **Tear down:** `./deploy/teardown.sh` terminates the instance and its data, after you type the instance ID to confirm. `--all` also deletes the security group.

The SSH key is saved to `~/.ssh/aqhti-key.pem`, outside this repo.

## Data and limitations
- **Sources:** EPA AirData daily files (2020–2025) and the EPA AQS API (2010–2025, including PM2.5), and the Arizona Environmental Public Health Tracking Network (asthma ED visits, monthly by health area, 2010–2020). See [`data/README.md`](data/README.md).
- **Overlap:** air and asthma data share 2010–2020. ADHS publishes no asthma data by health area after 2020, and 2020 is the pandemic year, when ED visits dropped.
- **Suppressed cells:** ADHS leaves out area-months with small counts, so a missing record means unknown, not zero.
- **Monitor coverage:** monitors cluster in central Phoenix, Mesa and Scottsdale. Health areas without a monitor get their nearest monitor's values (within 15 km), flagged as estimates.
- **Metro AQI sites:** EPA's daily metro AQI sometimes names a defining site in Pinal County, which has no matching observations here; the pollutant data covers Maricopa County only.
- **Namespace:** the IRIs use the placeholder `http://example.org/aqhti/`.

## Team
SER 531 Semantic Web Engineering, Arizona State University. <!-- Add team members -->
