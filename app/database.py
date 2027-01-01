import json
from contextlib import contextmanager
from datetime import UTC, datetime
from pathlib import Path

import duckdb
import pandas as pd
from constants import DEFAULT_CURRENCY
from transaction_rules import (
    REQUIRED_COLUMNS,
    prepare_transactions,
    validate_no_oversell,
)

BASE_DIR = Path(__file__).parent.parent
DB_FILE = str(BASE_DIR / "data" / "stockflow.duckdb")
TRANSACTION_COLUMNS = list(REQUIRED_COLUMNS)
EXPORT_SCHEMA_VERSION = 1
DEFAULT_PORTFOLIO_NAME = "IKE"


@contextmanager
def database_connection():
    conn = get_connection()
    try:
        yield conn
    finally:
        conn.close()


def get_connection():
    Path(DB_FILE).parent.mkdir(parents=True, exist_ok=True)
    return duckdb.connect(DB_FILE)


def _table_columns(conn, table):
    rows = conn.execute(
        "SELECT column_name FROM information_schema.columns "
        "WHERE table_name = ? ORDER BY ordinal_position",
        [table],
    ).fetchall()
    return [row[0] for row in rows]


def _create_portfolio(conn, name):
    row = conn.execute(
        "INSERT INTO portfolios (id, name) VALUES (nextval('seq_portfolios_id'), ?) "
        "RETURNING id",
        [name],
    ).fetchone()
    return int(row[0])


def init_db():
    with database_connection() as conn:
        conn.execute("CREATE SEQUENCE IF NOT EXISTS seq_transactions_id;")
        conn.execute("CREATE SEQUENCE IF NOT EXISTS seq_transaction_audit_id;")
        conn.execute("CREATE SEQUENCE IF NOT EXISTS seq_portfolios_id;")
        conn.execute(
            """CREATE TABLE IF NOT EXISTS portfolios (
        id INTEGER DEFAULT nextval('seq_portfolios_id') PRIMARY KEY,
        name VARCHAR NOT NULL UNIQUE,
        created_at TIMESTAMP DEFAULT current_timestamp
            );"""
        )
        conn.execute(
            """CREATE TABLE IF NOT EXISTS schema_meta (
        key VARCHAR PRIMARY KEY,
        value VARCHAR
            );"""
        )
        conn.execute(f"""CREATE TABLE IF NOT EXISTS transactions (
        id INTEGER DEFAULT nextval('seq_transactions_id') PRIMARY KEY,
        portfolio_id INTEGER,
        date DATE NOT NULL,
        ticker VARCHAR NOT NULL,
        type VARCHAR NOT NULL,
        shares DOUBLE DEFAULT 0.0,
        price DOUBLE DEFAULT 0.0,
        currency VARCHAR DEFAULT '{DEFAULT_CURRENCY}',
        commission DOUBLE DEFAULT 0.0
            );""")
        if "portfolio_id" not in _table_columns(conn, "transactions"):
            conn.execute("ALTER TABLE transactions ADD COLUMN portfolio_id INTEGER;")
        conn.execute("""CREATE TABLE IF NOT EXISTS transaction_audit (
        id INTEGER DEFAULT nextval('seq_transaction_audit_id') PRIMARY KEY,
        transaction_id INTEGER NOT NULL,
        action VARCHAR NOT NULL,
        old_data VARCHAR,
        new_data VARCHAR,
        changed_at TIMESTAMP DEFAULT current_timestamp
            );""")

        initialized = conn.execute(
            "SELECT value FROM schema_meta WHERE key = 'portfolios_initialized'"
        ).fetchone()
        if initialized is None:
            portfolio_count = conn.execute(
                "SELECT COUNT(*) FROM portfolios"
            ).fetchone()[0]
            if portfolio_count == 0:
                default_id = _create_portfolio(conn, DEFAULT_PORTFOLIO_NAME)
            else:
                default_id = int(
                    conn.execute(
                        "SELECT id FROM portfolios ORDER BY id ASC LIMIT 1"
                    ).fetchone()[0]
                )
            conn.execute(
                "UPDATE transactions SET portfolio_id = ? WHERE portfolio_id IS NULL",
                [default_id],
            )
            conn.execute(
                "INSERT INTO schema_meta (key, value) "
                "VALUES ('portfolios_initialized', '1')"
            )
        conn.execute(
            "CREATE INDEX IF NOT EXISTS idx_transactions_portfolio "
            "ON transactions (portfolio_id);"
        )


