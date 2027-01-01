# StockFlow

StockFlow is a local web application for recording transactions and tracking investment portfolios. It uses NiceGUI (AG Grid and ECharts), DuckDB, pandas, and market data from Yahoo Finance.

A Polish version of this documentation is available in [README[PL].md](README%5BPL%5D.md).

## Features

- **Multiple named portfolios**: create, rename, delete, and switch between isolated portfolios (legacy databases migrate automatically to `IKE`).
- **Overview tab**:
  - KPI cards with cash-flow-adjusted day/week deltas, unrealized P/L from positions, cash weight, and largest holding,
  - annual / YTD return card with year selector (`Zwrot YTD YYYY` / `Zwrot YYYY`) using a simple cash-flow formula (no Modified Dietz),
  - **Positions** AG Grid calculated with the average-cost method (pinned ticker, sorting/filtering, missing-price indicator, separate `Gotówka` row, summary row, click to open Details),
  - interactive **ECharts** composition donut (total in center, legend with PLN values and weights, click slice to open Details; cash does not navigate),
  - **ECharts** main portfolio chart (`Wartość` / `Zysk` / `Zysk %` / `Drawdown %` adjusted for deposits and withdrawals, red on losing days, ranges `1M/3M/6M/1R/3R/5R/Max`, zoom and slider).
- **Details tab**:
  - **ECharts** candlestick chart with optional volume panel (when available in cache), linked crosshair, zoom/slider, `SMA`/`EMA` switcher (`12/50/100/200`, toggleable via legend), average-cost buy line, and `BUY`/`SELL` transaction markers,
  - separate **Best** and **Worst** realized P/L AG Grid cards (5 visible rows with scrolling, no duplicated tickers).
- **Data and Settings tab**:
  - type-dependent transaction form (fractional shares up to 6 decimals, default today and `PLN`, ticker autocomplete, inline field validation, duplicate warning dialog),
  - **CSV import with preview dialog** (row-numbered errors block saving, duplicates scoped to the active portfolio),
  - **AG Grid** transaction history with built-in column filters/sorting, `Wartość` column, single-row selection, double-click to edit, and delete with a 10-second **Undo** toast backed by the audit log,
  - export of all operation types to **CSV** or **JSON** (`stockflow-<portfolio>-YYYY-MM-DD.<ext>`).
- **Navigation and persistence**: header ticker search (`/`), keyboard shortcuts (`1/2/3` tabs, `R` refresh, `N` new transaction, `/` search — disabled inside inputs and dialogs), and persistent view state plus AG Grid column/filter state via `app.storage.user`.

## Requirements

- Python 3.13, or
- Docker and Docker Compose

Running the application requires internet access to download market quotes. In case of a market data outage, the application can use previously saved cached data. Missing quote data is shown in the interface without stopping the application.

## Local setup

```powershell
python -m venv .venv
.\.venv\Scripts\Activate.ps1
python -m pip install -r requirements.txt
python app\main.py
```

The application is available at `http://localhost:8005`. On first startup, the `data` directory and the `data\stockflow.duckdb` database are created automatically.

## Docker setup

```powershell
docker compose up -d --build
```

The application is available at `http://localhost:8005` with a built-in container healthcheck.

- Portfolio database and market cache are stored in the `./data:/app/data` bind mount.
- NiceGUI user preferences (`app.storage.user`) are stored in the `nicegui_storage:/app/.nicegui` named volume.
- The Docker build copies only `app` and excludes local databases, `.env`, `.nicegui`, tests, Git metadata, caches, and virtual environments.

## Project structure

- `app/main.py` — thin entry point (`init_db()`, `ui.run()`).
- `app/ui/` — UI package (`theme.py`, `components.py`, `charts.py`, `grids.py`, `forms.py`, `dashboard.py`).
- `app/charts.py` — pure ECharts option builders and moving-average / portfolio metric calculations (no NiceGUI dependency).
- `app/portfolio.py` — average-cost position ledger, positions view, YTD/annual returns, market data and OHLC+Volume caching.
- `app/database.py` — DuckDB schema, multi-portfolio CRUD, transaction audit/restore, and CSV/JSON export.
- `app/transaction_rules.py` — operation types, preparation, and oversell validation.
- `app/constants.py` — application defaults and market data settings.
- `tests/` — unit tests.

## Data and export

Exports use schema version `1` and do not contain internal database identifiers, audit history, or price cache data. JSON contains `schema_version`, an `exported_at` timestamp, and a `transactions` list. CSV contains `schema_version` as a column, uses UTF-8 encoding, comma delimiter, dot decimal separator, ISO `YYYY-MM-DD` dates, and preserves full numeric precision for fractional shares. An exported CSV file can be re-imported through the CSV preview importer.

Database files, cache files, `.nicegui`, and imported or exported data should be treated as private data.

## Configuration

- `STOCKFLOW_STORAGE_SECRET` — secret used by NiceGUI `app.storage.user` (defaults to a local development value; override via environment variable or `.env` for Docker Compose).
- `NICEGUI_STORAGE_PATH` — directory for NiceGUI user storage (defaults to `.nicegui`; set to `/app/.nicegui` in Docker).
- `TZ` — container timezone in `docker-compose.yml` (set to `Europe/Warsaw`).

Default currency, moving-average windows, timeout limits, and Yahoo Finance settings are located in `app\constants.py`. The database path is set in `app\database.py`, and the market-cache path is set in `app\portfolio.py`.

## Quality checks

```powershell
python -m pip install -r requirements-dev.txt
ruff check app tests
ruff format --check app tests
python -m unittest discover -s tests -v
```

The `.github\workflows\ci.yml` workflow runs lint and tests for every pull request on Ubuntu with Python 3.13.

## Known limitations

- the interface listens on `0.0.0.0:8005` and does not provide built-in authentication; do not expose it without additional protection (for localhost-only access, change the port binding in `docker-compose.yml` to `127.0.0.1:8005:8005` or run behind a reverse proxy with authentication and TLS),
- there is no automatic backup or restore procedure,
- market quotes are provided by the external Yahoo Finance service and can be incomplete or temporarily unavailable,
- multi-currency transactions are not converted to PLN using exchange rates,
- the default `STOCKFLOW_STORAGE_SECRET` is intended for local single-user use and should be overridden via environment variable when exposed beyond localhost.
