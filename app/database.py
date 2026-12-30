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


def init_db():
    with database_connection() as conn:
        conn.execute("CREATE SEQUENCE IF NOT EXISTS seq_transactions_id;")
        conn.execute("CREATE SEQUENCE IF NOT EXISTS seq_transaction_audit_id;")
        conn.execute(f"""CREATE TABLE IF NOT EXISTS transactions (
        id INTEGER DEFAULT nextval('seq_transactions_id') PRIMARY KEY,
        date DATE NOT NULL,
        ticker VARCHAR NOT NULL,
        type VARCHAR NOT NULL,
        shares DOUBLE DEFAULT 0.0,
        price DOUBLE DEFAULT 0.0,
        currency VARCHAR DEFAULT '{DEFAULT_CURRENCY}',
        commission DOUBLE DEFAULT 0.0
            );""")
        conn.execute("""CREATE TABLE IF NOT EXISTS transaction_audit (
        id INTEGER DEFAULT nextval('seq_transaction_audit_id') PRIMARY KEY,
        transaction_id INTEGER NOT NULL,
        action VARCHAR NOT NULL,
        old_data VARCHAR,
        new_data VARCHAR,
        changed_at TIMESTAMP DEFAULT current_timestamp
            );""")


def add_transactions(
    date, ticker, type_, shares, price, currency=DEFAULT_CURRENCY, commission=0.0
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
        )
    )


def add_transactions_df(df):
    new_transactions = prepare_transactions(df)
    if new_transactions.empty:
        return

    init_db()
    with database_connection() as conn:
        try:
            conn.execute("BEGIN TRANSACTION")
            existing = conn.execute(
                f"SELECT {', '.join(TRANSACTION_COLUMNS)} FROM transactions"
            ).df()
            validate_no_oversell(
                pd.concat([existing, new_transactions], ignore_index=True)
            )
            conn.register("new_transactions", new_transactions)
            conn.execute(
                "INSERT INTO transactions "
                "SELECT nextval('seq_transactions_id'), date, ticker, type, shares, price, currency, commission "
                "FROM new_transactions"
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


def get_all_transactions():
    init_db()
    with database_connection() as conn:
        return conn.execute("SELECT * FROM transactions ORDER BY date ASC, id ASC").df()


def _export_transactions_frame():
    transactions = get_all_transactions()[TRANSACTION_COLUMNS].copy()
    if not transactions.empty:
        transactions["date"] = pd.to_datetime(transactions["date"]).dt.strftime(
            "%Y-%m-%d"
        )
    return transactions


def export_transactions_json():
    payload = {
        "schema_version": EXPORT_SCHEMA_VERSION,
        "exported_at": datetime.now(UTC).isoformat(),
        "transactions": _export_transactions_frame().to_dict(orient="records"),
    }
    return json.dumps(payload, ensure_ascii=False, indent=2, default=float)


def export_transactions_csv():
    transactions = _export_transactions_frame()
    transactions.insert(0, "schema_version", EXPORT_SCHEMA_VERSION)
    return transactions.to_csv(index=False, lineterminator="\n")


def _serialize_transaction(transaction):
    payload = {column: transaction[column] for column in TRANSACTION_COLUMNS}
    if not pd.isna(payload["date"]):
        payload["date"] = pd.Timestamp(payload["date"]).strftime("%Y-%m-%d")
    return json.dumps(payload, ensure_ascii=False, default=float)


def _read_transaction(conn, transaction_id):
    rows = conn.execute(
        f"SELECT id, {', '.join(TRANSACTION_COLUMNS)} FROM transactions WHERE id = ?",
        [int(transaction_id)],
    ).df()
    if rows.empty:
        raise ValueError(f"Nie znaleziono transakcji o id {transaction_id}")
    return rows.iloc[0]


def _all_transaction_fields(conn):
    return conn.execute(
        f"SELECT id, {', '.join(TRANSACTION_COLUMNS)} FROM transactions ORDER BY date ASC, id ASC"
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

            all_transactions = _all_transaction_fields(conn)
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
            all_transactions = _all_transaction_fields(conn)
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
