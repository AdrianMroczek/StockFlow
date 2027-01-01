import json
import logging
import os
import tempfile
import time
from pathlib import Path

import pandas as pd
import requests
import yfinance as yf
from constants import (
    DEFAULT_CURRENCY,
    MARKET_DOWNLOAD_RETRIES,
    MARKET_HISTORY_PERIOD,
    MARKET_REQUEST_TIMEOUT_SECONDS,
    MARKET_RETRY_DELAY_SECONDS,
    SHARE_TOLERANCE,
    YAHOO_CHART_URL,
    YAHOO_HEADERS,
)
from database import get_all_transactions, list_portfolios
from transaction_rules import (
    BUY,
    DEPOSIT,
    SECURITY_OPERATION_TYPES,
    WITHDRAW,
    cash_change,
    share_change,
    validate_no_oversell,
)

POSITION_COLUMNS = [
    "ticker",
    "shares",
    "average_price",
    "current_price",
    "value",
    "weight_pct",
    "profit_loss",
    "profit_loss_pct",
    "daily_change_pct",
    "is_cash",
    "missing_price",
]
CASH_LABEL = "Gotówka"
BASE_DIR = Path(__file__).parent.parent
MARKET_CACHE_FILE = BASE_DIR / "data" / "market_cache.json"
LOGGER = logging.getLogger(__name__)


def get_available_return_years(history_df):
    if history_df is None or history_df.empty:
        return []
    dates = pd.to_datetime(history_df["date"], errors="coerce")
    values = pd.to_numeric(history_df["portfolio_value"], errors="coerce")
    valid_years = dates.loc[values.notna() & dates.notna()].dt.year.unique().tolist()
    return sorted((int(year) for year in valid_years), reverse=True)


def calculate_year_return(history_df, transactions_df, year, current_year=None):
    if history_df is None or history_df.empty:
        return None
    year = int(year)
    if current_year is None:
        current_year = int(pd.Timestamp.today().year)
    else:
        current_year = int(current_year)

    history = history_df.copy()
    history["date"] = pd.to_datetime(history["date"], errors="coerce").dt.normalize()
    history["portfolio_value"] = pd.to_numeric(
        history["portfolio_value"], errors="coerce"
    )
    history = history.dropna(subset=["date"]).sort_values(by="date")
    if history.empty:
        return None

    year_start = pd.Timestamp(year=year, month=1, day=1)
    year_end = pd.Timestamp(year=year, month=12, day=31)
    year_history = history[
        (history["date"] >= year_start) & (history["date"] <= year_end)
    ]
    if year_history.empty:
        return None

    prior_history = history[history["date"] < year_start]
    if prior_history.empty:
        is_partial_start_year = True
        starting_capital = 0.0
        period_start = pd.Timestamp(year_history["date"].min())
    else:
        is_partial_start_year = False
        prior_valid = prior_history[prior_history["portfolio_value"].notna()]
        starting_capital = (
            float(prior_valid.iloc[-1]["portfolio_value"])
            if not prior_valid.empty
            else float("nan")
        )
        period_start = year_start

    deposits = 0.0
    withdrawals = 0.0
    if transactions_df is not None and not transactions_df.empty:
        tx = transactions_df.copy()
        tx["date"] = pd.to_datetime(tx["date"], errors="coerce").dt.normalize()
        tx_year = tx[(tx["date"] >= year_start) & (tx["date"] <= year_end)]
        tx_types = tx_year["type"].fillna("").astype(str).str.strip().str.upper()
        tx_prices = pd.to_numeric(tx_year["price"], errors="coerce").fillna(0.0)
        deposits = float(tx_prices.loc[tx_types.eq(DEPOSIT)].sum())
        withdrawals = float(tx_prices.loc[tx_types.eq(WITHDRAW)].sum())

    valid_year = year_history[year_history["portfolio_value"].notna()]
    ending_value = (
        float(valid_year.iloc[-1]["portfolio_value"])
        if not valid_year.empty
        else float("nan")
    )

    if pd.isna(starting_capital):
        year_capital = float("nan")
        year_profit = float("nan")
        year_return_pct = float("nan")
    else:
        year_capital = starting_capital + deposits - withdrawals
        if pd.isna(ending_value):
            year_profit = float("nan")
            year_return_pct = float("nan")
        else:
            year_profit = ending_value - year_capital
            year_return_pct = (
                (year_profit / year_capital * 100) if year_capital > 0 else float("nan")
            )

    is_ytd = year >= current_year
    return {
        "year": year,
        "title": f"Zwrot YTD {year}" if is_ytd else f"Zwrot {year}",
        "is_ytd": is_ytd,
        "is_partial_start_year": is_partial_start_year,
        "period_start": period_start.strftime("%Y-%m-%d"),
        "starting_capital": starting_capital,
        "deposits": deposits,
        "withdrawals": withdrawals,
        "year_capital": year_capital,
        "ending_value": ending_value,
        "profit": year_profit,
        "return_pct": year_return_pct,
    }


