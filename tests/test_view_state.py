import os
import sys
import tempfile
import unittest
from pathlib import Path
from unittest.mock import patch

APP_DIR = Path(__file__).resolve().parents[1] / "app"
sys.path.insert(0, str(APP_DIR))

import database  # noqa: E402
import portfolio as portfolio_module  # noqa: E402
import ui.dashboard as dashboard_module  # noqa: E402
import ui.grids as grids_module  # noqa: E402


class ViewStatePersistenceTests(unittest.TestCase):
    def setUp(self):
        self.temp_dir = tempfile.TemporaryDirectory()
        self.addCleanup(self.temp_dir.cleanup)
        cache_path = Path(self.temp_dir.name) / "market_cache.json"
        cache_patcher = patch.object(portfolio_module, "MARKET_CACHE_FILE", cache_path)
        cache_patcher.start()
        self.addCleanup(cache_patcher.stop)

    def test_save_and_load_view_state_round_trip(self):
        storage = {}
        state = dashboard_module.ViewState(
            active_portfolio_id=3,
            active_tab=dashboard_module.TAB_DETAILS,
            selected_ticker="PKO.WA",
            main_days=365,
            details_days=None,
            chart_mode="drawdown_pct",
            ma_mode="EMA",
            selected_return_year=2026,
        )
        dashboard_module.save_view_state(storage, state)
        loaded = dashboard_module.load_view_state(storage, default_portfolio_id=1)
        self.assertEqual(loaded, state)

    def test_load_view_state_sanitizes_invalid_values(self):
        storage = {
            dashboard_module.VIEW_STATE_STORAGE_KEY: {
                "active_portfolio_id": "bad",
                "active_tab": "nonexistent",
                "selected_ticker": "   ",
                "main_days": 12345,
                "details_days": "bad",
                "chart_mode": "invalid",
                "ma_mode": "WMA",
                "selected_return_year": True,
            }
        }
        loaded = dashboard_module.load_view_state(storage, default_portfolio_id=7)
        self.assertEqual(loaded.active_portfolio_id, 7)
        self.assertEqual(loaded.active_tab, dashboard_module.TAB_GENERAL)
        self.assertIsNone(loaded.selected_ticker)
        self.assertEqual(loaded.main_days, dashboard_module.DEFAULT_CHART_DAYS)
        self.assertEqual(loaded.details_days, dashboard_module.DEFAULT_CHART_DAYS)
        self.assertEqual(loaded.chart_mode, "value")
        self.assertEqual(loaded.ma_mode, "SMA")
        self.assertIsNone(loaded.selected_return_year)

    def test_deleted_portfolio_and_ticker_fall_back_silently(self):
        original_db_file = database.DB_FILE
        database.DB_FILE = os.path.join(self.temp_dir.name, "test.duckdb")
        try:
            database.init_db()
            ike_id = int(database.list_portfolios().iloc[0]["id"])
            database.add_transactions(
                "2026-01-01", "AAA.WA", "BUY", 1, 10, portfolio_id=ike_id
            )
            storage = {
                dashboard_module.VIEW_STATE_STORAGE_KEY: {
                    "active_portfolio_id": 9999,
                    "active_tab": dashboard_module.TAB_DETAILS,
                    "selected_ticker": "DELETED.WA",
                    "main_days": 90,
                    "details_days": 180,
                    "chart_mode": "profit_pct",
                    "ma_mode": "EMA",
                    "selected_return_year": 1999,
                }
            }
            dashboard = dashboard_module.Dashboard(storage=storage)
            self.assertEqual(dashboard.view_state.active_portfolio_id, ike_id)
            self.assertEqual(dashboard.view_state.selected_ticker, "AAA.WA")
            self.assertEqual(
                dashboard.view_state.active_tab, dashboard_module.TAB_DETAILS
            )
            self.assertEqual(dashboard.view_state.main_days, 90)
            self.assertEqual(dashboard.view_state.details_days, 180)
            self.assertEqual(dashboard.view_state.chart_mode, "profit_pct")
            self.assertEqual(dashboard.view_state.ma_mode, "EMA")
            self.assertIsNone(dashboard.view_state.selected_return_year)
            # Persisted state is updated with safe fallback values.
            persisted = dashboard_module.load_view_state(storage)
            self.assertEqual(persisted.active_portfolio_id, ike_id)
            self.assertEqual(persisted.selected_ticker, "AAA.WA")
        finally:
            database.DB_FILE = original_db_file

    def test_grid_state_round_trip_and_invalid_payloads(self):
        storage = {}
        self.assertIsNone(grids_module.load_grid_state(storage, "positions"))
        cols = [{"colId": "ticker", "sort": "asc", "width": 120}]
        flt = {"ticker": {"filterType": "text", "type": "contains", "filter": "PKO"}}
        grids_module.save_grid_state(storage, "positions", cols, flt)
        loaded = grids_module.load_grid_state(storage, "positions")
        self.assertEqual(loaded["column_state"], cols)
        self.assertEqual(loaded["filter_model"], flt)

        storage[grids_module.GRID_STATES_STORAGE_KEY]["positions"] = {
            "column_state": "invalid",
            "filter_model": [1, 2, 3],
        }
        sanitized = grids_module.load_grid_state(storage, "positions")
        self.assertIsNone(sanitized["column_state"])
        self.assertIsNone(sanitized["filter_model"])

    def test_keyboard_shortcuts_and_guards(self):
        self.assertEqual(dashboard_module.resolve_keyboard_shortcut("1"), "tab_general")
        self.assertEqual(dashboard_module.resolve_keyboard_shortcut("2"), "tab_details")
        self.assertEqual(dashboard_module.resolve_keyboard_shortcut("3"), "tab_data")
        self.assertEqual(dashboard_module.resolve_keyboard_shortcut("R"), "refresh")
        self.assertEqual(dashboard_module.resolve_keyboard_shortcut("r"), "refresh")
        self.assertEqual(
            dashboard_module.resolve_keyboard_shortcut("N"), "new_transaction"
        )
        self.assertEqual(
            dashboard_module.resolve_keyboard_shortcut("/"), "focus_search"
        )
        self.assertIsNone(dashboard_module.resolve_keyboard_shortcut("r", ctrl=True))
        self.assertIsNone(dashboard_module.resolve_keyboard_shortcut("n", meta=True))
        self.assertIsNone(dashboard_module.resolve_keyboard_shortcut("1", alt=True))
        self.assertIsNone(
            dashboard_module.resolve_keyboard_shortcut("1", is_keydown=False)
        )
        self.assertIsNone(
            dashboard_module.resolve_keyboard_shortcut("2", blocked_by_ui=True)
        )
        self.assertIsNone(dashboard_module.resolve_keyboard_shortcut("x"))

    def test_searchable_tickers_include_held_and_historical_only(self):
        import pandas as pd

        tx = pd.DataFrame(
            [
                ("2026-01-01", "PLN", "DEPOSIT"),
                ("2026-01-02", "AAA.WA", "BUY"),
                ("2026-01-03", "OLD.WA", "BUY"),
                ("2026-01-04", "OLD.WA", "SELL"),
                ("2026-01-05", "DIV.WA", "DIVIDEND"),
            ],
            columns=["date", "ticker", "type"],
        )
        result = dashboard_module.get_searchable_tickers(["AAA.WA", "NEW.WA"], tx)
        self.assertEqual(result, ["AAA.WA", "NEW.WA", "OLD.WA"])


if __name__ == "__main__":
    unittest.main()
