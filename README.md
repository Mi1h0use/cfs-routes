# CFS Preferred IFR Routes

A service that fetches, parses, and serves the Canadian CFS Mandatory IFR Routes for Canadian VATSIM controllers.

It works by first calculating the current airac string, and if it isn't present in the database, fetches it in PDF format from a source which serves them with 
the following URL format: `{PDF_BASE_URL}/CFSPREFERREDIFRROUTES_{MM-DD-YYYY}.PDF` and inserts the parsed results into the database. Old AIRAC is kept.

Once data is available, it can be queried through a minimalistic web UI, or through the API.


> **Disclaimer:** This project was developed with heavy use of AI assistance (Claude). Every line of generated code was reviewed and edited as necessary by me before being committed.

## Quick start

```bash
pip install -r requirements.txt
uvicorn cfs_routes.main:app --reload
```

Open http://localhost:8000

## Configuration

Copy `.env.example` to `.env` and adjust:

| Variable | Default | Description |
|---|---|---|
| `DATABASE_URL` | `sqlite+aiosqlite:///cfs_routes.db` | SQLAlchemy async URL |
| `AIRPORTS_CSV_PATH` | `data/airports.csv` | Airport data (icao, name, lat, lon, …) |
| `LOG_LEVEL` | `INFO` | |
| `FETCH_RETRY_DAYS_BEFORE` | `7` | Start fetching this many days before cycle effective date |
| `FETCH_RETRY_DAYS_AFTER` | `3` | Give up this many days after effective date |
| `SCHEDULER_ENABLED` | `true` | Automatically fetch new data around AIRAC day |
| `PDF_BASE_URL` | _(required)_ | Base URL for fetching CFS PDF documents |

> **Note on `PDF_BASE_URL`:** You will need to configure a PDF source that serves CFS Preferred IFR Routes with this URL format. The source I used is not included in this repository.

## Re-parsing stored cycles

Cycles whose PDF is stored in `airac_cycle_pdfs` can be re-parsed after a parser fix.
Each cycle's routes are replaced in a single transaction; cycles without a stored PDF are skipped.

```bash
python -m cfs_routes.reparse --cycle 2611            # one or more cycles (repeat --cycle)
python -m cfs_routes.reparse --all                   # every cycle with a stored PDF
python -m cfs_routes.reparse --all --dry-run         # print the route diff, write nothing
```

## Docker

```bash
docker compose up
```

## API

| Endpoint | Description |
|---|---|
| `GET /api/routes?from=CYOW&to=CYTZ` | Routes between two airports |
| `GET /api/routes?from=CYHZ&direction=NE` | DEP routes in a cardinal direction |
| `GET /api/routes?airport=CYUL` | All routes for an airport |
| `GET /api/airports` | All airports with routes, grouped by FIR |
| `GET /api/cycles/current` | Ident and dates of the active cycle |

The `?from=&to=` response includes a `to_airport_name` field (string or `null`) resolved from `airports.csv`.

### Fallback behaviour

When `?from=ICAO&to=ICAO` returns no routes, the API automatically falls back to returning
all **DEP TO {cardinal direction}** routes for the `from` airport (the closest cardinal
direction toward the destination), and sets `fallback: true` in the response. The UI
displays a notice explaining the fallback.

## License

The MIT license applies to the source code in this repository. It does not extend to any data fetched or processed at runtime. See [LICENSE](LICENSE) for third-party notices.