def _validate_portfolio_name(name):
    cleaned = str(name or "").strip()
    if not cleaned:
        raise ValueError("Nazwa portfela nie może być pusta")
    return cleaned


def _ensure_name_available(conn, name, exclude_id=None):
    rows = conn.execute(
        "SELECT id FROM portfolios WHERE lower(name) = lower(?)", [name]
    ).fetchall()
    if any(exclude_id is None or int(row[0]) != int(exclude_id) for row in rows):
        raise ValueError(f"Portfel o nazwie {name} już istnieje")


def _ensure_portfolio_exists(conn, portfolio_id):
    row = conn.execute(
        "SELECT id FROM portfolios WHERE id = ?", [int(portfolio_id)]
    ).fetchone()
    if row is None:
        raise ValueError(f"Nie znaleziono portfela o id {portfolio_id}")


def list_portfolios():
    init_db()
    with database_connection() as conn:
        return conn.execute(
            "SELECT id, name, created_at FROM portfolios ORDER BY id ASC"
        ).df()


def create_portfolio(name):
    cleaned = _validate_portfolio_name(name)
    init_db()
    with database_connection() as conn:
        _ensure_name_available(conn, cleaned)
        return _create_portfolio(conn, cleaned)


def rename_portfolio(portfolio_id, name):
    cleaned = _validate_portfolio_name(name)
    init_db()
    with database_connection() as conn:
        _ensure_portfolio_exists(conn, portfolio_id)
        _ensure_name_available(conn, cleaned, exclude_id=portfolio_id)
        conn.execute(
            "UPDATE portfolios SET name = ? WHERE id = ?",
            [cleaned, int(portfolio_id)],
        )


def count_portfolio_transactions(portfolio_id):
    init_db()
    with database_connection() as conn:
        _ensure_portfolio_exists(conn, portfolio_id)
        return int(
            conn.execute(
                "SELECT COUNT(*) FROM transactions WHERE portfolio_id = ?",
                [int(portfolio_id)],
            ).fetchone()[0]
        )


def delete_portfolio(portfolio_id):
    init_db()
    with database_connection() as conn:
        try:
            conn.execute("BEGIN TRANSACTION")
            _ensure_portfolio_exists(conn, portfolio_id)
            conn.execute(
                "DELETE FROM transaction_audit WHERE transaction_id IN "
                "(SELECT id FROM transactions WHERE portfolio_id = ?)",
                [int(portfolio_id)],
            )
            conn.execute(
                "DELETE FROM transactions WHERE portfolio_id = ?",
                [int(portfolio_id)],
            )
            conn.execute("DELETE FROM portfolios WHERE id = ?", [int(portfolio_id)])
            conn.commit()
        except Exception:
            conn.rollback()
            raise


def add_transactions(
    date,
    ticker,
    type_,
    shares,
    price,
    currency=DEFAULT_CURRENCY,
    commission=0.0,
    *,
    portfolio_id,
):
    add_transactions_df(
        pd.DataFrame(
            [
                {
                    "date": date,
                    "ticker": ticker,
                    "type": type_,
                    "shares": shares,
                    "price": price,
                    "currency": currency,
                    "commission": commission,
                }
            ]
        ),
        portfolio_id,
    )


def add_transactions_df(df, portfolio_id):
    new_transactions = prepare_transactions(df)
    if new_transactions.empty:
        return

    init_db()
    with database_connection() as conn:
        try:
            conn.execute("BEGIN TRANSACTION")
            _ensure_portfolio_exists(conn, portfolio_id)
            existing = conn.execute(
                f"SELECT {', '.join(TRANSACTION_COLUMNS)} FROM transactions "
                "WHERE portfolio_id = ?",
                [int(portfolio_id)],
            ).df()
            validate_no_oversell(
                pd.concat([existing, new_transactions], ignore_index=True)
            )
            conn.register("new_transactions", new_transactions)
            conn.execute(
                "INSERT INTO transactions "
                "(id, portfolio_id, date, ticker, type, shares, price, currency, commission) "
                "SELECT nextval('seq_transactions_id'), ?, date, ticker, type, shares, "
                "price, currency, commission FROM new_transactions",
                [int(portfolio_id)],
            )
            conn.commit()
        except Exception:
            conn.rollback()
            raise
        finally:
            try:
                conn.unregister("new_transactions")
            except Exception:
                pass


