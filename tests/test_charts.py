import ast
import sys
import unittest
from pathlib import Path

import pandas as pd

APP_DIR = Path(__file__).resolve().parents[1] / "app"
sys.path.insert(0, str(APP_DIR))

from charts import (  # noqa: E402
    CASH_DONUT_COLOR,
    CASH_LABEL,
    DOWN_COLOR,
    DOWN_VOLUME_COLOR,
    UP_COLOR,
    UP_VOLUME_COLOR,
    build_candlestick_option,
    build_composition_donut_option,
    build_portfolio_history_option,
    calculate_ema,
    calculate_moving_averages,
    calculate_portfolio_metrics,
    calculate_sma,
)


def sample_ohlc(with_volume=True):
    data = {
        "Open": [10.0, 14.0],
        "High": [15.0, 16.0],
        "Low": [9.0, 11.0],
        "Close": [13.0, 12.0],
    }
    if with_volume:
        data["Volume"] = [1000.0, 2500.0]
    return pd.DataFrame(data, index=pd.DatetimeIndex(["2026-01-01", "2026-01-02"]))


class CandlestickOptionTests(unittest.TestCase):
    def test_empty_dataframe_returns_empty_option(self):
        self.assertEqual(build_candlestick_option(pd.DataFrame()), {})
        self.assertEqual(build_candlestick_option(None), {})

    def test_candlestick_data_order_is_open_close_low_high(self):
        option = build_candlestick_option(sample_ohlc(with_volume=False))
        candle_series = option["series"][0]
        self.assertEqual(candle_series["type"], "candlestick")
        # ECharts expects [open, close, low, high].
        self.assertEqual(
            candle_series["data"],
            [
                [10.0, 13.0, 9.0, 15.0],
                [14.0, 12.0, 11.0, 16.0],
            ],
        )
        self.assertEqual(option["xAxis"][0]["data"], ["2026-01-01", "2026-01-02"])

    def test_volume_panel_present_when_volume_column_has_data(self):
        option = build_candlestick_option(sample_ohlc(with_volume=True))
        self.assertEqual(len(option["grid"]), 2)
        self.assertEqual(len(option["xAxis"]), 2)
        self.assertEqual(len(option["yAxis"]), 2)
        self.assertEqual(option["dataZoom"][0]["xAxisIndex"], [0, 1])
        self.assertEqual(option["dataZoom"][1]["xAxisIndex"], [0, 1])
        volume_series = next(s for s in option["series"] if s["type"] == "bar")
        self.assertEqual(volume_series["xAxisIndex"], 1)
        self.assertEqual(volume_series["yAxisIndex"], 1)
        self.assertEqual(volume_series["data"][0]["value"], 1000.0)
        self.assertEqual(
            volume_series["data"][0]["itemStyle"]["color"], UP_VOLUME_COLOR
        )
        self.assertEqual(volume_series["data"][1]["value"], 2500.0)
        self.assertEqual(
            volume_series["data"][1]["itemStyle"]["color"], DOWN_VOLUME_COLOR
        )

    def test_no_volume_panel_when_volume_missing_or_all_nan(self):
        for frame in (
            sample_ohlc(with_volume=False),
            sample_ohlc(with_volume=True).assign(Volume=float("nan")),
        ):
            option = build_candlestick_option(frame)
            self.assertEqual(len(option["grid"]), 1)
            self.assertEqual(len(option["xAxis"]), 1)
            self.assertEqual(len(option["yAxis"]), 1)
            self.assertEqual(option["dataZoom"][0]["xAxisIndex"], [0])
            self.assertFalse(any(s["type"] == "bar" for s in option["series"]))

    def test_moving_average_series_and_legend(self):
        df = sample_ohlc(with_volume=False)
        averages = {
            "SMA 12": pd.Series(
                [float("nan"), 12.5],
                index=pd.DatetimeIndex(["2026-01-01", "2026-01-02"]),
            ),
            "EMA 50": [11.0, 11.8],
        }
        option = build_candlestick_option(df, averages=averages)
        self.assertEqual(option["legend"]["data"], ["Cena", "SMA 12", "EMA 50"])
        line_series = [s for s in option["series"] if s["type"] == "line"]
        self.assertEqual(len(line_series), 2)
        self.assertEqual(line_series[0]["name"], "SMA 12")
        self.assertEqual(line_series[0]["data"], [None, 12.5])
        self.assertEqual(line_series[1]["name"], "EMA 50")
        self.assertEqual(line_series[1]["data"], [11.0, 11.8])

    def test_transaction_markers_and_avg_price_markline(self):
        df = sample_ohlc(with_volume=False)
        tx = pd.DataFrame(
            [
                ("2026-01-01", "AAA.WA", "BUY", 5.0, 10.5),
                ("2026-01-02", "AAA.WA", "SELL", 2.0, 14.0),
                ("2026-01-02", "AAA.WA", "DIVIDEND", 0.0, 1.0),
                ("2025-12-01", "AAA.WA", "BUY", 1.0, 9.0),
            ],
            columns=["date", "ticker", "type", "shares", "price"],
        )
        option = build_candlestick_option(df, transactions=tx, avg_price=10.5)
        candle = option["series"][0]
        self.assertEqual(candle["markLine"]["data"][0]["yAxis"], 10.5)
        self.assertEqual(candle["markLine"]["tooltip"]["trigger"], "item")
        self.assertEqual(candle["markPoint"]["tooltip"]["trigger"], "item")
        points = candle["markPoint"]["data"]
        self.assertEqual(len(points), 2)
        self.assertEqual(points[0]["coord"], ["2026-01-01", 10.5])
        self.assertIn("5 × 10.50", points[0]["value"])
        self.assertEqual(points[1]["coord"], ["2026-01-02", 14.0])
        self.assertIn("2 × 14.00", points[1]["value"])

        no_avg = build_candlestick_option(df, avg_price=0)
        self.assertNotIn("markLine", no_avg["series"][0])

    def test_charts_module_does_not_import_nicegui(self):
        tree = ast.parse((APP_DIR / "charts.py").read_text(encoding="utf-8"))
        imported = set()
        for node in ast.walk(tree):
            if isinstance(node, ast.Import):
                imported.update(alias.name.split(".")[0] for alias in node.names)
            elif isinstance(node, ast.ImportFrom) and node.module:
                imported.add(node.module.split(".")[0])
        self.assertNotIn("nicegui", imported)

    def test_calculate_sma_and_ema_on_small_frame(self):
        close = pd.Series(
            [10.0, 20.0, 30.0, 40.0],
            index=pd.DatetimeIndex(
                ["2026-01-01", "2026-01-02", "2026-01-03", "2026-01-04"]
            ),
        )
        sma = calculate_sma(close, windows=(3,))["SMA 3"]
        self.assertTrue(pd.isna(sma.iloc[0]))
        self.assertTrue(pd.isna(sma.iloc[1]))
        self.assertAlmostEqual(float(sma.iloc[2]), 20.0)
        self.assertAlmostEqual(float(sma.iloc[3]), 30.0)

        # EMA(span=3, adjust=False): alpha = 0.5
        # e0=10, e1=15, e2=22.5 (first non-NaN with min_periods=3), e3=31.25
        ema = calculate_ema(close, windows=(3,))["EMA 3"]
        self.assertTrue(pd.isna(ema.iloc[0]))
        self.assertTrue(pd.isna(ema.iloc[1]))
        self.assertAlmostEqual(float(ema.iloc[2]), 22.5)
        self.assertAlmostEqual(float(ema.iloc[3]), 31.25)

        self.assertIn("SMA 3", calculate_moving_averages(close, "SMA", windows=(3,)))
        self.assertIn("EMA 3", calculate_moving_averages(close, "ema", windows=(3,)))
        self.assertEqual(calculate_sma(pd.Series(dtype=float)), {})
        self.assertEqual(calculate_ema(None), {})
        with self.assertRaisesRegex(ValueError, "Nieobsługiwany tryb średnich"):
            calculate_moving_averages(close, "WMA", windows=(3,))