class MarketDataError(RuntimeError):
    pass


class Portfolio:
    def __init__(self, df_transactions, refresh_prices=True):
        self.transactions = validate_no_oversell(df_transactions)
        security_transactions = self.transactions[
            self.transactions["type"].isin(SECURITY_OPERATION_TYPES)
        ].copy()
        self.tickers = security_transactions["ticker"].unique().tolist()

        today = pd.Timestamp.today().normalize()
        first_transaction_date = (
            self.transactions["date"].min() if not self.transactions.empty else today
        )
        last_transaction_date = (
            self.transactions["date"].max() if not self.transactions.empty else today
        )
        self.start_date = first_transaction_date.strftime("%Y-%m-%d")
        self.history_index = pd.date_range(
            start=first_transaction_date,
            end=max(today, last_transaction_date),
        )
        self.market_errors = {}
        self.cached_tickers = set()
        self.estimated_tickers = set()
        self._market_cache = self._load_market_cache()
        self.market_updated_at = self._load_market_updated_at()
        self.prices = self._load_cached_prices()
        if refresh_prices:
            self.refresh_market_data()

    @staticmethod
    def _load_market_cache():
        try:
            with MARKET_CACHE_FILE.open(encoding="utf-8") as cache_file:
                cache = json.load(cache_file)
            if not isinstance(cache, dict):
                raise ValueError("Cache nie jest obiektem JSON")
            return cache
        except FileNotFoundError:
            return {}
        except (OSError, ValueError, json.JSONDecodeError) as ex:
            LOGGER.warning("Nie udało się odczytać cache notowań: %s", ex)
            return {}

    def _save_market_cache(self):
        MARKET_CACHE_FILE.parent.mkdir(parents=True, exist_ok=True)
        temporary_file = None
        try:
            with tempfile.NamedTemporaryFile(
                mode="w",
                encoding="utf-8",
                dir=MARKET_CACHE_FILE.parent,
                prefix=f"{MARKET_CACHE_FILE.name}.",
                suffix=".tmp",
                delete=False,
            ) as cache_file:
                temporary_file = Path(cache_file.name)
                json.dump(self._market_cache, cache_file, ensure_ascii=False, indent=2)
            os.replace(temporary_file, MARKET_CACHE_FILE)
        except (OSError, TypeError, ValueError) as ex:
            LOGGER.warning("Nie udało się zapisać cache notowań: %s", ex)
        finally:
            if temporary_file is not None:
                temporary_file.unlink(missing_ok=True)

    def _load_market_updated_at(self):
        value = self._market_cache.get("prices_updated_at")
        if not value:
            return None
        try:
            timestamp = pd.Timestamp(value)
            if pd.isna(timestamp):
                return None
            return (
                timestamp.tz_localize("UTC")
                if timestamp.tzinfo is None
                else timestamp.tz_convert("UTC")
            )
        except (TypeError, ValueError):
            LOGGER.warning("Pominięto uszkodzony znacznik aktualizacji cen: %s", value)
            return None

    def _load_cached_prices(self):
        price_cache = self._market_cache.get("prices", {})
        prices = {}
        for ticker in self.tickers:
            records = price_cache.get(ticker, [])
            if not isinstance(records, list) or not records:
                continue
            try:
                frame = pd.DataFrame(records)
                series = (
                    pd.Series(
                        pd.to_numeric(frame["price"], errors="raise").to_numpy(),
                        index=pd.DatetimeIndex(
                            pd.to_datetime(frame["date"], errors="raise")
                        ).normalize(),
                        dtype=float,
                        name=ticker,
                    )
                    .sort_index()
                    .groupby(level=0)
                    .last()
                )
                if not series.empty:
                    prices[ticker] = series
                    self.cached_tickers.add(ticker)
            except (KeyError, TypeError, ValueError) as ex:
                LOGGER.warning("Pominięto uszkodzony cache cen dla %s: %s", ticker, ex)

        if not prices:
            return pd.DataFrame(index=self.history_index)
        return self._prepare_price_frame(prices)

    def _prepare_price_frame(self, prices):
        return (
            pd.DataFrame(prices)
            .reindex(
                index=self.history_index,
                columns=self.tickers,
            )
            .ffill()
            .bfill()
        )

    @staticmethod
    def _run_with_retries(operation, description):
        last_error = None
        for attempt in range(MARKET_DOWNLOAD_RETRIES + 1):
            try:
                return operation()
            except Exception as ex:
                last_error = ex
                if attempt < MARKET_DOWNLOAD_RETRIES:
                    time.sleep(MARKET_RETRY_DELAY_SECONDS * (attempt + 1))
        raise MarketDataError(f"{description}: {last_error}") from last_error

    def _download_history(self, ticker, **kwargs):
        def download():
            data = yf.download(
                ticker,
                progress=False,
                timeout=MARKET_REQUEST_TIMEOUT_SECONDS,
                threads=False,
                **kwargs,
            )
            if data is None or data.empty:
                raise MarketDataError("dostawca nie zwrócił danych")
            if isinstance(data.columns, pd.MultiIndex):
                data = data.xs(ticker, axis=1, level=1)
            return data.copy()

        return self._run_with_retries(
            download, f"Pobieranie notowań {ticker} nie powiodło się"
        )

    def _download_current_price(self, ticker):
        def request_price():
            response = requests.get(
                YAHOO_CHART_URL.format(ticker=ticker),
                headers=YAHOO_HEADERS,
                timeout=MARKET_REQUEST_TIMEOUT_SECONDS,
            )
            response.raise_for_status()
            result = response.json().get("chart", {}).get("result")
            if not result:
                raise MarketDataError("brak aktualnej ceny w odpowiedzi")
            price = float(result[0]["meta"]["regularMarketPrice"])
            if pd.isna(price) or price <= 0:
                raise MarketDataError("nieprawidłowa aktualna cena")
            return price

        return self._run_with_retries(
            request_price, f"Pobieranie aktualnej ceny {ticker} nie powiodło się"
        )

    def _record_market_error(self, ticker, ex):
        message = str(ex)
        self.market_errors[ticker] = message
        LOGGER.warning("%s", message)

    def refresh_market_data(self):
        estimated_columns = list(self.estimated_tickers)
        if estimated_columns:
            self.prices = self.prices.drop(columns=estimated_columns, errors="ignore")
        self.market_errors = {}
        self.cached_tickers = set()
        self.estimated_tickers = set()
        self.prices = self._fetch_and_prepare_prices()
        self.market_updated_at = pd.Timestamp.now("UTC")
        self._market_cache["prices_updated_at"] = self.market_updated_at.isoformat()
        self._save_market_cache()
        return not self.market_errors

    def _transaction_price_fallback(self, ticker):
        trades = self.transactions[
            self.transactions["ticker"].eq(ticker)
            & self.transactions["type"].isin(SECURITY_OPERATION_TYPES)
            & self.transactions["shares"].gt(0)
            & self.transactions["price"].gt(0)
        ][["date", "shares", "price"]].copy()
        if trades.empty:
            return pd.Series(dtype=float, name=ticker)

        trades["date"] = pd.to_datetime(trades["date"]).dt.normalize()
        trades = trades.assign(value=trades["shares"] * trades["price"])
        daily = trades.groupby("date").agg(
            value=("value", "sum"),
            shares=("shares", "sum"),
        )
        observed = daily["value"].div(daily["shares"]).rename(ticker)
        return (
            observed.reindex(self.history_index)
            .interpolate(method="time")
            .ffill()
            .bfill()
            .dropna()
        )

    def _fallback_price_series(self, ticker):
        fallback = self._transaction_price_fallback(ticker)
        if not fallback.empty:
            self.estimated_tickers.add(ticker)
        return fallback

    def _fetch_and_prepare_prices(self):
        if not self.tickers:
            return pd.DataFrame(index=self.history_index)

        prices = {}
        for ticker in self.tickers:
            try:
                history = self._download_history(ticker, start=self.start_date)
                if "Close" not in history:
                    raise MarketDataError("brak kolumny Close")
                series = history["Close"].copy()
                if isinstance(series, pd.DataFrame):
                    series = series.iloc[:, 0].copy()
                series.index = (
                    pd.to_datetime(series.index).tz_localize(None).normalize()
                )
                series = pd.to_numeric(series, errors="coerce").dropna()
                if series.empty:
                    raise MarketDataError("brak poprawnych cen Close")
                try:
                    series.loc[pd.Timestamp.today().normalize()] = (
                        self._download_current_price(ticker)
                    )
                except Exception as ex:
                    self._record_market_error(f"{ticker} (cena bieżąca)", ex)
                prices[ticker] = series
            except Exception as ex:
                self._record_market_error(ticker, ex)
                cached = self.prices.get(ticker) if ticker in self.prices else None
                if cached is not None and cached.dropna().any():
                    prices[ticker] = cached.dropna().copy()
                    self.cached_tickers.add(ticker)
                else:
                    fallback = self._fallback_price_series(ticker)
                    if not fallback.empty:
                        prices[ticker] = fallback

        if prices:
            prepared = self._prepare_price_frame(prices)
            fresh_prices = {
                ticker: series
                for ticker, series in prices.items()
                if ticker not in self.estimated_tickers
            }
            if fresh_prices:
                self._market_cache["prices"] = {
                    ticker: [
                        {"date": index.strftime("%Y-%m-%d"), "price": float(price)}
                        for index, price in series.dropna().items()
                    ]
                    for ticker, series in fresh_prices.items()
                }
            return prepared
        return pd.DataFrame(index=self.history_index)

    def _get_free_cash_history(self):
        available_cash = pd.Series(0.0, index=self.history_index)
        for _, row in self.transactions.iterrows():
            t_date = pd.Timestamp(row["date"]).normalize()
            if t_date in available_cash.index:
                available_cash.loc[t_date] += cash_change(row)
        return available_cash.cumsum()

    def _get_sold_tickers(self):
        if self.transactions.empty:
            return []
        sold_tickers = (
            self.transactions[self.transactions["type"] == "SELL"]["ticker"]
            .unique()
            .tolist()
        )
        return sold_tickers

    def _calculate_position_ledger(self, ticker):
        if self.transactions.empty:
            return {
                "shares": 0.0,
                "total_cost": 0.0,
                "average_price": 0.0,
                "realized_profit_loss": 0.0,
            }

        ticker_transactions = self.transactions[
            (self.transactions["ticker"] == ticker)
            & self.transactions["type"].isin(SECURITY_OPERATION_TYPES)
        ].sort_values(by="date", kind="stable")

        shares = 0.0
        total_cost = 0.0
        realized_profit_loss = 0.0

        for _, daily_transactions in ticker_transactions.groupby("date", sort=True):
            # Preserve entry order within the day unless a SELL precedes its covering BUY.
            ordered_rows = list(daily_transactions.itertuples(index=False))
            running_shares = shares
            needs_buys_first = False
            for row in ordered_rows:
                running_shares += (
                    float(row.shares) if row.type == BUY else -float(row.shares)
                )
                if running_shares < -SHARE_TOLERANCE:
                    needs_buys_first = True
                    break
            if needs_buys_first:
                ordered_rows = sorted(
                    ordered_rows, key=lambda row: 0 if row.type == BUY else 1
                )

            for row in ordered_rows:
                qty = float(row.shares)
                price = float(row.price)
                commission = float(row.commission)
                if row.type == BUY:
                    shares += qty
                    total_cost += qty * price + commission
                else:
                    average_price = (
                        total_cost / shares if shares > SHARE_TOLERANCE else 0.0
                    )
                    proceeds = qty * price - commission
                    if qty >= shares - SHARE_TOLERANCE:
                        cost_removed = total_cost
                        shares = 0.0
                        total_cost = 0.0
                    else:
                        cost_removed = qty * average_price
                        shares -= qty
                        total_cost = max(total_cost - cost_removed, 0.0)
                    realized_profit_loss += proceeds - cost_removed

        average_price = total_cost / shares if shares > SHARE_TOLERANCE else 0.0
        return {
            "shares": shares,
            "total_cost": total_cost,
            "average_price": average_price,
            "realized_profit_loss": realized_profit_loss,
        }

    def get_position_cost(self, ticker):
        ledger = self._calculate_position_ledger(ticker)
        return {
            "shares": ledger["shares"],
            "total_cost": ledger["total_cost"],
            "average_price": ledger["average_price"],
        }

    def _get_profit_loss(self, ticker):
        if ticker not in self.tickers:
            raise ValueError(f"Ticker '{ticker}' not found in the portfolio.")
        return self._calculate_position_ledger(ticker)["realized_profit_loss"]

    def get_trades_profit_loss_ranking(self):
        closed_trades = self._get_sold_tickers()
        if not closed_trades:
            return pd.DataFrame(columns=["ticker", "profit_loss"])
        trades_profit_loss = []
        for ticker in closed_trades:
            profit_loss = self._get_profit_loss(ticker)
            trades_profit_loss.append({"ticker": ticker, "profit_loss": profit_loss})
        trades_profit_loss_df = pd.DataFrame(trades_profit_loss)
        trades_profit_loss_df = trades_profit_loss_df.sort_values(
            by="profit_loss", ascending=False
        ).reset_index(drop=True)
        return trades_profit_loss_df

    def _load_cached_ohlc(self, ticker):
        records = self._market_cache.get("ohlc", {}).get(ticker, [])
        if not isinstance(records, list) or not records:
            return pd.DataFrame()
        try:
            frame = pd.DataFrame(records)
            frame.index = pd.DatetimeIndex(
                pd.to_datetime(frame.pop("date"), errors="raise")
            ).normalize()
            required = ["Open", "High", "Low", "Close"]
            if not set(required).issubset(frame.columns):
                raise ValueError("brak wymaganych kolumn OHLC")
            columns = [*required, "Volume"] if "Volume" in frame.columns else required
            frame = frame[columns].apply(pd.to_numeric, errors="coerce").copy()
            return frame.dropna(subset=required, how="all")
        except (KeyError, TypeError, ValueError) as ex:
            self._record_market_error(f"{ticker} (cache OHLC)", ex)
            return pd.DataFrame()

    def refresh_ticker_history_ohlc(self, ticker):
        if ticker not in self.tickers:
            raise ValueError(f"Ticker '{ticker}' not found in the portfolio.")
        try:
            ohlc_data = self._download_history(
                ticker, period=MARKET_HISTORY_PERIOD
            ).copy()
            required = ["Open", "High", "Low", "Close"]
            missing = [column for column in required if column not in ohlc_data]
            if missing:
                raise MarketDataError(f"brak kolumn OHLC: {', '.join(missing)}")
            ohlc_data.index = (
                pd.to_datetime(ohlc_data.index).tz_localize(None).normalize()
            )
            columns = (
                [*required, "Volume"] if "Volume" in ohlc_data.columns else required
            )
            ohlc_data = ohlc_data[columns].apply(pd.to_numeric, errors="coerce").copy()
            close = ohlc_data["Close"].ffill().bfill()
            ohlc_data = ohlc_data.assign(
                Close=close,
                Open=ohlc_data["Open"].fillna(close),
                High=ohlc_data["High"].fillna(close),
                Low=ohlc_data["Low"].fillna(close),
            )
            ohlc_data = ohlc_data.dropna(subset=required)
            if ohlc_data.empty:
                raise MarketDataError("dostawca zwrócił pusty zestaw OHLC")
            records = [
                {
                    "date": index.strftime("%Y-%m-%d"),
                    **{
                        column: None if pd.isna(value) else float(value)
                        for column, value in row.items()
                    },
                }
                for index, row in ohlc_data.iterrows()
            ]
            self._market_cache.setdefault("ohlc", {})[ticker] = records
            self._market_cache.setdefault("ohlc_updated_at", {})[ticker] = (
                pd.Timestamp.now("UTC").isoformat()
            )
            self._save_market_cache()
            self.market_errors.pop(f"{ticker} (OHLC)", None)
            return ohlc_data
        except Exception as ex:
            self._record_market_error(f"{ticker} (OHLC)", ex)
            return self._load_cached_ohlc(ticker)

    def get_ticker_history_ohlc(self, ticker):
        return self._load_cached_ohlc(ticker).copy()

    @property
    def has_open_holdings(self):
        for ticker in self.tickers:
            ticker_transactions = self.transactions[
                (self.transactions["ticker"] == ticker)
                & self.transactions["type"].isin(SECURITY_OPERATION_TYPES)
            ]
            shares = sum(share_change(row) for _, row in ticker_transactions.iterrows())
            if shares > SHARE_TOLERANCE:
                return True
        return False

    @property
    def market_status(self):
        if self.estimated_tickers:
            tickers = ", ".join(sorted(self.estimated_tickers))
            return f"Brak notowań rynkowych dla: {tickers}. Wykres używa szacunku z cen transakcyjnych."
        if not self.market_errors:
            return None
        if not self.has_open_holdings:
            return "Nie udało się zaktualizować historii cen, ale brak otwartych pozycji nie wpływa na bieżącą wycenę."
        if self.prices.notna().to_numpy().any():
            cache_suffix = " z pamięci podręcznej" if self.cached_tickers else ""
            return f"Błąd aktualizacji rynku. Wyświetlane są ostatnie dostępne notowania{cache_suffix}."
        return "Nie udało się pobrać notowań rynku. Wycena portfela jest niedostępna."

    def get_portfolio_history(self):
        if self.transactions.empty:
            return pd.DataFrame(
                columns=[
                    "date",
                    "portfolio_value",
                    "invested_capital",
                    "profit",
                    "available_funds",
                ]
            )
        shares_history = pd.DataFrame(
            0.0, index=self.history_index, columns=self.tickers
        )
        security_transactions = self.transactions[
            self.transactions["type"].isin(SECURITY_OPERATION_TYPES)
        ]
        for _, row in security_transactions.iterrows():
            t_date = pd.Timestamp(row["date"]).normalize()
            if t_date in shares_history.index:
                shares_history.loc[t_date, row["ticker"]] += share_change(row)

        shares_history = shares_history.cumsum()
        prices = self.prices.reindex(index=self.history_index, columns=self.tickers)
        missing_prices = (shares_history.abs() > SHARE_TOLERANCE) & (
            ~prices.notna() | (prices <= 0)
        )
        prices = prices.fillna(0.0)
        total_stock_value = (shares_history * prices).sum(axis=1)
        has_missing_prices = missing_prices.any(axis=1)

        capital_flows = pd.Series(0.0, index=self.history_index)
        for _, row in self.transactions.iterrows():
            if row["type"] == DEPOSIT:
                change = float(row["price"])
            elif row["type"] == WITHDRAW:
                change = -float(row["price"])
            else:
                continue
            c_date = pd.Timestamp(row["date"]).normalize()
            if c_date in capital_flows.index:
                capital_flows.loc[c_date] += change
        invested_capital = capital_flows.cumsum()
        available_funds = self._get_free_cash_history()
        portfolio_value = total_stock_value + available_funds
        profit = portfolio_value - invested_capital
        portfolio_value.loc[has_missing_prices] = float("nan")
        profit.loc[has_missing_prices] = float("nan")

        return pd.DataFrame(
            {
                "date": self.history_index,
                "portfolio_value": portfolio_value,
                "invested_capital": invested_capital,
                "profit": profit,
                "available_funds": available_funds,
            }
        ).reset_index(drop=True)

    def _get_latest_price_and_daily_change(self, ticker):
        if ticker not in self.prices.columns:
            return None, None
        series = pd.to_numeric(self.prices[ticker], errors="coerce").dropna()
        series = series[series > 0]
        if series.empty:
            return None, None
        current_price = float(series.iloc[-1])
        # Use weekday closes when available so weekend forward-fills do not mask Friday's move.
        reference = series[series.index.day_of_week < 5]
        if len(reference) < 2:
            reference = series
        if len(reference) < 2:
            return current_price, None
        previous_price = float(reference.iloc[-2])
        daily_change_pct = (
            (current_price - previous_price) / previous_price * 100
            if previous_price > 0
            else None
        )
        return current_price, daily_change_pct

    def get_positions(self):
        rows = []
        nan = float("nan")

        for ticker in self.tickers:
            cost = self.get_position_cost(ticker)
            shares = cost["shares"]
            if shares <= SHARE_TOLERANCE:
                continue
            average_price = cost["average_price"]
            total_cost = cost["total_cost"]
            current_price, daily_change_pct = self._get_latest_price_and_daily_change(
                ticker
            )
            if current_price is None:
                rows.append(
                    {
                        "ticker": ticker,
                        "shares": shares,
                        "average_price": average_price,
                        "current_price": nan,
                        "value": nan,
                        "weight_pct": nan,
                        "profit_loss": nan,
                        "profit_loss_pct": nan,
                        "daily_change_pct": nan,
                        "is_cash": False,
                        "missing_price": True,
                    }
                )
                continue

            value = shares * current_price
            profit_loss = value - total_cost
            profit_loss_pct = (
                (profit_loss / total_cost) * 100 if total_cost > 0 else nan
            )
            rows.append(
                {
                    "ticker": ticker,
                    "shares": shares,
                    "average_price": average_price,
                    "current_price": current_price,
                    "value": value,
                    "weight_pct": nan,
                    "profit_loss": profit_loss,
                    "profit_loss_pct": profit_loss_pct,
                    "daily_change_pct": (
                        daily_change_pct if daily_change_pct is not None else nan
                    ),
                    "is_cash": False,
                    "missing_price": False,
                }
            )

        cash_history = self._get_free_cash_history()
        available_funds = (
            float(cash_history.iloc[-1]) if not cash_history.empty else 0.0
        )
        if available_funds > 0:
            rows.append(
                {
                    "ticker": CASH_LABEL,
                    "shares": nan,
                    "average_price": nan,
                    "current_price": nan,
                    "value": available_funds,
                    "weight_pct": nan,
                    "profit_loss": nan,
                    "profit_loss_pct": nan,
                    "daily_change_pct": nan,
                    "is_cash": True,
                    "missing_price": False,
                }
            )

        if not rows:
            return pd.DataFrame(columns=POSITION_COLUMNS)

        positions = pd.DataFrame(rows, columns=POSITION_COLUMNS)
        total_value = float(positions["value"].sum(min_count=1))
        if not pd.isna(total_value) and total_value > 0:
            priced_mask = positions["value"].notna()
            positions.loc[priced_mask, "weight_pct"] = (
                positions.loc[priced_mask, "value"] / total_value * 100
            )

        positions = positions.sort_values(
            by=["is_cash", "missing_price", "value", "ticker"],
            ascending=[True, True, False, True],
            na_position="last",
        ).reset_index(drop=True)
        return positions

    def get_current_composition(self):
        latest_prices = (
            self.prices.iloc[-1] if not self.prices.empty else pd.Series(dtype=float)
        )
        current_shares = {}
        for ticker in self.tickers:
            ticker_transactions = self.transactions[
                (self.transactions["ticker"] == ticker)
                & self.transactions["type"].isin(SECURITY_OPERATION_TYPES)
            ]
            current_shares[ticker] = sum(
                share_change(row) for _, row in ticker_transactions.iterrows()
            )

        composition = []
        has_unpriced_holding = False
        for ticker, shares in current_shares.items():
            if shares > SHARE_TOLERANCE:
                price = float(latest_prices.get(ticker, 0.0))
                if pd.isna(price) or price <= 0:
                    has_unpriced_holding = True
                    continue
                composition.append(
                    {
                        "ticker": ticker,
                        "shares": shares,
                        "price": price,
                        "value": shares * price,
                    }
                )

        if has_unpriced_holding:
            return pd.DataFrame(
                columns=["ticker", "shares", "price", "value", "percentage"]
            )

        available_funds = float(self._get_free_cash_history().iloc[-1])
        if available_funds > 0:
            composition.append(
                {
                    "ticker": DEFAULT_CURRENCY,
                    "shares": available_funds,
                    "price": 1.0,
                    "value": available_funds,
                }
            )

        comp_df = pd.DataFrame(composition)
        if comp_df.empty:
            return pd.DataFrame(
                columns=["ticker", "shares", "price", "value", "percentage"]
            )
        total_val = comp_df["value"].sum()
        comp_df["percentage"] = (
            (comp_df["value"] / total_val) * 100 if total_val else 0.0
        )
        return comp_df


if __name__ == "__main__":
    portfolios = list_portfolios()
    if portfolios.empty:
        raise SystemExit("Brak portfeli w bazie danych")
    df_transactions = get_all_transactions(int(portfolios.iloc[0]["id"]))
    portfolio = Portfolio(df_transactions)
    print("--- HISTORIA PORTFELA ---")
    print(portfolio.get_portfolio_history().tail())
    print("\n--- AKTUALNY SKŁAD ---")
    print(portfolio.get_current_composition())
