import io
import json
import os
import sys
import tempfile
import unittest
from pathlib import Path
from unittest.mock import Mock, patch

import pandas as pd

APP_DIR = Path(__file__).resolve().parents[1] / "app"
sys.path.insert(0, str(APP_DIR))

import database  # noqa: E402
import portfolio as portfolio_module  # noqa: E402
from portfolio import MarketDataError, Portfolio  # noqa: E402
from ui.forms import (  # noqa: E402
    filter_transactions,
    normalize_transaction_form_values,
    transaction_field_config,
)
from ui.grids import build_transactions_grid_rows  # noqa: E402

COLUMNS = ["date", "ticker", "type", "shares", "price", "currency", "commission"]


def transactions(rows):
    return pd.DataFrame(rows, columns=COLUMNS)


def default_portfolio_id():
    return int(database.list_portfolios().iloc[0]["id"])


class PortfolioTransactionTests(unittest.TestCase):
    def setUp(self):
        self.cache_directory = tempfile.TemporaryDirectory()
        self.addCleanup(self.cache_directory.cleanup)
        cache_path = Path(self.cache_directory.name) / "market_cache.json"
        cache_patcher = patch.object(portfolio_module, "MARKET_CACHE_FILE", cache_path)
        cache_patcher.start()
        self.addCleanup(cache_patcher.stop)

    @staticmethod
    def fake_prices(portfolio):
        return pd.DataFrame(
            {ticker: 100.0 for ticker in portfolio.tickers},
            index=portfolio.history_index,
        )

    def test_cash_only_portfolio_has_history_and_composition(self):
        source = transactions(
            [
                ("2026-01-01", "PLN", "DEPOSIT", None, 1000, "PLN", None),
                ("2026-01-02", "PLN", "DIVIDEND", 50, 25, "PLN", 0),
                ("2026-01-03", "PLN", "WITHDRAW", None, 100, "PLN", None),
            ]
        )

        with patch.object(Portfolio, "_fetch_and_prepare_prices", self.fake_prices):
            portfolio = Portfolio(source)

        history = portfolio.get_portfolio_history()
        self.assertEqual(float(history.iloc[-1]["portfolio_value"]), 925.0)
        self.assertEqual(float(history.iloc[-1]["available_funds"]), 925.0)
        self.assertEqual(float(history.iloc[-1]["invested_capital"]), 900.0)
        composition = portfolio.get_current_composition()
        self.assertEqual(composition.iloc[0]["ticker"], "PLN")
        self.assertEqual(float(composition.iloc[0]["value"]), 925.0)

    def test_dividend_changes_cash_without_changing_share_count(self):
        source = transactions(
            [
                ("2026-01-01", "PLN", "DEPOSIT", 0, 1000, "PLN", 0),
                ("2026-01-02", "AAA.WA", "BUY", 2, 100, "PLN", 0),
                ("2026-01-03", "AAA.WA", "DIVIDEND", 999, 25, "PLN", 0),
            ]
        )

        with patch.object(Portfolio, "_fetch_and_prepare_prices", self.fake_prices):
            portfolio = Portfolio(source)

        composition = portfolio.get_current_composition().set_index("ticker")
        self.assertEqual(float(composition.loc["AAA.WA", "shares"]), 2.0)
        self.assertEqual(float(composition.loc["PLN", "value"]), 825.0)

    def test_unsupported_operation_and_oversell_are_rejected(self):
        unsupported = transactions(
            [
                ("2026-01-01", "AAA.WA", "FEE", 1, 10, "PLN", 0),
            ]
        )
        with self.assertRaisesRegex(ValueError, "Nieobsługiwany typ"):
            Portfolio(unsupported)

        oversell = transactions(
            [
                ("2026-01-01", "AAA.WA", "BUY", 1, 10, "PLN", 0),
                ("2026-01-02", "AAA.WA", "SELL", 2, 10, "PLN", 0),
            ]
        )
        with self.assertRaisesRegex(ValueError, "Sprzedaż ponad stan"):
            Portfolio(oversell)

    def test_database_does_not_store_oversell(self):
        with tempfile.TemporaryDirectory() as temp_dir:
            original_db_file = database.DB_FILE
            database.DB_FILE = os.path.join(temp_dir, "test.duckdb")
            try:
                portfolio_id = default_portfolio_id()
                database.add_transactions(
                    "2026-01-01", "AAA.WA", "BUY", 1, 10, portfolio_id=portfolio_id
                )
                with self.assertRaisesRegex(ValueError, "Sprzedaż ponad stan"):
                    database.add_transactions(
                        "2026-01-02",
                        "AAA.WA",
                        "SELL",
                        2,
                        10,
                        portfolio_id=portfolio_id,
                    )
                self.assertEqual(len(database.get_all_transactions(portfolio_id)), 1)
            finally:
                database.DB_FILE = original_db_file

    def test_database_creates_missing_data_directory(self):
        with tempfile.TemporaryDirectory() as temp_dir:
            original_db_file = database.DB_FILE
            database.DB_FILE = str(Path(temp_dir) / "missing" / "stockflow.duckdb")
            try:
                database.init_db()
                self.assertTrue(Path(database.DB_FILE).parent.is_dir())
                self.assertTrue(Path(database.DB_FILE).is_file())
            finally:
                database.DB_FILE = original_db_file

    def test_transaction_exports_are_versioned_and_round_trip_as_csv(self):
        with tempfile.TemporaryDirectory() as temp_dir:
            original_db_file = database.DB_FILE
            source_db = Path(temp_dir) / "source" / "stockflow.duckdb"
            target_db = Path(temp_dir) / "target" / "stockflow.duckdb"
            database.DB_FILE = str(source_db)
            try:
                portfolio_id = default_portfolio_id()
                empty_payload = json.loads(
                    database.export_transactions_json(portfolio_id)
                )
                empty_csv = pd.read_csv(
                    io.StringIO(database.export_transactions_csv(portfolio_id))
                )
                self.assertEqual(empty_payload["transactions"], [])
                self.assertTrue(empty_csv.empty)
                self.assertIn("schema_version", empty_csv.columns)

                database.add_transactions(
                    "2026-01-01",
                    "SPÓŁKA.WA",
                    "BUY",
                    2,
                    10,
                    commission=1,
                    portfolio_id=portfolio_id,
                )
                csv_content = database.export_transactions_csv(portfolio_id)
                payload = json.loads(database.export_transactions_json(portfolio_id))

                self.assertEqual(
                    payload["schema_version"], database.EXPORT_SCHEMA_VERSION
                )
                self.assertIn("exported_at", payload)
                self.assertEqual(payload["transactions"][0]["date"], "2026-01-01")
                self.assertEqual(payload["transactions"][0]["ticker"], "SPÓŁKA.WA")
                self.assertNotIn("id", payload["transactions"][0])

                exported_csv = pd.read_csv(io.StringIO(csv_content))
                self.assertEqual(
                    set(exported_csv["schema_version"]),
                    {database.EXPORT_SCHEMA_VERSION},
                )
                self.assertNotIn("id", exported_csv.columns)
                self.assertIn("SPÓŁKA.WA", csv_content)

                database.DB_FILE = str(target_db)
                target_portfolio_id = default_portfolio_id()
                database.add_transactions_df(exported_csv, target_portfolio_id)
                restored = database.get_all_transactions(target_portfolio_id)
                self.assertEqual(restored["ticker"].tolist(), ["SPÓŁKA.WA"])
                self.assertEqual(float(restored.iloc[0]["commission"]), 1.0)
            finally:
                database.DB_FILE = original_db_file

    def test_future_transaction_is_rejected(self):
        future = (pd.Timestamp.today().normalize() + pd.Timedelta(days=1)).strftime(
            "%Y-%m-%d"
        )
        source = transactions(
            [
                (future, "PLN", "DEPOSIT", None, 1000, "PLN", None),
            ]
        )
        with self.assertRaisesRegex(ValueError, "przyszłości"):
            Portfolio(source)

    def test_missing_quotes_leave_valuation_and_composition_unavailable(self):
        source = transactions(
            [
                ("2026-01-01", "PLN", "DEPOSIT", None, 1000, "PLN", None),
                ("2026-01-02", "AAA.WA", "BUY", 2, 100, "PLN", 0),
            ]
        )

        with patch.object(
            Portfolio,
            "_fetch_and_prepare_prices",
            lambda portfolio: pd.DataFrame(index=portfolio.history_index),
        ):
            portfolio = Portfolio(source)

        history = portfolio.get_portfolio_history()
        self.assertTrue(pd.isna(history.iloc[-1]["portfolio_value"]))
        self.assertTrue(portfolio.get_current_composition().empty)

    def test_fully_liquidated_portfolio_is_not_an_outage(self):
        source = transactions(
            [
                ("2026-01-01", "AAA.WA", "BUY", 1, 10, "PLN", 0),
                ("2026-01-02", "AAA.WA", "SELL", 1, 10, "PLN", 0),
            ]
        )
        with patch.object(Portfolio, "_fetch_and_prepare_prices", self.fake_prices):
            portfolio = Portfolio(source)

        self.assertFalse(portfolio.has_open_holdings)
        self.assertTrue(portfolio.get_current_composition().empty)

    def test_market_download_retries_and_uses_timeout(self):
        source = transactions(
            [
                ("2026-01-01", "AAA.WA", "BUY", 1, 10, "PLN", 0),
            ]
        )
        history = pd.DataFrame(
            {"Close": [10.0]},
            index=pd.DatetimeIndex(["2026-01-01"]),
        )
        portfolio = Portfolio(source, refresh_prices=False)

        with patch.object(
            portfolio_module.yf,
            "download",
            side_effect=[RuntimeError("timeout"), history],
        ) as download:
            with patch.object(portfolio_module.time, "sleep"):
                result = portfolio._download_history("AAA.WA", start="2026-01-01")

        self.assertEqual(len(result), 1)
        self.assertEqual(download.call_count, 2)
        self.assertIn("timeout", download.call_args.kwargs)

    def test_cached_prices_survive_market_outage(self):
        source = transactions(
            [
                ("2026-01-01", "AAA.WA", "BUY", 1, 10, "PLN", 0),
            ]
        )
        cache = {
            "prices": {
                "AAA.WA": [
                    {"date": "2026-01-01", "price": 10.0},
                ]
            }
        }
        with tempfile.TemporaryDirectory() as temp_dir:
            cache_file = Path(temp_dir) / "market_cache.json"
            cache_file.write_text(json.dumps(cache), encoding="utf-8")
            with patch.object(portfolio_module, "MARKET_CACHE_FILE", cache_file):
                portfolio = Portfolio(source, refresh_prices=False)
                with patch.object(
                    portfolio,
                    "_download_history",
                    side_effect=MarketDataError("offline"),
                ):
                    portfolio.refresh_market_data()

                self.assertGreater(portfolio.prices.loc[:, "AAA.WA"].notna().sum(), 0)
                self.assertIn("AAA.WA", portfolio.market_errors)
                self.assertIn("pamięci podręcznej", portfolio.market_status)
                self.assertFalse(portfolio.get_current_composition().empty)

    def test_delisted_ticker_uses_transaction_price_fallback_in_history(self):
        source = transactions(
            [
                ("2026-01-01", "PLN", "DEPOSIT", 0, 100, "PLN", 0),
                ("2026-01-02", "RAE.WA", "BUY", 10, 2.0, "PLN", 0),
                ("2026-01-06", "RAE.WA", "SELL", 10, 3.0, "PLN", 0),
            ]
        )
        portfolio = Portfolio(source, refresh_prices=False)
        with patch.object(
            portfolio, "_download_history", side_effect=MarketDataError("delisted")
        ):
            portfolio.refresh_market_data()

        january_fourth = portfolio.prices.loc[pd.Timestamp("2026-01-04"), "RAE.WA"]
        history = portfolio.get_portfolio_history().set_index("date")
        self.assertAlmostEqual(float(january_fourth), 2.5)
        self.assertFalse(
            pd.isna(history.loc[pd.Timestamp("2026-01-04"), "portfolio_value"])
        )
        self.assertIn("RAE.WA", portfolio.estimated_tickers)
        self.assertIn("szacunku", portfolio.market_status)

    def test_repeated_outage_keeps_estimates_out_of_market_cache(self):
        source = transactions(
            [
                ("2026-01-01", "AAA.WA", "BUY", 1, 10, "PLN", 0),
                ("2026-01-03", "AAA.WA", "SELL", 1, 12, "PLN", 0),
            ]
        )
        portfolio = Portfolio(source, refresh_prices=False)
        with patch.object(
            portfolio, "_download_history", side_effect=MarketDataError("delisted")
        ):
            portfolio.refresh_market_data()
            portfolio.refresh_market_data()

        self.assertIn("AAA.WA", portfolio.estimated_tickers)
        self.assertNotIn("AAA.WA", portfolio._market_cache.get("prices", {}))
        self.assertIn("szacunku", portfolio.market_status)

    def test_successful_ohlc_refresh_preserves_valuation_error(self):
        source = transactions(
            [
                ("2026-01-01", "AAA.WA", "BUY", 1, 10, "PLN", 0),
            ]
        )
        portfolio = Portfolio(source, refresh_prices=False)
        portfolio.market_errors["AAA.WA"] = "valuation unavailable"
        ohlc = pd.DataFrame(
            {"Open": [10.0], "High": [11.0], "Low": [9.0], "Close": [10.5]},
            index=pd.DatetimeIndex(["2026-01-01"]),
        )
        with patch.object(portfolio, "_download_history", return_value=ohlc):
            result = portfolio.refresh_ticker_history_ohlc("AAA.WA")

        self.assertFalse(result.empty)
        self.assertIn("AAA.WA", portfolio.market_errors)
        self.assertNotIn("AAA.WA (OHLC)", portfolio.market_errors)

    def test_empty_ohlc_does_not_reach_chart_consumer(self):
        source = transactions(
            [
                ("2026-01-01", "AAA.WA", "BUY", 1, 10, "PLN", 0),
            ]
        )
        portfolio = Portfolio(source, refresh_prices=False)
        with patch.object(portfolio, "_download_history", return_value=pd.DataFrame()):
            result = portfolio.refresh_ticker_history_ohlc("AAA.WA")

        self.assertTrue(result.empty)
        self.assertIn("AAA.WA (OHLC)", portfolio.market_errors)

    def test_ohlc_cache_round_trips_volume(self):
        source = transactions([("2026-01-01", "AAA.WA", "BUY", 1, 10, "PLN", 0)])
        ohlc = pd.DataFrame(
            {
                "Open": [10.0, 10.5],
                "High": [11.0, 11.5],
                "Low": [9.5, 10.0],
                "Close": [10.5, 11.2],
                "Volume": [12500.0, float("nan")],
            },
            index=pd.DatetimeIndex(["2026-01-01", "2026-01-02"]),
        )
        portfolio = Portfolio(source, refresh_prices=False)
        with patch.object(portfolio, "_download_history", return_value=ohlc):
            refreshed = portfolio.refresh_ticker_history_ohlc("AAA.WA")

        self.assertIn("Volume", refreshed.columns)
        self.assertEqual(len(refreshed), 2)
        self.assertEqual(float(refreshed.iloc[0]["Volume"]), 12500.0)
        self.assertTrue(pd.isna(refreshed.iloc[1]["Volume"]))

        reloaded = Portfolio(source, refresh_prices=False).get_ticker_history_ohlc(
            "AAA.WA"
        )
        self.assertIn("Volume", reloaded.columns)
        self.assertEqual(len(reloaded), 2)
        self.assertEqual(float(reloaded.iloc[0]["Volume"]), 12500.0)
        self.assertTrue(pd.isna(reloaded.iloc[1]["Volume"]))

    def test_ohlc_cache_reads_legacy_records_without_volume(self):
        source = transactions([("2026-01-01", "AAA.WA", "BUY", 1, 10, "PLN", 0)])
        legacy_cache = {
            "ohlc": {
                "AAA.WA": [
                    {
                        "date": "2026-01-01",
                        "Open": 10.0,
                        "High": 11.0,
                        "Low": 9.5,
                        "Close": 10.5,
                    }
                ]
            }
        }
        portfolio_module.MARKET_CACHE_FILE.write_text(
            json.dumps(legacy_cache), encoding="utf-8"
        )
        portfolio = Portfolio(source, refresh_prices=False)
        loaded = portfolio.get_ticker_history_ohlc("AAA.WA")
        self.assertEqual(loaded.columns.tolist(), ["Open", "High", "Low", "Close"])
        self.assertEqual(len(loaded), 1)
        self.assertNotIn("AAA.WA (cache OHLC)", portfolio.market_errors)

    def test_database_transaction_crud_and_audit(self):
        with tempfile.TemporaryDirectory() as temp_dir:
            original_db_file = database.DB_FILE
            database.DB_FILE = os.path.join(temp_dir, "test.duckdb")
            try:
                portfolio_id = default_portfolio_id()
                database.add_transactions(
                    "2026-01-01", "AAA.WA", "BUY", 1, 10, portfolio_id=portfolio_id
                )
                buy_id = int(database.get_all_transactions(portfolio_id).iloc[0]["id"])
                database.update_transaction(buy_id, shares=2, price=11)
                updated = database.get_all_transactions(portfolio_id).iloc[0]
                self.assertEqual(float(updated["shares"]), 2.0)
                self.assertEqual(float(updated["price"]), 11.0)

                database.add_transactions(
                    "2026-01-02", "AAA.WA", "SELL", 1, 12, portfolio_id=portfolio_id
                )
                with self.assertRaisesRegex(ValueError, "Sprzedaż ponad stan"):
                    database.delete_transaction(buy_id)

                sell_id = int(database.get_all_transactions(portfolio_id).iloc[1]["id"])
                database.delete_transaction(sell_id)
                database.delete_transaction(buy_id)
                self.assertTrue(database.get_all_transactions(portfolio_id).empty)
                audit = database.get_transaction_audit()
                self.assertEqual(
                    audit["action"].tolist(), ["UPDATE", "DELETE", "DELETE"]
                )
            finally:
                database.DB_FILE = original_db_file

    def test_transaction_filters_are_combined_and_inclusive(self):
        source = transactions(
            [
                ("2026-01-01", "AAA.WA", "BUY", 1, 10, "PLN", 0),
                ("2026-01-02", "PKO.WA", "BUY", 1, 20, "PLN", 0),
                ("2026-01-03", "PKO.WA", "SELL", 1, 22, "PLN", 0),
                ("2026-01-04", "PLN", "DEPOSIT", 0, 100, "PLN", 0),
            ]
        )

        result = filter_transactions(
            source,
            start_date="2026-01-02",
            end_date="2026-01-03",
            ticker="pko",
            operation_type="SELL",
        )

        self.assertEqual(len(result), 1)
        self.assertEqual(result.iloc[0]["date"], "2026-01-03")
        self.assertEqual(result.iloc[0]["ticker"], "PKO.WA")

    def test_build_transactions_grid_rows_computes_value_and_defaults(self):
        self.assertEqual(
            build_transactions_grid_rows(pd.DataFrame()),
            [],
        )
        source = pd.DataFrame(
            [
                (1, "2026-01-01", "PLN", "DEPOSIT", None, 1000.0, None, None),
                (2, "2026-01-02", "AAA.WA", "BUY", 2.5, 20.0, "PLN", 1.5),
                (3, "2026-01-03", "AAA.WA", "DIVIDEND", 0.0, 15.0, "PLN", 0.0),
            ],
            columns=[
                "id",
                "date",
                "ticker",
                "type",
                "shares",
                "price",
                "currency",
                "commission",
            ],
        )
        rows = build_transactions_grid_rows(source)
        self.assertEqual(len(rows), 3)
        self.assertEqual(rows[0]["id"], 1)
        self.assertEqual(rows[0]["date"], "2026-01-01")
        self.assertEqual(rows[0]["currency"], "PLN")
        self.assertEqual(rows[0]["shares"], 0.0)
        self.assertEqual(rows[0]["commission"], 0.0)
        self.assertAlmostEqual(rows[0]["value"], 1000.0)
        self.assertAlmostEqual(rows[1]["value"], 50.0)
        self.assertAlmostEqual(rows[1]["commission"], 1.5)
        self.assertAlmostEqual(rows[2]["value"], 15.0)

    def test_fractional_shares_preserve_precision_across_db_and_exports(self):
        with tempfile.TemporaryDirectory() as temp_dir:
            original_db_file = database.DB_FILE
            database.DB_FILE = os.path.join(temp_dir, "fractional.duckdb")
            try:
                source_id = default_portfolio_id()
                target_id = database.create_portfolio("TARGET")
                shares = 0.123456
                price = 123.4567
                commission = 1.25

                database.add_transactions(
                    "2026-01-10",
                    "VWCE.DE",
                    "BUY",
                    shares,
                    price,
                    "PLN",
                    commission,
                    portfolio_id=source_id,
                )
                stored = database.get_all_transactions(source_id).iloc[0]
                self.assertAlmostEqual(float(stored["shares"]), shares, places=9)
                self.assertAlmostEqual(float(stored["price"]), price, places=9)
                self.assertAlmostEqual(
                    float(stored["commission"]), commission, places=9
                )

                updated_shares = 0.654321
                database.update_transaction(int(stored["id"]), shares=updated_shares)
                updated = database.get_all_transactions(source_id).iloc[0]
                self.assertAlmostEqual(
                    float(updated["shares"]), updated_shares, places=9
                )

                json_payload = json.loads(database.export_transactions_json(source_id))
                self.assertAlmostEqual(
                    float(json_payload["transactions"][0]["shares"]),
                    updated_shares,
                    places=9,
                )
                self.assertAlmostEqual(
                    float(json_payload["transactions"][0]["price"]), price, places=9
                )

                csv_text = database.export_transactions_csv(source_id)
                database.add_transactions_df(
                    pd.read_csv(io.StringIO(csv_text)), target_id
                )
                reimported = database.get_all_transactions(target_id).iloc[0]
                self.assertAlmostEqual(
                    float(reimported["shares"]), updated_shares, places=9
                )
                self.assertAlmostEqual(float(reimported["price"]), price, places=9)
                self.assertAlmostEqual(
                    float(reimported["commission"]), commission, places=9
                )
            finally:
                database.DB_FILE = original_db_file

    def test_transaction_fields_follow_operation_type(self):
        self.assertEqual(
            transaction_field_config("BUY")["price_label"],
            "Cena za jednostkę",
        )
        self.assertTrue(transaction_field_config("BUY")["show_shares"])
        self.assertTrue(transaction_field_config("DIVIDEND")["show_ticker"])
        self.assertFalse(transaction_field_config("DIVIDEND")["show_shares"])
        self.assertFalse(transaction_field_config("DEPOSIT")["show_ticker"])
        self.assertEqual(
            normalize_transaction_form_values("WITHDRAW", "AAA.WA", 4, 2),
            ("PLN", 0.0, 0.0),
        )

    def test_market_cache_timestamp_is_exposed(self):
        source = transactions([("2026-01-01", "PLN", "DEPOSIT", 0, 100, "PLN", 0)])
        cache = {
            "prices_updated_at": "2026-01-10T12:30:00+00:00",
        }
        cache_file = portfolio_module.MARKET_CACHE_FILE
        cache_file.write_text(json.dumps(cache), encoding="utf-8")

        portfolio = Portfolio(source, refresh_prices=False)

        self.assertEqual(
            portfolio.market_updated_at.isoformat(), "2026-01-10T12:30:00+00:00"
        )

    def test_current_price_request_has_timeout(self):
        source = transactions(
            [
                ("2026-01-01", "AAA.WA", "BUY", 1, 10, "PLN", 0),
            ]
        )
        portfolio = Portfolio(source, refresh_prices=False)
        response = Mock()
        response.json.return_value = {
            "chart": {"result": [{"meta": {"regularMarketPrice": 12.5}}]}
        }
        with patch.object(
            portfolio_module.requests, "get", return_value=response
        ) as request:
            self.assertEqual(portfolio._download_current_price("AAA.WA"), 12.5)
        self.assertEqual(
            request.call_args.kwargs["timeout"],
            portfolio_module.MARKET_REQUEST_TIMEOUT_SECONDS,
        )

    def test_portfolios_are_isolated_and_managed(self):
        with tempfile.TemporaryDirectory() as temp_dir:
            original_db_file = database.DB_FILE
            database.DB_FILE = os.path.join(temp_dir, "test.duckdb")
            try:
                ike_id = default_portfolio_id()
                self.assertEqual(database.list_portfolios().iloc[0]["name"], "IKE")
                oki_id = database.create_portfolio("OKI")
                with self.assertRaisesRegex(ValueError, "już istnieje"):
                    database.create_portfolio("oki")
                with self.assertRaisesRegex(ValueError, "nie może być pusta"):
                    database.create_portfolio("  ")

                database.add_transactions(
                    "2026-01-01", "PLN", "DEPOSIT", 0, 1000, portfolio_id=ike_id
                )
                database.add_transactions(
                    "2026-01-01", "AAA.WA", "BUY", 2, 10, portfolio_id=ike_id
                )
                database.add_transactions(
                    "2026-01-01", "PLN", "DEPOSIT", 0, 500, portfolio_id=oki_id
                )
                # Same ticker, separate holdings: selling in OKI must not
                # see the IKE position.
                with self.assertRaisesRegex(ValueError, "Sprzedaż ponad stan"):
                    database.add_transactions(
                        "2026-01-02",
                        "AAA.WA",
                        "SELL",
                        1,
                        10,
                        portfolio_id=oki_id,
                    )
                self.assertEqual(len(database.get_all_transactions(ike_id)), 2)
                self.assertEqual(len(database.get_all_transactions(oki_id)), 1)
                self.assertEqual(database.count_portfolio_transactions(ike_id), 2)

                database.rename_portfolio(oki_id, "OKI 2027")
                names = database.list_portfolios()["name"].tolist()
                self.assertEqual(names, ["IKE", "OKI 2027"])

                database.delete_portfolio(oki_id)
                self.assertEqual(database.list_portfolios()["name"].tolist(), ["IKE"])
                self.assertEqual(len(database.get_all_transactions(ike_id)), 2)
            finally:
                database.DB_FILE = original_db_file

    def test_legacy_database_migrates_transactions_to_ike(self):
        import duckdb

        with tempfile.TemporaryDirectory() as temp_dir:
            original_db_file = database.DB_FILE
            db_path = os.path.join(temp_dir, "legacy.duckdb")
            conn = duckdb.connect(db_path)
            conn.execute("CREATE SEQUENCE seq_transactions_id;")
            conn.execute(
                """CREATE TABLE transactions (
                id INTEGER DEFAULT nextval('seq_transactions_id') PRIMARY KEY,
                date DATE NOT NULL,
                ticker VARCHAR NOT NULL,
                type VARCHAR NOT NULL,
                shares DOUBLE DEFAULT 0.0,
                price DOUBLE DEFAULT 0.0,
                currency VARCHAR DEFAULT 'PLN',
                commission DOUBLE DEFAULT 0.0
                )"""
            )
            conn.execute(
                "INSERT INTO transactions "
                "(date, ticker, type, shares, price, currency, commission) VALUES "
                "('2026-01-01', 'PLN', 'DEPOSIT', 0, 1000, 'PLN', 0), "
                "('2026-01-02', 'AAA.WA', 'BUY', 2, 10, 'PLN', 0)"
            )
            conn.close()

            database.DB_FILE = db_path
            try:
                database.init_db()
                portfolios = database.list_portfolios()
                self.assertEqual(portfolios["name"].tolist(), ["IKE"])
                ike_id = int(portfolios.iloc[0]["id"])
                migrated = database.get_all_transactions(ike_id)
                self.assertEqual(len(migrated), 2)
                self.assertEqual(
                    float(
                        migrated.loc[migrated["type"].eq("DEPOSIT"), "price"].iloc[0]
                    ),
                    1000.0,
                )
                # Idempotent: a second init changes nothing.
                database.init_db()
                self.assertEqual(len(database.list_portfolios()), 1)
                self.assertEqual(len(database.get_all_transactions(ike_id)), 2)
                # Deleting the last portfolio must not resurrect IKE.
                database.delete_portfolio(ike_id)
                database.init_db()
                self.assertTrue(database.list_portfolios().empty)
            finally:
                database.DB_FILE = original_db_file


if __name__ == "__main__":
    unittest.main()