def sample_portfolio_history():
    return pd.DataFrame(
        {
            "date": pd.DatetimeIndex(
                ["2026-01-01", "2026-01-02", "2026-01-03", "2026-01-04"]
            ),
            "portfolio_value": [1000.0, 1200.0, 900.0, 1100.0],
            "invested_capital": [1000.0, 1000.0, 1000.0, 1000.0],
            "profit": [0.0, 200.0, -100.0, 100.0],
            "available_funds": [200.0, 200.0, 200.0, 200.0],
        }
    )


class PortfolioHistoryOptionTests(unittest.TestCase):
    def test_empty_or_all_nan_history_returns_empty_option(self):
        self.assertEqual(build_portfolio_history_option(pd.DataFrame()), {})
        self.assertEqual(build_portfolio_history_option(None), {})
        unavailable = sample_portfolio_history().assign(
            portfolio_value=float("nan"), profit=float("nan")
        )
        self.assertEqual(build_portfolio_history_option(unavailable, "value"), {})
        self.assertEqual(build_portfolio_history_option(unavailable, "profit"), {})
        self.assertEqual(
            build_portfolio_history_option(unavailable, "drawdown_pct"), {}
        )

    def test_value_mode_starts_y_axis_at_zero_with_both_series(self):
        option = build_portfolio_history_option(
            sample_portfolio_history(), mode="value"
        )
        self.assertEqual(option["yAxis"]["min"], 0)
        self.assertEqual(
            [s["name"] for s in option["series"]],
            ["Wartość portfela", "Kapitał wpłacony"],
        )
        self.assertEqual(
            [pt["value"] for pt in option["series"][0]["data"]],
            [1000.0, 1200.0, 900.0, 1100.0],
        )
        self.assertEqual(option["series"][1]["data"], [1000.0, 1000.0, 1000.0, 1000.0])
        self.assertEqual(option["series"][0]["data"][1]["available_funds"], 200.0)
        self.assertEqual(len(option["dataZoom"]), 2)
        visual_map = option["visualMap"]
        self.assertEqual(visual_map["seriesIndex"], 0)
        self.assertEqual(visual_map["dimension"], 0)
        # sample_portfolio_history profit: [0, +200, -100, +100] -> green [0..1], red [2], green [3]
        self.assertEqual(
            visual_map["pieces"],
            [
                {"gte": -0.5, "lt": 1.5, "color": UP_COLOR},
                {"gte": 1.5, "lt": 2.5, "color": DOWN_COLOR},
                {"gte": 2.5, "lte": 3.5, "color": UP_COLOR},
            ],
        )

    def test_profit_mode_marks_zero_baseline(self):
        option = build_portfolio_history_option(
            sample_portfolio_history(), mode="profit"
        )
        self.assertEqual(option["series"][0]["name"], "Zysk")
        self.assertEqual(
            [pt["value"] for pt in option["series"][0]["data"]],
            [0.0, 200.0, -100.0, 100.0],
        )
        self.assertEqual(option["series"][0]["markLine"]["data"], [{"yAxis": 0}])
        self.assertNotIn("min", option["yAxis"])
        self.assertEqual(option["visualMap"]["dimension"], 0)
        self.assertEqual(
            option["visualMap"]["pieces"],
            [
                {"gte": -0.5, "lt": 1.5, "color": UP_COLOR},
                {"gte": 1.5, "lt": 2.5, "color": DOWN_COLOR},
                {"gte": 2.5, "lte": 3.5, "color": UP_COLOR},
            ],
        )

    def test_profit_pct_handles_zero_invested_capital(self):
        df = sample_portfolio_history()
        df.loc[0, "invested_capital"] = 0.0
        option = build_portfolio_history_option(df, mode="profit_pct")
        self.assertEqual(option["series"][0]["name"], "Zysk %")
        self.assertEqual(
            [pt["value"] for pt in option["series"][0]["data"]],
            [None, 20.0, -10.0, 10.0],
        )
        self.assertEqual(option["visualMap"]["dimension"], 0)
        self.assertEqual(
            option["visualMap"]["pieces"],
            [
                {"gte": -0.5, "lt": 1.5, "color": UP_COLOR},
                {"gte": 1.5, "lt": 2.5, "color": DOWN_COLOR},
                {"gte": 2.5, "lte": 3.5, "color": UP_COLOR},
            ],
        )

    def test_drawdown_pct_uses_full_history_peak_when_sliced(self):
        full = sample_portfolio_history()
        sliced = full.iloc[2:].copy()
        metrics = calculate_portfolio_metrics(full)
        self.assertAlmostEqual(float(metrics.iloc[0]["drawdown_pct"]), 0.0)
        self.assertAlmostEqual(float(metrics.iloc[1]["drawdown_pct"]), 0.0)
        self.assertAlmostEqual(float(metrics.iloc[2]["drawdown_pct"]), -25.0)
        self.assertAlmostEqual(
            float(metrics.iloc[3]["drawdown_pct"]), (1100.0 - 1200.0) / 1200.0 * 100
        )

        option = build_portfolio_history_option(
            sliced, mode="drawdown_pct", full_history=full
        )
        self.assertEqual(option["yAxis"]["max"], 0)
        values = [pt["value"] for pt in option["series"][0]["data"]]
        self.assertAlmostEqual(values[0], -25.0)
        self.assertAlmostEqual(values[1], (1100.0 - 1200.0) / 1200.0 * 100)

    def test_drawdown_pct_ignores_deposits_and_withdrawals(self):
        # Day 2 drops -25% (profit 200 -> -100 on prev value 1200) despite a +1000 deposit.
        with_deposit = pd.DataFrame(
            {
                "date": pd.DatetimeIndex(["2026-01-01", "2026-01-02", "2026-01-03"]),
                "portfolio_value": [1000.0, 1200.0, 1900.0],
                "invested_capital": [1000.0, 1000.0, 2000.0],
                "profit": [0.0, 200.0, -100.0],
                "available_funds": [0.0, 0.0, 1000.0],
            }
        )
        metrics_deposit = calculate_portfolio_metrics(with_deposit)
        self.assertAlmostEqual(float(metrics_deposit.iloc[0]["drawdown_pct"]), 0.0)
        self.assertAlmostEqual(float(metrics_deposit.iloc[1]["drawdown_pct"]), 0.0)
        self.assertAlmostEqual(float(metrics_deposit.iloc[2]["drawdown_pct"]), -25.0)

        # Flat market with a -500 withdrawal must have 0% drawdown.
        with_withdrawal = pd.DataFrame(
            {
                "date": pd.DatetimeIndex(["2026-01-01", "2026-01-02"]),
                "portfolio_value": [1000.0, 500.0],
                "invested_capital": [1000.0, 500.0],
                "profit": [0.0, 0.0],
                "available_funds": [0.0, 0.0],
            }
        )
        metrics_withdrawal = calculate_portfolio_metrics(with_withdrawal)
        self.assertAlmostEqual(float(metrics_withdrawal.iloc[1]["drawdown_pct"]), 0.0)

    def test_invalid_mode_raises(self):
        with self.assertRaisesRegex(ValueError, "Nieobsługiwany tryb"):
            build_portfolio_history_option(sample_portfolio_history(), mode="unknown")


