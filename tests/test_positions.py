import sys
import tempfile
import unittest
from pathlib import Path
from unittest.mock import patch

import pandas as pd

APP_DIR = Path(__file__).resolve().parents[1] / "app"
sys.path.insert(0, str(APP_DIR))

import main as main_module  # noqa: E402
import portfolio as portfolio_module  # noqa: E402
from portfolio import CASH_LABEL, POSITION_COLUMNS, Portfolio  # noqa: E402

COLUMNS = ["date", "ticker", "type", "shares", "price", "currency", "commission"]


def transactions(rows):
    return pd.DataFrame(rows, columns=COLUMNS)


class PositionsTests(unittest.TestCase):
    def setUp(self):
        self.cache_directory = tempfile.TemporaryDirectory()
        self.addCleanup(self.cache_directory.cleanup)
        cache_path = Path(self.cache_directory.name) / "market_cache.json"
        cache_patcher = patch.object(portfolio_module, "MARKET_CACHE_FILE", cache_path)
        cache_patcher.start()
        self.addCleanup(cache_patcher.stop)

    def test_positions_calculate_values_weights_pnl_and_daily_change(self):
        source = transactions(
            [
                ("2026-01-01", "PLN", "DEPOSIT", 0, 1000, "PLN", 0),
                ("2026-01-01", "AAA.WA", "BUY", 10, 10, "PLN", 10),
                ("2026-01-02", "AAA.WA", "SELL", 5, 12, "PLN", 5),
                ("2026-01-02", "BBB.WA", "BUY", 2, 100, "PLN", 0),
            ]
        )
        portfolio = Portfolio(source, refresh_prices=False)
        # Keep the last two dates as consecutive weekdays (Thu -> Fri).
        index = pd.DatetimeIndex(["2026-01-08", "2026-01-09"])
        portfolio.prices = pd.DataFrame(
            {"AAA.WA": [10.0, 12.0], "BBB.WA": [100.0, 90.0]},
            index=index,
        )

        positions = portfolio.get_positions()
        self.assertEqual(positions.columns.tolist(), POSITION_COLUMNS)
        # Cash = 1000 - (100 + 10) + (60 - 5) - 200 = 745
        # AAA.WA: 5 shares @ avg 11.0 (cost 55.0), cur 12.0 -> val 60.0, P/L +5.0 (+9.09%), daily +20%
        # BBB.WA: 2 shares @ avg 100.0 (cost 200.0), cur 90.0 -> val 180.0, P/L -20.0 (-10%), daily -10%
        # Total = 745 + 60 + 180 = 985
        self.assertEqual(positions["ticker"].tolist(), ["BBB.WA", "AAA.WA", CASH_LABEL])
        self.assertNotIn("PLN", positions["ticker"].tolist())

        bbb = positions.iloc[0]
        self.assertFalse(bool(bbb["is_cash"]))
        self.assertFalse(bool(bbb["missing_price"]))
        self.assertAlmostEqual(float(bbb["shares"]), 2.0)
        self.assertAlmostEqual(float(bbb["average_price"]), 100.0)
        self.assertAlmostEqual(float(bbb["current_price"]), 90.0)
        self.assertAlmostEqual(float(bbb["value"]), 180.0)
        self.assertAlmostEqual(float(bbb["weight_pct"]), 180.0 / 985.0 * 100)
        self.assertAlmostEqual(float(bbb["profit_loss"]), -20.0)
        self.assertAlmostEqual(float(bbb["profit_loss_pct"]), -10.0)
        self.assertAlmostEqual(float(bbb["daily_change_pct"]), -10.0)

        aaa = positions.iloc[1]
        self.assertAlmostEqual(float(aaa["shares"]), 5.0)
        self.assertAlmostEqual(float(aaa["average_price"]), 11.0)
        self.assertAlmostEqual(float(aaa["current_price"]), 12.0)
        self.assertAlmostEqual(float(aaa["value"]), 60.0)
        self.assertAlmostEqual(float(aaa["weight_pct"]), 60.0 / 985.0 * 100)
        self.assertAlmostEqual(float(aaa["profit_loss"]), 5.0)
        self.assertAlmostEqual(float(aaa["profit_loss_pct"]), 5.0 / 55.0 * 100)
        self.assertAlmostEqual(float(aaa["daily_change_pct"]), 20.0)

        cash = positions.iloc[2]
        self.assertEqual(cash["ticker"], CASH_LABEL)
        self.assertTrue(bool(cash["is_cash"]))
        self.assertFalse(bool(cash["missing_price"]))
        self.assertAlmostEqual(float(cash["value"]), 745.0)
        self.assertAlmostEqual(float(cash["weight_pct"]), 745.0 / 985.0 * 100)
        self.assertTrue(pd.isna(cash["shares"]))
        self.assertTrue(pd.isna(cash["average_price"]))
        self.assertTrue(pd.isna(cash["current_price"]))
        self.assertTrue(pd.isna(cash["profit_loss"]))
        self.assertTrue(pd.isna(cash["profit_loss_pct"]))
        self.assertTrue(pd.isna(cash["daily_change_pct"]))
        self.assertAlmostEqual(float(positions["weight_pct"].sum()), 100.0)

    def test_closed_position_is_excluded_from_positions(self):
        source = transactions(
            [
                ("2026-01-01", "AAA.WA", "BUY", 5, 10, "PLN", 0),
                ("2026-01-02", "AAA.WA", "SELL", 5, 12, "PLN", 0),
            ]
        )
        portfolio = Portfolio(source, refresh_prices=False)
        positions = portfolio.get_positions()
        self.assertEqual(positions["ticker"].tolist(), [CASH_LABEL])
        self.assertTrue(bool(positions.iloc[0]["is_cash"]))
        self.assertAlmostEqual(float(positions.iloc[0]["value"]), 10.0)

    def test_position_without_price_keeps_table_and_flags_missing_price(self):
        source = transactions(
            [
                ("2026-01-01", "PLN", "DEPOSIT", 0, 500, "PLN", 0),
                ("2026-01-01", "AAA.WA", "BUY", 2, 50, "PLN", 0),
                ("2026-01-02", "NOPRICE.WA", "BUY", 3, 20, "PLN", 5),
            ]
        )
        portfolio = Portfolio(source, refresh_prices=False)
        portfolio.prices = pd.DataFrame(
            {"AAA.WA": [50.0, 60.0]},
            index=pd.DatetimeIndex(["2026-01-08", "2026-01-09"]),
        )

        positions = portfolio.get_positions()
        self.assertEqual(
            positions["ticker"].tolist(), ["AAA.WA", "NOPRICE.WA", CASH_LABEL]
        )

        missing = positions.iloc[1]
        self.assertFalse(bool(missing["is_cash"]))
        self.assertTrue(bool(missing["missing_price"]))
        self.assertAlmostEqual(float(missing["shares"]), 3.0)
        self.assertAlmostEqual(float(missing["average_price"]), 65.0 / 3.0)
        for col in (
            "current_price",
            "value",
            "weight_pct",
            "profit_loss",
            "profit_loss_pct",
            "daily_change_pct",
        ):
            self.assertTrue(pd.isna(missing[col]), f"{col} should be empty")

        # Priced holding (120) and cash (335) still get weights over valued total (455).
        self.assertAlmostEqual(
            float(positions.iloc[0]["weight_pct"]), 120.0 / 455.0 * 100
        )
        self.assertAlmostEqual(
            float(positions.iloc[2]["weight_pct"]), 335.0 / 455.0 * 100
        )

    def test_empty_portfolio_returns_empty_positions_dataframe(self):
        portfolio = Portfolio(transactions([]), refresh_prices=False)
        positions = portfolio.get_positions()
        self.assertTrue(positions.empty)
        self.assertEqual(positions.columns.tolist(), POSITION_COLUMNS)

    def test_cash_only_portfolio_returns_cash_row(self):
        source = transactions([("2026-01-01", "PLN", "DEPOSIT", 0, 1000, "PLN", 0)])
        portfolio = Portfolio(source, refresh_prices=False)
        positions = portfolio.get_positions()
        self.assertEqual(len(positions), 1)
        row = positions.iloc[0]
        self.assertEqual(row["ticker"], CASH_LABEL)
        self.assertTrue(bool(row["is_cash"]))
        self.assertFalse(bool(row["missing_price"]))
        self.assertAlmostEqual(float(row["value"]), 1000.0)
        self.assertAlmostEqual(float(row["weight_pct"]), 100.0)

    def test_all_positions_missing_price_does_not_crash(self):
        source = transactions([("2026-01-01", "AAA.WA", "BUY", 1, 10, "PLN", 0)])
        portfolio = Portfolio(source, refresh_prices=False)
        portfolio.prices = pd.DataFrame(index=portfolio.history_index)
        positions = portfolio.get_positions()
        self.assertEqual(len(positions), 1)
        row = positions.iloc[0]
        self.assertEqual(row["ticker"], "AAA.WA")
        self.assertTrue(bool(row["missing_price"]))
        self.assertTrue(pd.isna(row["current_price"]))
        self.assertTrue(pd.isna(row["value"]))
        self.assertTrue(pd.isna(row["weight_pct"]))

    def test_weekend_forward_fill_preserves_friday_daily_change(self):
        source = transactions([("2026-01-01", "AAA.WA", "BUY", 1, 100, "PLN", 0)])
        portfolio = Portfolio(source, refresh_prices=False)
        portfolio.prices = pd.DataFrame(
            {"AAA.WA": [100.0, 105.0, 105.0, 105.0]},
            index=pd.DatetimeIndex(
                ["2026-01-08", "2026-01-09", "2026-01-10", "2026-01-11"]
            ),
        )
        positions = portfolio.get_positions()
        self.assertAlmostEqual(float(positions.iloc[0]["daily_change_pct"]), 5.0)

    def test_zero_cost_position_leaves_profit_loss_pct_empty(self):
        source = transactions([("2026-01-01", "AAA.WA", "BUY", 2, 0, "PLN", 0)])
        portfolio = Portfolio(source, refresh_prices=False)
        portfolio.prices = pd.DataFrame(
            {"AAA.WA": [10.0]},
            index=pd.DatetimeIndex(["2026-01-09"]),
        )
        positions = portfolio.get_positions()
        row = positions.iloc[0]
        self.assertAlmostEqual(float(row["value"]), 20.0)
        self.assertAlmostEqual(float(row["profit_loss"]), 20.0)
        self.assertTrue(pd.isna(row["profit_loss_pct"]))
        self.assertTrue(pd.isna(row["daily_change_pct"]))

    def test_build_positions_grid_data_empty_and_summary(self):
        empty_rows, empty_summary = main_module.build_positions_grid_data(
            Portfolio(transactions([]), refresh_prices=False).get_positions()
        )
        self.assertEqual(empty_rows, [])
        self.assertEqual(empty_summary, [])

        source = transactions(
            [
                ("2026-01-01", "PLN", "DEPOSIT", 0, 500, "PLN", 0),
                ("2026-01-01", "AAA.WA", "BUY", 2, 50, "PLN", 0),
                ("2026-01-02", "NOPRICE.WA", "BUY", 1, 20, "PLN", 0),
            ]
        )
        portfolio = Portfolio(source, refresh_prices=False)
        portfolio.prices = pd.DataFrame(
            {"AAA.WA": [50.0, 65.0]},
            index=pd.DatetimeIndex(["2026-01-08", "2026-01-09"]),
        )
        rows, summary = main_module.build_positions_grid_data(portfolio.get_positions())
        self.assertEqual(len(rows), 3)
        self.assertIsNone(rows[1]["current_price"])
        self.assertTrue(rows[1]["missing_price"])
        self.assertIsNone(rows[2]["shares"])
        self.assertTrue(rows[2]["is_cash"])
        self.assertEqual(len(summary), 1)
        self.assertEqual(summary[0]["ticker"], "Suma")
        self.assertTrue(summary[0]["is_summary"])
        # Priced AAA.WA (130) + cash (380) = 510; unrealized P/L = +30.
        self.assertAlmostEqual(summary[0]["value"], 510.0)
        self.assertAlmostEqual(summary[0]["profit_loss"], 30.0)
        self.assertAlmostEqual(summary[0]["weight_pct"], 100.0)

        only_unpriced = Portfolio(
            transactions([("2026-01-01", "AAA.WA", "BUY", 1, 10, "PLN", 0)]),
            refresh_prices=False,
        )
        only_unpriced.prices = pd.DataFrame(index=only_unpriced.history_index)
        _, unpriced_summary = main_module.build_positions_grid_data(
            only_unpriced.get_positions()
        )
        self.assertIsNone(unpriced_summary[0]["value"])
        self.assertIsNone(unpriced_summary[0]["profit_loss"])

    def test_extract_clickable_position_ticker(self):
        valid = ["AAA.WA", "BBB.WA"]
        self.assertEqual(
            main_module.extract_clickable_position_ticker(
                {"data": {"ticker": "AAA.WA", "is_cash": False, "is_summary": False}},
                valid,
            ),
            "AAA.WA",
        )
        # Cash row, summary row, pinned row, and unknown ticker must not open details.
        self.assertIsNone(
            main_module.extract_clickable_position_ticker(
                {"data": {"ticker": CASH_LABEL, "is_cash": True, "is_summary": False}},
                valid,
            )
        )
        self.assertIsNone(
            main_module.extract_clickable_position_ticker(
                {"data": {"ticker": "Suma", "is_cash": False, "is_summary": True}},
                valid,
            )
        )
        self.assertIsNone(
            main_module.extract_clickable_position_ticker(
                {
                    "rowPinned": "bottom",
                    "data": {"ticker": "AAA.WA", "is_cash": False, "is_summary": False},
                },
                valid,
            )
        )
        self.assertIsNone(
            main_module.extract_clickable_position_ticker(
                {"data": {"ticker": "ZZZ.WA", "is_cash": False, "is_summary": False}},
                valid,
            )
        )
        self.assertIsNone(main_module.extract_clickable_position_ticker({}, valid))


if __name__ == "__main__":
    unittest.main()