def get_all_transactions(portfolio_id):
    init_db()
    with database_connection() as conn:
        return conn.execute(
            "SELECT * FROM transactions WHERE portfolio_id = ? "
            "ORDER BY date ASC, id ASC",
            [int(portfolio_id)],
        ).df()


def _export_transactions_frame(portfolio_id):
    transactions = get_all_transactions(portfolio_id)[TRANSACTION_COLUMNS].copy()
    if not transactions.empty:
        transactions["date"] = pd.to_datetime(transactions["date"]).dt.strftime(
            "%Y-%m-%d"
        )
    return transactions


def export_transactions_json(portfolio_id):
    payload = {
        "schema_version": EXPORT_SCHEMA_VERSION,
        "exported_at": datetime.now(UTC).isoformat(),
        "transactions": _export_transactions_frame(portfolio_id).to_dict(
            orient="records"
        ),
    }
    return json.dumps(payload, ensure_ascii=False, indent=2, default=float)


def export_transactions_csv(portfolio_id):
    transactions = _export_transactions_frame(portfolio_id)
    transactions.insert(0, "schema_version", EXPORT_SCHEMA_VERSION)
    return transactions.to_csv(index=False, lineterminator="\n")


def _serialize_transaction(transaction):
    payload = {column: transaction[column] for column in TRANSACTION_COLUMNS}
    if "portfolio_id" in transaction:
        payload["portfolio_id"] = int(transaction["portfolio_id"])
    if not pd.isna(payload["date"]):
        payload["date"] = pd.Timestamp(payload["date"]).strftime("%Y-%m-%d")
    return json.dumps(payload, ensure_ascii=False, default=float)


def _read_transaction(conn, transaction_id):
    rows = conn.execute(
        f"SELECT id, portfolio_id, {', '.join(TRANSACTION_COLUMNS)} "
        "FROM transactions WHERE id = ?",
        [int(transaction_id)],
    ).df()
    if rows.empty:
        raise ValueError(f"Nie znaleziono transakcji o id {transaction_id}")
    return rows.iloc[0]


def _all_transaction_fields(conn, portfolio_id):
    return conn.execute(
        f"SELECT id, portfolio_id, {', '.join(TRANSACTION_COLUMNS)} "
        "FROM transactions WHERE portfolio_id = ? ORDER BY date ASC, id ASC",
        [int(portfolio_id)],
    ).df()


def update_transaction(transaction_id, **values):
    allowed = set(TRANSACTION_COLUMNS)
    unknown = set(values) - allowed
    if unknown:
        raise ValueError(f"Nieznane pola transakcji: {', '.join(sorted(unknown))}")

    init_db()
    with database_connection() as conn:
        try:
            conn.execute("BEGIN TRANSACTION")
            old_transaction = _read_transaction(conn, transaction_id)
            updated = {
                column: old_transaction[column] for column in TRANSACTION_COLUMNS
            }
            updated.update(values)
            prepared = prepare_transactions(pd.DataFrame([updated])).iloc[0]

            all_transactions = _all_transaction_fields(
                conn, old_transaction["portfolio_id"]
            )
            all_transactions.loc[
                all_transactions["id"].eq(int(transaction_id)), TRANSACTION_COLUMNS
            ] = [prepared[column] for column in TRANSACTION_COLUMNS]
            validate_no_oversell(all_transactions[TRANSACTION_COLUMNS])

            assignments = ", ".join(f"{column} = ?" for column in TRANSACTION_COLUMNS)
            conn.execute(
                f"UPDATE transactions SET {assignments} WHERE id = ?",
                [prepared[column] for column in TRANSACTION_COLUMNS]
                + [int(transaction_id)],
            )
            conn.execute(
                "INSERT INTO transaction_audit "
                "(id, transaction_id, action, old_data, new_data) "
                "VALUES (nextval('seq_transaction_audit_id'), ?, 'UPDATE', ?, ?)",
                [
                    int(transaction_id),
                    _serialize_transaction(old_transaction),
                    _serialize_transaction(prepared),
                ],
            )
            conn.commit()
        except Exception:
            conn.rollback()
            raise


