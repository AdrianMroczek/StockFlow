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
    DEPOSIT,
    SECURITY_OPERATION_TYPES,
    WITHDRAW,
    cash_change,
    share_change,
    validate_no_oversell,
)

BASE_DIR = Path(__file__).parent.parent
MARKET_CACHE_FILE = BASE_DIR / "data" / "market_cache.json"
LOGGER = logging.getLogger(__name__)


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

    def _get_average_buy_price(self, ticker):
        buys = self.transactions[
            (self.transactions["ticker"] == ticker)
            & (self.transactions["type"] == "BUY")
        ]
        if not buys.empty:
            total_cost = (buys["shares"] * buys["price"]).sum() + buys[
                "commission"
            ].sum()
            total_shares = buys["shares"].sum()
            return total_cost / total_shares if total_shares > 0 else 0.0
        return 0.0

    def _get_profit_loss(self, ticker):
        if ticker not in self.tickers:
            raise ValueError(f"Ticker '{ticker}' not found in the portfolio.")
        avg_buy_price = self._get_average_buy_price(ticker)
        sells = self.transactions[
            (self.transactions["ticker"] == ticker)
            & (self.transactions["type"] == "SELL")
        ]
        net_profit_loss = 0
        for _, sell_row in sells.iterrows():
            sell_value = sell_row["shares"] * sell_row["price"] - sell_row["commission"]
            sold_shares = sell_row["shares"]
            net_profit_loss += sell_value - (sold_shares * avg_buy_price)
        return net_profit_loss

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
            frame = frame[required].apply(pd.to_numeric, errors="coerce").copy()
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
            ohlc_data = ohlc_data[required].apply(pd.to_numeric, errors="coerce").copy()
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
                {"date": index.strftime("%Y-%m-%d"), **row.to_dict()}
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
