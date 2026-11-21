import duckdb
import pandas as pd
from pathlib import Path

from transaction_rules import prepare_transactions, validate_no_oversell

BASE_DIR = Path(__file__).parent.parent
DB_FILE = str(BASE_DIR / 'data' / 'stockflow.duckdb')

def get_connection():
    return duckdb.connect(DB_FILE)

def init_db():
    conn = get_connection()
    conn.execute("CREATE SEQUENCE IF NOT EXISTS seq_transactions_id;")
    conn.execute("""CREATE TABLE IF NOT EXISTS transactions (
    id INTEGER DEFAULT nextval('seq_transactions_id') PRIMARY KEY,
    date DATE NOT NULL,
    ticker VARCHAR NOT NULL,
    type VARCHAR NOT NULL,
    shares DOUBLE DEFAULT 0.0,
    price DOUBLE DEFAULT 0.0,
    currency VARCHAR DEFAULT 'PLN',
    commission DOUBLE DEFAULT 0.0
        );""")
    conn.close()

def add_transactions(date, ticker, type_, shares, price, currency='PLN', commission=0.0):
    transaction = pd.DataFrame([{
        'date': date,
        'ticker': ticker,
        'type': type_,
        'shares': shares,
        'price': price,
        'currency': currency,
        'commission': commission,
    }])
    add_transactions_df(transaction)


def add_transactions_df(df):
    new_transactions = prepare_transactions(df)
    if new_transactions.empty:
        return

    init_db()
    conn = get_connection()
    try:
        existing = conn.execute(
            "SELECT date, ticker, type, shares, price, currency, commission FROM transactions"
        ).df()
        validate_no_oversell(pd.concat([existing, new_transactions], ignore_index=True))
        conn.execute(
            "INSERT INTO transactions "
            "SELECT nextval('seq_transactions_id'), date, ticker, type, shares, price, currency, commission "
            "FROM new_transactions"
        )
    finally:
        conn.close()

def get_all_transactions():
    init_db()
    conn = get_connection()
    df = conn.execute("SELECT * FROM transactions ORDER BY date ASC").df()
    conn.close()
    return df

if __name__ == '__main__':
    init_db()
    print("Baza danych została zainicjalizowana pomyślnie.")