def delete_transaction(transaction_id):
    init_db()
    with database_connection() as conn:
        try:
            conn.execute("BEGIN TRANSACTION")
            old_transaction = _read_transaction(conn, transaction_id)
            all_transactions = _all_transaction_fields(
                conn, old_transaction["portfolio_id"]
            )
            remaining = all_transactions[all_transactions["id"].ne(int(transaction_id))]
            validate_no_oversell(remaining[TRANSACTION_COLUMNS])
            conn.execute("DELETE FROM transactions WHERE id = ?", [int(transaction_id)])
            conn.execute(
                "INSERT INTO transaction_audit "
                "(id, transaction_id, action, old_data, new_data) "
                "VALUES (nextval('seq_transaction_audit_id'), ?, 'DELETE', ?, NULL)",
                [int(transaction_id), _serialize_transaction(old_transaction)],
            )
            conn.commit()
        except Exception:
            conn.rollback()
            raise


def restore_deleted_transaction(*, transaction_id=None, audit_id=None):
    if transaction_id is None and audit_id is None:
        raise ValueError("Wymagane jest podanie transaction_id lub audit_id")

    init_db()
    with database_connection() as conn:
        try:
            conn.execute("BEGIN TRANSACTION")
            if audit_id is not None:
                audit_row = conn.execute(
                    "SELECT id, transaction_id, old_data FROM transaction_audit "
                    "WHERE id = ? AND action = 'DELETE'",
                    [int(audit_id)],
                ).fetchone()
            else:
                audit_row = conn.execute(
                    "SELECT id, transaction_id, old_data FROM transaction_audit "
                    "WHERE transaction_id = ? AND action = 'DELETE' "
                    "ORDER BY changed_at DESC, id DESC LIMIT 1",
                    [int(transaction_id)],
                ).fetchone()

            if audit_row is None or not audit_row[2]:
                raise ValueError("Nie znaleziono usuniętej transakcji w audycie")

            payload = json.loads(audit_row[2])
            portfolio_id = int(payload["portfolio_id"])
            _ensure_portfolio_exists(conn, portfolio_id)

            restored_input = {
                column: payload.get(column) for column in TRANSACTION_COLUMNS
            }
            prepared = prepare_transactions(pd.DataFrame([restored_input])).iloc[0]

            existing = conn.execute(
                f"SELECT {', '.join(TRANSACTION_COLUMNS)} FROM transactions "
                "WHERE portfolio_id = ?",
                [portfolio_id],
            ).df()
            validate_no_oversell(
                pd.concat(
                    [existing, pd.DataFrame([prepared[TRANSACTION_COLUMNS]])],
                    ignore_index=True,
                )
            )

            new_id = int(
                conn.execute(
                    "INSERT INTO transactions "
                    "(id, portfolio_id, date, ticker, type, shares, price, currency, commission) "
                    "VALUES (nextval('seq_transactions_id'), ?, ?, ?, ?, ?, ?, ?, ?) "
                    "RETURNING id",
                    [
                        portfolio_id,
                        prepared["date"],
                        prepared["ticker"],
                        prepared["type"],
                        float(prepared["shares"]),
                        float(prepared["price"]),
                        prepared["currency"],
                        float(prepared["commission"]),
                    ],
                ).fetchone()[0]
            )
            audit_payload = prepared.copy()
            audit_payload["portfolio_id"] = portfolio_id
            conn.execute(
                "INSERT INTO transaction_audit "
                "(id, transaction_id, action, old_data, new_data) "
                "VALUES (nextval('seq_transaction_audit_id'), ?, 'RESTORE', NULL, ?)",
                [new_id, _serialize_transaction(audit_payload)],
            )
            conn.commit()
            return new_id
        except Exception:
            conn.rollback()
            raise


def get_transaction_audit(transaction_id=None):
    init_db()
    query = "SELECT * FROM transaction_audit"
    parameters = []
    if transaction_id is not None:
        query += " WHERE transaction_id = ?"
        parameters.append(int(transaction_id))
    query += " ORDER BY changed_at ASC, id ASC"
    with database_connection() as conn:
        return conn.execute(query, parameters).df()


if __name__ == "__main__":
    init_db()
    print("Baza danych została zainicjalizowana pomyślnie.")
