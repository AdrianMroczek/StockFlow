import numpy as np
import pandas as pd

from constants import DEFAULT_CURRENCY, SHARE_TOLERANCE

BUY = "BUY"
SELL = "SELL"
DEPOSIT = "DEPOSIT"
WITHDRAW = "WITHDRAW"
DIVIDEND = "DIVIDEND"
SUPPORTED_OPERATION_TYPES = frozenset({BUY, SELL, DEPOSIT, WITHDRAW, DIVIDEND})
SECURITY_OPERATION_TYPES = frozenset({BUY, SELL})
CASH_OPERATION_TYPES = frozenset({DEPOSIT, WITHDRAW, DIVIDEND})
REQUIRED_COLUMNS = (
    "date",
    "ticker",
    "type",
    "shares",
    "price",
    "currency",
    "commission",
)


def prepare_transactions(transactions):
    if transactions is None:
        return pd.DataFrame(columns=REQUIRED_COLUMNS)
    if transactions.empty:
        return pd.DataFrame(columns=REQUIRED_COLUMNS)

    missing_columns = [
        column for column in REQUIRED_COLUMNS if column not in transactions.columns
    ]
    if missing_columns:
        raise ValueError(f"Brak wymaganych kolumn: {', '.join(missing_columns)}")

    prepared = transactions[list(REQUIRED_COLUMNS)].copy()
    prepared["type"] = prepared["type"].fillna("").astype(str).str.strip().str.upper()
    prepared["ticker"] = (
        prepared["ticker"].fillna("").astype(str).str.strip().str.upper()
    )
    prepared["currency"] = (
        prepared["currency"]
        .fillna(DEFAULT_CURRENCY)
        .astype(str)
        .str.strip()
        .str.upper()
    )
    prepared["date"] = pd.to_datetime(prepared["date"], errors="raise").dt.normalize()
    if prepared["date"].isna().any():
        raise ValueError("Operacja wymaga daty")
    future_dates = prepared["date"] > pd.Timestamp.today().normalize()
    if future_dates.any():
        raise ValueError("Data transakcji nie może być z przyszłości")

    prepared["commission"] = prepared["commission"].fillna(0.0)
    prepared.loc[prepared["type"].isin(CASH_OPERATION_TYPES), "shares"] = 0.0
    for column in ("shares", "price", "commission"):
        prepared[column] = pd.to_numeric(prepared[column], errors="raise").astype(float)
        if not np.isfinite(prepared[column]).all():
            raise ValueError(
                f"Kolumna '{column}' zawiera wartość niebędącą liczbą skończoną"
            )

    unsupported = sorted(set(prepared["type"]) - SUPPORTED_OPERATION_TYPES)
    if unsupported:
        raise ValueError(f"Nieobsługiwany typ operacji: {', '.join(unsupported)}")

    invalid_security_tickers = prepared["type"].isin(SECURITY_OPERATION_TYPES) & (
        prepared["ticker"].eq("") | prepared["ticker"].eq(DEFAULT_CURRENCY)
    )
    if invalid_security_tickers.any():
        raise ValueError(
            "Operacje BUY i SELL wymagają symbolu instrumentu innego niż PLN"
        )

    invalid_quantities = prepared["type"].isin(SECURITY_OPERATION_TYPES) & (
        prepared["shares"] <= 0
    )
    if invalid_quantities.any():
        raise ValueError("Operacje BUY i SELL wymagają dodatniej liczby akcji")

    if (prepared["price"] < 0).any() or (prepared["commission"] < 0).any():
        raise ValueError("Cena i prowizja nie mogą być ujemne")

    prepared.loc[prepared["type"].isin({DEPOSIT, WITHDRAW}), "ticker"] = (
        DEFAULT_CURRENCY
    )
    prepared.loc[
        prepared["type"].eq(DIVIDEND) & prepared["ticker"].eq(""), "ticker"
    ] = DEFAULT_CURRENCY
    return prepared


def share_change(transaction):
    operation = transaction["type"]
    if operation == BUY:
        return float(transaction["shares"])
    if operation == SELL:
        return -float(transaction["shares"])
    if operation in CASH_OPERATION_TYPES:
        return 0.0
    raise ValueError(f"Nieobsługiwany typ operacji: {operation}")


def cash_change(transaction):
    operation = transaction["type"]
    if operation in {DEPOSIT, DIVIDEND}:
        return float(transaction["price"])
    if operation == WITHDRAW:
        return -float(transaction["price"])
    if operation == BUY:
        return -(
            float(transaction["shares"]) * float(transaction["price"])
            + float(transaction["commission"])
        )
    if operation == SELL:
        return float(transaction["shares"]) * float(transaction["price"]) - float(
            transaction["commission"]
        )
    raise ValueError(f"Nieobsługiwany typ operacji: {operation}")


def validate_no_oversell(transactions):
    prepared = prepare_transactions(transactions)
    security_transactions = prepared[prepared["type"].isin(SECURITY_OPERATION_TYPES)]
    holdings = {}

    for _, daily_transactions in security_transactions.groupby(
        ["date", "ticker"], sort=True
    ):
        bought = daily_transactions.loc[
            daily_transactions["type"].eq(BUY), "shares"
        ].sum()
        sold = daily_transactions.loc[
            daily_transactions["type"].eq(SELL), "shares"
        ].sum()
        ticker = daily_transactions.iloc[0]["ticker"]
        remaining = holdings.get(ticker, 0.0) + float(bought) - float(sold)
        if remaining < -SHARE_TOLERANCE:
            date = daily_transactions.iloc[0]["date"].strftime("%Y-%m-%d")
            raise ValueError(
                f"Sprzedaż ponad stan dla {ticker}: dostępne {holdings.get(ticker, 0.0) + float(bought):g}, "
                f"sprzedawane {float(sold):g} w dniu {date}"
            )
        holdings[ticker] = remaining

    return prepared
