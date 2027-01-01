import os
import sys
import tempfile
import unittest
from pathlib import Path
from unittest.mock import patch

import pandas as pd

APP_DIR = Path(__file__).resolve().parents[1] / "app"
sys.path.insert(0, str(APP_DIR))

import database  # noqa: E402
import main as main_module  # noqa: E402
import portfolio as portfolio_module  # noqa: E402
from portfolio import Portfolio  # noqa: E402


class Stage5Tests(unittest.TestCase):
    def setUp(self):
        self.temp_dir = tempfile.TemporaryDirectory()
        self.addCleanup(self.temp_dir.cleanup)
        self.original_db_file = database.DB_FILE
        database.DB_FILE = os.path.join(self.temp_dir.name, "stage5.duckdb")
        self.addCleanup(self._restore_db)
        cache_path = Path(self.temp_dir.name) / "market_cache.json"
        cache_patcher = patch.object(portfolio_module, "MARKET_CACHE_FILE", cache_path)
        cache_patcher.start()
        self.addCleanup(cache_patcher.stop)

    def _restore_db(self):
        database.DB_FILE = self.original_db_file

    def test_form_field_validation_and_duplicate_detection(self):
        errors_buy = main_module.validate_transaction_form_fields(
            "", "PLN", "BUY", 0, -5, "", -1
        )
        self.assertIn("date", errors_buy)
        self.assertIn("ticker", errors_buy)
        self.assertIn("shares", errors_buy)
        self.assertIn("price", errors_buy)
        self.assertIn("currency", errors_buy)
        self.assertIn("commission", errors_buy)

        errors_deposit = main_module.validate_transaction_form_fields(
            "2026-01-01", "", "DEPOSIT", None, 1000, "PLN", None
        )
        self.assertEqual(errors_deposit, {})

        existing = pd.DataFrame(
            [
                {
                    "date": "2026-01-02",
                    "ticker": "AAA.WA",
                    "type": "BUY",
                    "shares": 2.5,
                    "price": 100.0,
                }
            ]
        )
        dup_candidate = pd.DataFrame(
            [
                {
                    "date": "2026-01-02",
                    "ticker": "aaa.wa",
                    "type": "BUY",
                    "shares": 2.5,
                    "price": 100.0,
                }
            ]
        )
        diff_candidate = pd.DataFrame(
            [
                {
                    "date": "2026-01-03",
                    "ticker": "AAA.WA",
                    "type": "BUY",
                    "shares": 2.5,
                    "price": 100.0,
                }
            ]
        )
        self.assertEqual(
            len(main_module.find_duplicate_transactions(existing, dup_candidate)), 1
        )
        self.assertEqual(
            main_module.find_duplicate_transactions(existing, diff_candidate), []
        )

    def test_csv_preview_blocks_invalid_rows_and_scopes_duplicates_per_portfolio(self):
        database.init_db()
        ike_id = int(database.list_portfolios().iloc[0]["id"])
        oki_id = database.create_portfolio("OKI")
        database.add_transactions(
            "2026-01-02", "AAA.WA", "BUY", 2.0, 100.0, portfolio_id=ike_id
        )

        csv_with_error = (
            "date,ticker,type,shares,price,currency,commission\n"
            "2026-01-02,AAA.WA,BUY,2,100,PLN,0\n"
            "2026-01-03,BBB.WA,BUY,-1,50,PLN,0\n"
        ).encode("utf-8")
        preview_ike = main_module.preview_csv_import(
            csv_with_error, database.get_all_transactions(ike_id)
        )
        self.assertEqual(len(preview_ike["errors"]), 1)
        self.assertEqual(preview_ike["errors"][0]["row"], 3)
        self.assertEqual(len(preview_ike["duplicates"]), 1)
        # Nothing written to DB during preview/error.
        self.assertEqual(len(database.get_all_transactions(ike_id)), 1)

        valid_csv = (
            "date,ticker,type,shares,price,currency,commission\n"
            "2026-01-02,AAA.WA,BUY,2,100,PLN,0\n"
        ).encode("utf-8")
        # Duplicate in IKE, NOT a duplicate in empty OKI.
        self.assertEqual(
            len(
                main_module.preview_csv_import(
                    valid_csv, database.get_all_transactions(ike_id)
                )["duplicates"]
            ),
            1,
        )
        self.assertEqual(
            main_module.preview_csv_import(
                valid_csv, database.get_all_transactions(oki_id)
            )["duplicates"],
            [],
        )

    def test_restore_deleted_transaction_from_audit(self):
        database.init_db()
        ike_id = int(database.list_portfolios().iloc[0]["id"])
        database.add_transactions(
            "2026-01-05",
            "VWCE.DE",
            "BUY",
            0.25,
            512.5,
            "PLN",
            2.5,
            portfolio_id=ike_id,
        )
        tx_id = int(database.get_all_transactions(ike_id).iloc[0]["id"])
        database.delete_transaction(tx_id)
        self.assertTrue(database.get_all_transactions(ike_id).empty)

        restored_id = database.restore_deleted_transaction(transaction_id=tx_id)
        self.assertIsInstance(restored_id, int)
        rows = database.get_all_transactions(ike_id)
        self.assertEqual(len(rows), 1)
        restored = rows.iloc[0]
        self.assertEqual(restored["ticker"], "VWCE.DE")
        self.assertEqual(restored["type"], "BUY")
        self.assertAlmostEqual(float(restored["shares"]), 0.25)
        self.assertAlmostEqual(float(restored["price"]), 512.5)
        self.assertAlmostEqual(float(restored["commission"]), 2.5)
        self.assertEqual(int(restored["portfolio_id"]), ike_id)

        audit = database.get_transaction_audit()
        self.assertEqual(audit["action"].tolist(), ["DELETE", "RESTORE"])

    def test_export_filename_and_csv_round_trip_all_operation_types(self):
        self.assertEqual(
            main_module.build_export_filename("IKE", "csv", export_date="2027-03-01"),
            "stockflow-IKE-2027-03-01.csv",
        )
        database.init_db()
        source_id = int(database.list_portfolios().iloc[0]["id"])
        target_id = database.create_portfolio("EMPTY")

        database.add_transactions(
            "2026-01-01",
            "PLN",
            "DEPOSIT",
            0.0,
            5000.0,
            "PLN",
            0.0,
            portfolio_id=source_id,
        )
        database.add_transactions(
            "2026-01-02",
            "AAA.WA",
            "BUY",
            2.123456,
            100.25,
            "PLN",
            3.5,
            portfolio_id=source_id,
        )
        database.add_transactions(
            "2026-01-03",
            "AAA.WA",
            "DIVIDEND",
            0.0,
            25.0,
            "PLN",
            0.0,
            portfolio_id=source_id,
        )
        database.add_transactions(
            "2026-01-04",
            "AAA.WA",
            "SELL",
            1.123456,
            120.5,
            "PLN",
            2.0,
            portfolio_id=source_id,
        )
        database.add_transactions(
            "2026-01-05",
            "PLN",
            "WITHDRAW",
            0.0,
            500.0,
            "PLN",
            0.0,
            portfolio_id=source_id,
        )

        csv_bytes = database.export_transactions_csv(source_id).encode("utf-8")
        preview = main_module.preview_csv_import(
            csv_bytes, database.get_all_transactions(target_id)
        )
        self.assertEqual(preview["errors"], [])
        self.assertEqual(preview["duplicates"], [])
        database.add_transactions_df(preview["prepared_df"], target_id)

        source_tx = database.get_all_transactions(source_id)
        target_tx = database.get_all_transactions(target_id)
        self.assertEqual(len(target_tx), len(source_tx))
        self.assertAlmostEqual(
            float(target_tx.loc[target_tx["type"].eq("DEPOSIT"), "price"].sum()),
            float(source_tx.loc[source_tx["type"].eq("DEPOSIT"), "price"].sum()),
        )

        source_pos = Portfolio(source_tx, refresh_prices=False).get_positions()
        target_pos = Portfolio(target_tx, refresh_prices=False).get_positions()
        self.assertEqual(source_pos["ticker"].tolist(), target_pos["ticker"].tolist())
        for col in ("shares", "average_price"):
            for s_val, t_val in zip(source_pos[col], target_pos[col]):
                if pd.isna(s_val):
                    self.assertTrue(pd.isna(t_val))
                else:
                    self.assertAlmostEqual(float(s_val), float(t_val), places=6)


if __name__ == "__main__":
    unittest.main()
