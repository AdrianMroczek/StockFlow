# StockFlow

StockFlow is a local web application for recording transactions and tracking the value of an investment portfolio. It uses NiceGUI, DuckDB, and market data from Yahoo Finance.

A Polish version of this documentation is available in [README[PL].md](README%5BPL%5D.md).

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

The application is available at `http://localhost:8001`. On first startup, the `data` directory and the `data\stockflow.duckdb` database are created automatically.

## Docker setup

```powershell
docker compose up --build
```

Data is stored in the `./data:/app/data` bind mount, so it survives container recreation. The Docker build context excludes the local database, `.env` files, Git repository, caches, and virtual environments.

## Data and export

The **Data and Settings** tab supports:

- manually adding, editing, and deleting transactions,
- filtering transaction history,
- importing CSV files,
- downloading all transactions as CSV or JSON.

Exports use schema version `1` and do not contain internal database identifiers, audit history, or price cache data. JSON contains `schema_version`, an `exported_at` timestamp, and a `transactions` list. CSV contains `schema_version` as a column. An exported CSV file can be loaded again by the existing importer.

Database files, cache files, and imported or exported data should be treated as private data.

## Configuration

The default currency, moving-average windows, timeout limits, and Yahoo Finance settings are located in `app\constants.py`. The current version does not support environment-variable configuration. The database path is set in `app\database.py`, and the market-cache path is set in `app\portfolio.py`.

## Quality checks

```powershell
python -m pip install -r requirements-dev.txt
ruff check --select E4,E7,E9,F app tests
python -m unittest discover -s tests -v
```

The `.github\workflows\ci.yml` workflow runs lint and tests for every pull request on Ubuntu with Python 3.13.

## Known limitations

- the interface listens on `0.0.0.0:8001` and does not provide built-in authentication; do not expose it without additional protection, such as localhost-only access or a proxy with authentication and TLS,
- the application supports a single account/ledger,
- there is no automatic backup or restore procedure,
- market quotes are provided by the external Yahoo Finance service and can be incomplete or temporarily unavailable,
- multi-currency transactions are not converted to PLN using exchange rates.