class CompositionDonutOptionTests(unittest.TestCase):
    def test_empty_or_zero_composition_returns_empty_option(self):
        self.assertEqual(build_composition_donut_option(pd.DataFrame()), {})
        self.assertEqual(build_composition_donut_option(None), {})
        zero_df = pd.DataFrame([{"ticker": "PLN", "value": 0.0, "percentage": 0.0}])
        self.assertEqual(build_composition_donut_option(zero_df), {})

    def test_donut_shows_total_cash_and_weights(self):
        comp = pd.DataFrame(
            [
                {"ticker": "AAA.WA", "value": 750.0, "percentage": 75.0},
                {"ticker": "PLN", "value": 250.0, "percentage": 25.0},
            ]
        )
        option = build_composition_donut_option(comp)
        self.assertEqual(option["title"]["text"], "1 000,00 PLN")
        pie = option["series"][0]
        self.assertEqual(pie["type"], "pie")
        self.assertEqual(pie["radius"], ["52%", "76%"])
        self.assertEqual(pie["data"][0]["name"], "AAA.WA")
        self.assertFalse(pie["data"][0]["is_cash"])
        self.assertEqual(pie["data"][1]["name"], CASH_LABEL)
        self.assertTrue(pie["data"][1]["is_cash"])
        self.assertEqual(pie["data"][1]["itemStyle"]["color"], CASH_DONUT_COLOR)
        self.assertIn(":formatter", option["legend"])


if __name__ == "__main__":
    unittest.main()
