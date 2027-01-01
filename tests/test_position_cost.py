import sys
import unittest
from pathlib import Path

import pandas as pd

APP_DIR = Path(__file__).resolve().parents[1] / "app"
sys.path.insert(0, str(APP_DIR))

import main as main_module  # noqa: E402
from portfolio import Portfolio  # noqa: E402

COLUMNS = ["date", "ticker", "type", "shares", "price", "currency", "commission"]


def transactions(rows):
    return pd.DataFrame(rows, columns=COLUMNS)


class PositionCostTests(unittest.TestCase):
    def test_position_cost_uses_average_method(self):
        scenarios = [
            (
                "partial sell and rebuy",
                [
                    ("2026-01-01", "AAA.WA", "BUY", 10, 10, "PLN", 0),
                    ("2026-01-02", "AAA.WA", "SELL", 5, 12, "PLN", 0),
                    ("2026-01-03", "AAA.WA", "BUY", 10, 20, "PLN", 0),
                ],
                (15, 250.0, 250.0 / 15),
            ),
            (
                "sell all and rebuy",
                [
                    ("2026-01-01", "AAA.WA", "BUY", 10, 10, "PLN", 0),
                    ("2026-01-02", "AAA.WA", "SELL", 10, 12, "PLN", 0),
                    ("2026-01-03", "AAA.WA", "BUY", 5, 20, "PLN", 0),
                ],
                (5, 100.0, 20.0),
            ),
            (
                "commissions",
                [
                    ("2026-01-01", "AAA.WA", "BUY", 10, 10, "PLN", 10),
                    ("2026-01-02", "AAA.WA", "SELL", 5, 12, "PLN", 5),
                ],
                (5, 55.0, 11.0),
            ),
            (
                "fractional shares",
                [
                    ("2026-01-01", "AAA.WA", "BUY", 0.5, 100, "PLN", 0),
                    ("2026-01-02", "AAA.WA", "BUY", 0.25, 120, "PLN", 0),
                    ("2026-01-03", "AAA.WA", "SELL", 0.25, 110, "PLN", 0),
                ],
                (0.5, 80.0 / 0.75 * 0.5, 80.0 / 0.75),
            ),
        ]
        for name, rows, (shares, total_cost, average_price) in scenarios:
            with self.subTest(name=name):
                portfolio = Portfolio(transactions(rows), refresh_prices=False)
                cost = portfolio.get_position_cost("AAA.WA")
                self.assertAlmostEqual(cost["shares"], shares)
                self.assertAlmostEqual(cost["total_cost"], total_cost)
                self.assertAlmostEqual(cost["average_price"], average_price)

    def test_realized_profit_loss_uses_average_cost_at_sale(self):
        source = transactions(
            [
                ("2026-01-01", "AAA.WA", "BUY", 10, 10, "PLN", 10),
                ("2026-01-02", "AAA.WA", "SELL", 10, 12, "PLN", 5),
                ("2026-01-03", "AAA.WA", "BUY", 5, 20, "PLN", 0),
                ("2026-01-01", "BBB.WA", "SELL", 2, 15, "PLN", 0),
                ("2026-01-01", "BBB.WA", "BUY", 2, 10, "PLN", 0),
            ]
        )
        portfolio = Portfolio(source, refresh_prices=False)

        # AAA.WA: bought 10 for 110, sold 10 for 120 - 5 = 115 -> realized P/L = 5.
        # Later rebuy at 20 must not affect the earlier sale.
        self.assertAlmostEqual(portfolio._get_profit_loss("AAA.WA"), 5.0)
        # BBB.WA: same-day BUY covers SELL even when SELL row appears first.
        self.assertAlmostEqual(portfolio._get_profit_loss("BBB.WA"), 10.0)
        ranking = portfolio.get_trades_profit_loss_ranking()
        self.assertEqual(ranking["ticker"].tolist(), ["BBB.WA", "AAA.WA"])
        self.assertAlmostEqual(float(ranking.iloc[0]["profit_loss"]), 10.0)
        self.assertAlmostEqual(float(ranking.iloc[1]["profit_loss"]), 5.0)
        # Unknown ticker returns zero cost position.
        self.assertEqual(
            portfolio.get_position_cost("MISSING.WA"),
            {"shares": 0.0, "total_cost": 0.0, "average_price": 0.0},
        )

    def test_build_ranking_grid_rows_sorts_desc_without_duplicates(self):
        self.assertEqual(
            main_module.build_ranking_grid_rows(pd.DataFrame()),
            [],
        )
        source = transactions(
            [
                ("2026-01-01", "AAA.WA", "BUY", 10, 10, "PLN", 0),
                ("2026-01-02", "AAA.WA", "SELL", 10, 8, "PLN", 0),
                ("2026-01-01", "BBB.WA", "BUY", 10, 10, "PLN", 0),
                ("2026-01-02", "BBB.WA", "SELL", 10, 15, "PLN", 0),
                ("2026-01-03", "BBB.WA", "BUY", 2, 10, "PLN", 0),
                ("2026-01-04", "BBB.WA", "SELL", 2, 11, "PLN", 0),
            ]
        )
        portfolio = Portfolio(source, refresh_prices=False)
        rows = main_module.build_ranking_grid_rows(
            portfolio.get_trades_profit_loss_ranking()
        )
        self.assertEqual([row["ticker"] for row in rows], ["BBB.WA", "AAA.WA"])
        self.assertAlmostEqual(rows[0]["profit_loss"], 52.0)
        self.assertAlmostEqual(rows[1]["profit_loss"], -20.0)

    def test_split_ranking_grid_rows_separates_gains_and_losses_without_duplicates(
        self,
    ):
        self.assertEqual(
            main_module.split_ranking_grid_rows(pd.DataFrame()),
            ([], []),
        )
        ranking = pd.DataFrame(
            [
                {"ticker": "AAA.WA", "profit_loss": -20.0},
                {"ticker": "EEE.WA", "profit_loss": -50.0},
                {"ticker": "BBB.WA", "profit_loss": 52.0},
                {"ticker": "CCC.WA", "profit_loss": 10.0},
                {"ticker": "DDD.WA", "profit_loss": 0.0},
            ]
        )
        best, worst = main_module.split_ranking_grid_rows(ranking)
        self.assertEqual(
            [row["ticker"] for row in best], ["BBB.WA", "CCC.WA", "DDD.WA"]
        )
        self.assertEqual([row["ticker"] for row in worst], ["EEE.WA", "AAA.WA"])
        self.assertEqual(
            {row["ticker"] for row in best} & {row["ticker"] for row in worst},
            set(),
        )


if __name__ == "__main__":
    unittest.main()
