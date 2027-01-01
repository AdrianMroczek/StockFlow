import sys
import unittest
from pathlib import Path

import pandas as pd

APP_DIR = Path(__file__).resolve().parents[1] / "app"
sys.path.insert(0, str(APP_DIR))

from portfolio import calculate_year_return, get_available_return_years  # noqa: E402
from ui.charts import extract_clickable_donut_ticker  # noqa: E402
from ui.components import calculate_kpi_deltas  # noqa: E402


def history_frame(rows):
    return pd.DataFrame(
        rows,
        columns=[
            "date",
            "portfolio_value",
            "invested_capital",
            "profit",
            "available_funds",
        ],
    )


def tx_frame(rows):
    return pd.DataFrame(rows, columns=["date", "type", "price"])


class YearReturnTests(unittest.TestCase):
    def test_year_without_deposits(self):
        history = history_frame(
            [
                ("2025-12-31", 1000.0, 1000.0, 0.0, 0.0),
                ("2026-06-15", 1100.0, 1000.0, 100.0, 0.0),
                ("2026-12-31", 1150.0, 1000.0, 150.0, 0.0),
            ]
        )
        result = calculate_year_return(history, tx_frame([]), 2026, current_year=2027)
        self.assertEqual(result["title"], "Zwrot 2026")
        self.assertFalse(result["is_ytd"])
        self.assertFalse(result["is_partial_start_year"])
        self.assertAlmostEqual(result["starting_capital"], 1000.0)
        self.assertAlmostEqual(result["deposits"], 0.0)
        self.assertAlmostEqual(result["withdrawals"], 0.0)
        self.assertAlmostEqual(result["year_capital"], 1000.0)
        self.assertAlmostEqual(result["ending_value"], 1150.0)
        self.assertAlmostEqual(result["profit"], 150.0)
        self.assertAlmostEqual(result["return_pct"], 15.0)

    def test_mid_year_deposit(self):
        history = history_frame(
            [
                ("2025-12-31", 1000.0, 1000.0, 0.0, 0.0),
                ("2026-07-01", 1550.0, 1500.0, 50.0, 500.0),
                ("2026-12-31", 1650.0, 1500.0, 150.0, 0.0),
            ]
        )
        tx = tx_frame([("2026-07-01", "DEPOSIT", 500.0)])
        result = calculate_year_return(history, tx, 2026, current_year=2027)
        self.assertAlmostEqual(result["year_capital"], 1500.0)
        self.assertAlmostEqual(result["profit"], 150.0)
        self.assertAlmostEqual(result["return_pct"], 10.0)

    def test_end_of_year_deposit(self):
        history = history_frame(
            [
                ("2025-12-31", 1000.0, 1000.0, 0.0, 0.0),
                ("2026-12-30", 2100.0, 2000.0, 100.0, 1000.0),
                ("2026-12-31", 2100.0, 2000.0, 100.0, 1000.0),
            ]
        )
        tx = tx_frame([("2026-12-30", "DEPOSIT", 1000.0)])
        result = calculate_year_return(history, tx, 2026, current_year=2027)
        self.assertAlmostEqual(result["year_capital"], 2000.0)
        self.assertAlmostEqual(result["profit"], 100.0)
        self.assertAlmostEqual(result["return_pct"], 5.0)

    def test_year_with_withdrawal(self):
        history = history_frame(
            [
                ("2025-12-31", 1000.0, 1000.0, 0.0, 0.0),
                ("2026-12-31", 990.0, 900.0, 90.0, 0.0),
            ]
        )
        tx = tx_frame(
            [
                ("2026-03-01", "DEPOSIT", 200.0),
                ("2026-09-01", "WITHDRAW", 300.0),
            ]
        )
        result = calculate_year_return(history, tx, 2026, current_year=2027)
        self.assertAlmostEqual(result["starting_capital"], 1000.0)
        self.assertAlmostEqual(result["deposits"], 200.0)
        self.assertAlmostEqual(result["withdrawals"], 300.0)
        self.assertAlmostEqual(result["year_capital"], 900.0)
        self.assertAlmostEqual(result["profit"], 90.0)
        self.assertAlmostEqual(result["return_pct"], 10.0)

    def test_partial_start_year(self):
        history = history_frame(
            [
                ("2026-04-15", 1000.0, 1000.0, 0.0, 1000.0),
                ("2026-12-31", 1100.0, 1000.0, 100.0, 0.0),
            ]
        )
        tx = tx_frame([("2026-04-15", "DEPOSIT", 1000.0)])
        result = calculate_year_return(history, tx, 2026, current_year=2027)
        self.assertTrue(result["is_partial_start_year"])
        self.assertEqual(result["period_start"], "2026-04-15")
        self.assertAlmostEqual(result["starting_capital"], 0.0)
        self.assertAlmostEqual(result["deposits"], 1000.0)
        self.assertAlmostEqual(result["year_capital"], 1000.0)
        self.assertAlmostEqual(result["profit"], 100.0)
        self.assertAlmostEqual(result["return_pct"], 10.0)

    def test_closed_year_uses_year_end_valuation_not_today(self):
        history = history_frame(
            [
                ("2025-12-31", 1000.0, 1000.0, 0.0, 0.0),
                ("2026-12-31", 1200.0, 1000.0, 200.0, 0.0),
                ("2027-01-01", 2000.0, 1000.0, 1000.0, 0.0),
            ]
        )
        closed_2026 = calculate_year_return(
            history, tx_frame([]), 2026, current_year=2027
        )
        ytd_2027 = calculate_year_return(history, tx_frame([]), 2027, current_year=2027)

        self.assertEqual(closed_2026["title"], "Zwrot 2026")
        self.assertAlmostEqual(closed_2026["ending_value"], 1200.0)
        self.assertAlmostEqual(closed_2026["profit"], 200.0)
        self.assertAlmostEqual(closed_2026["return_pct"], 20.0)

        self.assertEqual(ytd_2027["title"], "Zwrot YTD 2027")
        self.assertTrue(ytd_2027["is_ytd"])
        self.assertAlmostEqual(ytd_2027["starting_capital"], 1200.0)
        self.assertAlmostEqual(ytd_2027["ending_value"], 2000.0)
        self.assertAlmostEqual(ytd_2027["profit"], 800.0)
        self.assertAlmostEqual(ytd_2027["return_pct"], 800.0 / 1200.0 * 100)

    def test_available_return_years_excludes_years_without_valuation(self):
        history = history_frame(
            [
                ("2024-06-01", float("nan"), 100.0, float("nan"), 0.0),
                ("2025-12-31", 1000.0, 1000.0, 0.0, 0.0),
                ("2026-12-31", 1200.0, 1000.0, 200.0, 0.0),
                ("2027-01-01", 1250.0, 1000.0, 250.0, 0.0),
            ]
        )
        self.assertEqual(get_available_return_years(history), [2027, 2026, 2025])
        self.assertEqual(get_available_return_years(pd.DataFrame()), [])

    def test_kpi_deltas_and_donut_click_filtering(self):
        history = history_frame(
            [
                ("2026-12-23", 900.0, 1000.0, -100.0, 100.0),
                ("2026-12-30", 1000.0, 1000.0, 0.0, 200.0),
                ("2026-12-31", 1100.0, 1000.0, 100.0, 220.0),
            ]
        )
        positions = pd.DataFrame(
            [
                {
                    "ticker": "BIG.WA",
                    "value": 600.0,
                    "weight_pct": 600.0 / 1100.0 * 100,
                    "profit_loss": 80.0,
                    "is_cash": False,
                    "missing_price": False,
                },
                {
                    "ticker": "SMALL.WA",
                    "value": 280.0,
                    "weight_pct": 280.0 / 1100.0 * 100,
                    "profit_loss": 20.0,
                    "is_cash": False,
                    "missing_price": False,
                },
                {
                    "ticker": "Gotówka",
                    "value": 220.0,
                    "weight_pct": 20.0,
                    "profit_loss": float("nan"),
                    "is_cash": True,
                    "missing_price": False,
                },
                {
                    "ticker": "NOPRICE.WA",
                    "value": float("nan"),
                    "weight_pct": float("nan"),
                    "profit_loss": float("nan"),
                    "is_cash": False,
                    "missing_price": True,
                },
            ]
        )
        deltas = calculate_kpi_deltas(history, positions)
        self.assertAlmostEqual(deltas["day_delta"], 100.0)
        self.assertAlmostEqual(deltas["day_delta_pct"], 10.0)
        self.assertAlmostEqual(deltas["week_delta"], 200.0)
        self.assertAlmostEqual(deltas["week_delta_pct"], 200.0 / 900.0 * 100)
        self.assertAlmostEqual(deltas["cash_weight_pct"], 20.0)
        self.assertEqual(deltas["largest_ticker"], "BIG.WA")
        self.assertAlmostEqual(deltas["largest_value"], 600.0)
        self.assertAlmostEqual(deltas["unrealized_pnl"], 100.0)

        valid = ["BIG.WA", "SMALL.WA"]
        self.assertEqual(
            extract_clickable_donut_ticker(
                {"data": {"ticker": "BIG.WA", "is_cash": False}}, valid
            ),
            "BIG.WA",
        )
        self.assertIsNone(
            extract_clickable_donut_ticker(
                {"data": {"ticker": "PLN", "is_cash": True}}, valid
            )
        )
        self.assertIsNone(
            extract_clickable_donut_ticker(
                {"data": {"ticker": "UNKNOWN.WA", "is_cash": False}}, valid
            )
        )

    def test_kpi_deltas_subtract_cash_flows(self):
        history = history_frame(
            [
                ("2026-12-23", 1000.0, 1000.0, 0.0, 0.0),
                ("2026-12-30", 1100.0, 1000.0, 100.0, 0.0),
                # +500 deposit on 2026-12-31, flat market -> day delta must be 0.
                # Week delta vs 2026-12-23: (1600 - 1000) - 500 = +100 (+10%).
                ("2026-12-31", 1600.0, 1500.0, 100.0, 500.0),
            ]
        )
        deltas = calculate_kpi_deltas(history, pd.DataFrame())
        self.assertAlmostEqual(deltas["day_delta"], 0.0)
        self.assertAlmostEqual(deltas["day_delta_pct"], 0.0)
        self.assertAlmostEqual(deltas["week_delta"], 100.0)
        self.assertAlmostEqual(deltas["week_delta_pct"], 10.0)


if __name__ == "__main__":
    unittest.main()
