import os
import sys
import tempfile
import unittest
from pathlib import Path
from unittest.mock import patch

import pandas as pd

APP_DIR = Path(__file__).resolve().parents[1] / 'app'
sys.path.insert(0, str(APP_DIR))

import database
from portfolio import Portfolio


COLUMNS = ['date', 'ticker', 'type', 'shares', 'price', 'currency', 'commission']


def transactions(rows):
    return pd.DataFrame(rows, columns=COLUMNS)


class PortfolioTransactionTests(unittest.TestCase):
    @staticmethod
    def fake_prices(portfolio):
        return pd.DataFrame(
            {ticker: 100.0 for ticker in portfolio.tickers},
            index=portfolio.history_index,
        )

    def test_cash_only_portfolio_has_history_and_composition(self):
        source = transactions([
            ('2026-01-01', 'PLN', 'DEPOSIT', None, 1000, 'PLN', None),
            ('2026-01-02', 'PLN', 'DIVIDEND', 50, 25, 'PLN', 0),
            ('2026-01-03', 'PLN', 'WITHDRAW', None, 100, 'PLN', None),
        ])

        with patch.object(Portfolio, '_fetch_and_prepare_prices', self.fake_prices):
            portfolio = Portfolio(source)

        history = portfolio.get_portfolio_history()
        self.assertEqual(float(history.iloc[-1]['portfolio_value']), 925.0)
        self.assertEqual(float(history.iloc[-1]['available_funds']), 925.0)
        self.assertEqual(float(history.iloc[-1]['invested_capital']), 900.0)
        composition = portfolio.get_current_composition()
        self.assertEqual(composition.iloc[0]['ticker'], 'PLN')
        self.assertEqual(float(composition.iloc[0]['value']), 925.0)

    def test_dividend_changes_cash_without_changing_share_count(self):
        source = transactions([
            ('2026-01-01', 'PLN', 'DEPOSIT', 0, 1000, 'PLN', 0),
            ('2026-01-02', 'AAA.WA', 'BUY', 2, 100, 'PLN', 0),
            ('2026-01-03', 'AAA.WA', 'DIVIDEND', 999, 25, 'PLN', 0),
        ])

        with patch.object(Portfolio, '_fetch_and_prepare_prices', self.fake_prices):
            portfolio = Portfolio(source)

        composition = portfolio.get_current_composition().set_index('ticker')
        self.assertEqual(float(composition.loc['AAA.WA', 'shares']), 2.0)
        self.assertEqual(float(composition.loc['PLN', 'value']), 825.0)

    def test_unsupported_operation_and_oversell_are_rejected(self):
        unsupported = transactions([
            ('2026-01-01', 'AAA.WA', 'FEE', 1, 10, 'PLN', 0),
        ])
        with self.assertRaisesRegex(ValueError, 'Nieobsługiwany typ'):
            Portfolio(unsupported)

        oversell = transactions([
            ('2026-01-01', 'AAA.WA', 'BUY', 1, 10, 'PLN', 0),
            ('2026-01-02', 'AAA.WA', 'SELL', 2, 10, 'PLN', 0),
        ])
        with self.assertRaisesRegex(ValueError, 'Sprzedaż ponad stan'):
            Portfolio(oversell)

    def test_database_does_not_store_oversell(self):
        with tempfile.TemporaryDirectory() as temp_dir:
            original_db_file = database.DB_FILE
            database.DB_FILE = os.path.join(temp_dir, 'test.duckdb')
            try:
                database.add_transactions('2026-01-01', 'AAA.WA', 'BUY', 1, 10)
                with self.assertRaisesRegex(ValueError, 'Sprzedaż ponad stan'):
                    database.add_transactions('2026-01-02', 'AAA.WA', 'SELL', 2, 10)
                self.assertEqual(len(database.get_all_transactions()), 1)
            finally:
                database.DB_FILE = original_db_file

    def test_future_transaction_is_rejected(self):
        future = (pd.Timestamp.today().normalize() + pd.Timedelta(days=1)).strftime('%Y-%m-%d')
        source = transactions([
            (future, 'PLN', 'DEPOSIT', None, 1000, 'PLN', None),
        ])
        with self.assertRaisesRegex(ValueError, 'przyszłości'):
            Portfolio(source)

    def test_missing_quotes_leave_valuation_and_composition_unavailable(self):
        source = transactions([
            ('2026-01-01', 'PLN', 'DEPOSIT', None, 1000, 'PLN', None),
            ('2026-01-02', 'AAA.WA', 'BUY', 2, 100, 'PLN', 0),
        ])

        with patch.object(Portfolio, '_fetch_and_prepare_prices',
                          lambda portfolio: pd.DataFrame(index=portfolio.history_index)):
            portfolio = Portfolio(source)

        history = portfolio.get_portfolio_history()
        self.assertTrue(pd.isna(history.iloc[-1]['portfolio_value']))
        self.assertTrue(portfolio.get_current_composition().empty)


if __name__ == '__main__':
    unittest.main()
