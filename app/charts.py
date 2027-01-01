import json

import pandas as pd
from constants import DEFAULT_CURRENCY, SMA_WINDOWS
from transaction_rules import BUY, SECURITY_OPERATION_TYPES

UP_COLOR = "#22c55e"
DOWN_COLOR = "#ef4444"
UP_VOLUME_COLOR = "rgba(34, 197, 94, 0.55)"
DOWN_VOLUME_COLOR = "rgba(239, 68, 68, 0.55)"
AVG_PRICE_COLOR = "#38bdf8"
MA_PALETTE = ("#60a5fa", "#fbbf24", "#e2e8f0", "#fb923c")
VALUE_COLOR = "#3b82f6"
VALUE_AREA_COLOR = "rgba(59, 130, 246, 0.14)"
CAPITAL_COLOR = "#cbd5e1"
PROFIT_AREA_COLOR = "rgba(34, 197, 94, 0.14)"
LOSS_AREA_COLOR = "rgba(239, 68, 68, 0.18)"
PORTFOLIO_CHART_MODES = (
    ("value", "Wartość"),
    ("profit", "Zysk"),
    ("profit_pct", "Zysk %"),
    ("drawdown_pct", "Drawdown %"),
)
CASH_DONUT_COLOR = "#64748b"
CASH_LABEL = "Gotówka"
DONUT_PALETTE = (
    "#60a5fa",
    "#34d399",
    "#fbbf24",
    "#f87171",
    "#a78bfa",
    "#f472b6",
    "#2dd4bf",
    "#818cf8",
    "#e879f9",
    "#fb923c",
    "#4ade80",
    "#38bdf8",
    "#fb7185",
    "#c084fc",
    "#5eead4",
    "#fde047",
)


def _to_float_or_none(value):
    return None if pd.isna(value) else float(value)


def calculate_sma(close, windows=SMA_WINDOWS):
    if close is None or close.empty:
        return {}
    series = pd.to_numeric(close, errors="coerce")
    return {f"SMA {window}": series.rolling(window=window).mean() for window in windows}


def calculate_ema(close, windows=SMA_WINDOWS):
    if close is None or close.empty:
        return {}
    series = pd.to_numeric(close, errors="coerce")
    return {
        f"EMA {window}": series.ewm(
            span=window, adjust=False, min_periods=window
        ).mean()
        for window in windows
    }


def calculate_moving_averages(close, mode="SMA", windows=SMA_WINDOWS):
    mode_upper = (mode or "SMA").strip().upper()
    if mode_upper == "SMA":
        return calculate_sma(close, windows=windows)
    if mode_upper == "EMA":
        return calculate_ema(close, windows=windows)
    raise ValueError(f"Nieobsługiwany tryb średnich: {mode}")


def _build_tooltip_formatter():
    return (
        "(params) => { "
        "if (!params || !params.length) return ''; "
        "const date = params[0].axisValue; "
        "const lines = [`<b>${date}</b>`]; "
        "const fmt = (n) => Number(n).toLocaleString('pl-PL', "
        "{ minimumFractionDigits: 2, maximumFractionDigits: 2 }); "
        "for (const p of params) { "
        "if (p.seriesType === 'candlestick') { "
        "const v = p.value; "
        "const o = Number(v[1]); const c = Number(v[2]); "
        "const l = Number(v[3]); const h = Number(v[4]); "
        "const chg = o > 0 ? ((c - o) / o) * 100 : 0; "
        "const sign = chg > 0 ? '+' : ''; "
        "const col = c >= o ? '#22c55e' : '#ef4444'; "
        "lines.push(`O: ${fmt(o)} · H: ${fmt(h)}<br/>"
        "L: ${fmt(l)} · C: ${fmt(c)} "
        '<span style="color:${col}">(${sign}${fmt(chg)}%)</span>`); '
        "} else if (p.seriesType === 'bar') { "
        "const vol = p.value && typeof p.value === 'object' ? p.value.value : p.value; "
        "if (vol != null) lines.push(`Wolumen: ${Number(vol).toLocaleString('pl-PL')}`); "
        "} else if (p.value != null) { "
        "lines.push(`${p.marker}${p.seriesName}: ${fmt(p.value)}`); "
        "} } "
        "return lines.join('<br/>'); }"
    )


def _build_transaction_mark_points(transactions, valid_dates):
    if transactions is None or transactions.empty:
        return []

    security_tx = transactions[
        transactions["type"].isin(SECURITY_OPERATION_TYPES)
    ].copy()
    if security_tx.empty:
        return []

    points = []
    for record in security_tx.to_dict("records"):
        tx_date = pd.Timestamp(record["date"]).strftime("%Y-%m-%d")
        if tx_date not in valid_dates:
            continue
        op_type = str(record["type"]).upper()
        shares = float(record["shares"])
        price = float(record["price"])
        is_buy = op_type == BUY
        label = "Kupno" if is_buy else "Sprzedaż"
        color = UP_COLOR if is_buy else DOWN_COLOR
        points.append(
            {
                "name": label,
                "coord": [tx_date, price],
                "value": f"{label}: {shares:g} × {price:.2f} PLN",
                "symbol": "triangle",
                "symbolSize": 12,
                "symbolRotate": 0 if is_buy else 180,
                "itemStyle": {"color": color},
                "label": {"show": False},
                "tooltip": {"formatter": "{b}<br/>{c}"},
            }
        )
    return points


def build_candlestick_option(df, averages=None, transactions=None, avg_price=None):
    if df is None or df.empty:
        return {}

    frame = df.sort_index().copy()
    dates = [pd.Timestamp(index).strftime("%Y-%m-%d") for index in frame.index]
    date_set = set(dates)

    # ECharts candlestick expects [open, close, low, high].
    ohlc_data = [
        [float(row.Open), float(row.Close), float(row.Low), float(row.High)]
        for row in frame.itertuples(index=False)
    ]

    volume_series = None
    if "Volume" in frame.columns:
        numeric_volume = pd.to_numeric(frame["Volume"], errors="coerce")
        if numeric_volume.notna().any():
            volume_series = [
                {
                    "value": _to_float_or_none(vol),
                    "itemStyle": {
                        "color": UP_VOLUME_COLOR
                        if close >= open_
                        else DOWN_VOLUME_COLOR
                    },
                }
                for open_, close, vol in zip(
                    frame["Open"], frame["Close"], numeric_volume
                )
            ]

    has_volume = volume_series is not None

    candlestick_series = {
        "name": "Cena",
        "type": "candlestick",
        "xAxisIndex": 0,
        "yAxisIndex": 0,
        "data": ohlc_data,
        "itemStyle": {
            "color": UP_COLOR,
            "color0": DOWN_COLOR,
            "borderColor": UP_COLOR,
            "borderColor0": DOWN_COLOR,
        },
    }

    if avg_price is not None and not pd.isna(avg_price) and float(avg_price) > 0:
        avg_val = float(avg_price)
        candlestick_series["markLine"] = {
            "symbol": ["none", "none"],
            "silent": False,
            "lineStyle": {
                "color": AVG_PRICE_COLOR,
                "type": "dashed",
                "width": 1.5,
            },
            "label": {
                "formatter": f"Śr. zakup: {avg_val:.2f}",
                "color": AVG_PRICE_COLOR,
                "position": "insideEndTop",
            },
            "tooltip": {
                "trigger": "item",
                "formatter": f"Śr. cena zakupu: {avg_val:.2f} PLN",
            },
            "data": [{"yAxis": avg_val, "name": "Śr. cena zakupu"}],
        }

    mark_points = _build_transaction_mark_points(transactions, date_set)
    if mark_points:
        candlestick_series["markPoint"] = {
            "tooltip": {"trigger": "item", "formatter": "{b}<br/>{c}"},
            "data": mark_points,
        }

    series = [candlestick_series]
    legend_data = ["Cena"]

    if averages:
        for idx, (label, values) in enumerate(averages.items()):
            color = MA_PALETTE[idx % len(MA_PALETTE)]
            if isinstance(values, pd.Series):
                aligned = values.reindex(frame.index)
                line_data = [_to_float_or_none(v) for v in aligned]
            else:
                line_data = [_to_float_or_none(v) for v in values]
            legend_data.append(label)
            series.append(
                {
                    "name": label,
                    "type": "line",
                    "xAxisIndex": 0,
                    "yAxisIndex": 0,
                    "data": line_data,
                    "smooth": False,
                    "showSymbol": False,
                    "lineStyle": {"width": 1.5, "color": color},
                    "itemStyle": {"color": color},
                }
            )

    if has_volume:
        series.append(
            {
                "name": "Wolumen",
                "type": "bar",
                "xAxisIndex": 1,
                "yAxisIndex": 1,
                "data": volume_series,
            }
        )
        grids = [
            {"left": 65, "right": 24, "top": 48, "height": "54%"},
            {"left": 65, "right": 24, "top": "70%", "height": "14%"},
        ]
        x_axes = [
            {
                "type": "category",
                "gridIndex": 0,
                "data": dates,
                "boundaryGap": True,
                "axisLine": {"onZero": False},
                "axisLabel": {"show": False},
                "axisTick": {"show": False},
                "splitLine": {"show": False},
            },
            {
                "type": "category",
                "gridIndex": 1,
                "data": dates,
                "boundaryGap": True,
                "axisLine": {"onZero": False},
                "axisTick": {"show": False},
                "splitLine": {"show": False},
            },
        ]
        y_axes = [
            {
                "type": "value",
                "gridIndex": 0,
                "scale": True,
                "splitArea": {"show": False},
            },
            {
                "type": "value",
                "gridIndex": 1,
                "scale": True,
                "splitNumber": 2,
                "axisLabel": {"show": False},
                "axisLine": {"show": False},
                "axisTick": {"show": False},
                "splitLine": {"show": False},
            },
        ]
        zoom_axes = [0, 1]
    else:
        grids = [{"left": 65, "right": 24, "top": 48, "bottom": 68}]
        x_axes = [
            {
                "type": "category",
                "gridIndex": 0,
                "data": dates,
                "boundaryGap": True,
                "axisLine": {"onZero": False},
                "splitLine": {"show": False},
            }
        ]
        y_axes = [
            {
                "type": "value",
                "gridIndex": 0,
                "scale": True,
                "splitArea": {"show": False},
            }
        ]
        zoom_axes = [0]

    return {
        "backgroundColor": "transparent",
        "animation": False,
        "legend": {
            "top": 8,
            "data": legend_data,
            "textStyle": {"color": "#cbd5e1"},
        },
        "tooltip": {
            "trigger": "axis",
            "axisPointer": {"type": "cross"},
            ":formatter": _build_tooltip_formatter(),
        },
        "axisPointer": {
            "link": [{"xAxisIndex": "all"}],
        },
        "grid": grids,
        "xAxis": x_axes,
        "yAxis": y_axes,
        "dataZoom": [
            {
                "type": "inside",
                "xAxisIndex": zoom_axes,
                "start": 0,
                "end": 100,
            },
            {
                "type": "slider",
                "xAxisIndex": zoom_axes,
                "bottom": 12,
                "height": 22,
                "start": 0,
                "end": 100,
            },
        ],
        "series": series,
    }


def _build_loss_visual_map_pieces(profit_values):
    pieces = []
    current_color = None
    run_start = 0

    for idx, value in enumerate(profit_values):
        is_loss = value is not None and not pd.isna(value) and float(value) < 0
        color = DOWN_COLOR if is_loss else UP_COLOR
        if current_color is None:
            current_color = color
            run_start = idx
        elif color != current_color:
            pieces.append(
                {
                    "gte": run_start - 0.5,
                    "lt": idx - 0.5,
                    "color": current_color,
                }
            )
            current_color = color
            run_start = idx

    if current_color is not None:
        pieces.append(
            {
                "gte": run_start - 0.5,
                "lte": len(profit_values) - 0.5,
                "color": current_color,
            }
        )
    return pieces


def _build_portfolio_tooltip_formatter(mode):
    extra_line = ""
    if mode == "profit_pct":
        extra_line = (
            "if (d.value != null) lines.push(`Zysk %: ${fmtSignedPct(d.value)}`); "
        )
    elif mode == "drawdown_pct":
        extra_line = (
            "if (d.value != null) lines.push(`Drawdown %: ${fmtPct(d.value)}`); "
        )
    return (
        "(params) => { "
        "if (!params || !params.length) return ''; "
        "const p = params[0]; const d = p.data || {}; "
        "const fmtMoney = (n) => n == null ? 'Brak danych' : "
        "`${Number(n).toLocaleString('pl-PL', "
        "{ minimumFractionDigits: 2, maximumFractionDigits: 2 })} PLN`; "
        "const fmtPct = (n) => `${Number(n).toLocaleString('pl-PL', "
        "{ minimumFractionDigits: 2, maximumFractionDigits: 2 })}%`; "
        "const fmtSignedPct = (n) => { const v = Number(n); "
        "return `${v > 0 ? '+' : ''}${fmtPct(v)}`; }; "
        "const lines = [`<b>${p.axisValue}</b>`]; "
        f"{extra_line}"
        "lines.push(`Wartość: ${fmtMoney(d.portfolio_value)}`); "
        "lines.push(`Kapitał: ${fmtMoney(d.invested_capital)}`); "
        "lines.push(`Zysk: ${fmtMoney(d.profit)}`); "
        "lines.push(`Wolne środki: ${fmtMoney(d.available_funds)}`); "
        "return lines.join('<br/>'); }"
    )


def calculate_portfolio_metrics(df):
    if df is None or df.empty:
        return pd.DataFrame(columns=["date", "profit_pct", "drawdown_pct"])
    frame = df.sort_values(by="date").copy()
    portfolio_value = pd.to_numeric(frame["portfolio_value"], errors="coerce")
    invested_capital = pd.to_numeric(frame["invested_capital"], errors="coerce")
    profit = pd.to_numeric(frame["profit"], errors="coerce")

    valid_pct = invested_capital.ne(0) & profit.notna() & invested_capital.notna()
    profit_pct = pd.Series(float("nan"), index=frame.index)
    profit_pct.loc[valid_pct] = (
        profit.loc[valid_pct] / invested_capital.loc[valid_pct] * 100
    )

    index_values = []
    current_index = None
    prev_pv = None
    prev_profit = None
    for pv, pr in zip(portfolio_value, profit):
        if pd.isna(pv) or pd.isna(pr):
            index_values.append(float("nan"))
            continue
        pv_f = float(pv)
        pr_f = float(pr)
        if current_index is None:
            if pv_f > 0:
                current_index = 1.0
                prev_pv = pv_f
                prev_profit = pr_f
                index_values.append(current_index)
            else:
                index_values.append(float("nan"))
            continue
        if prev_pv is not None and prev_pv > 0:
            daily_return = (pr_f - prev_profit) / prev_pv
            current_index *= 1.0 + daily_return
        prev_pv = pv_f
        prev_profit = pr_f
        index_values.append(current_index)

    return_index = pd.Series(index_values, index=frame.index, dtype=float)
    peak = return_index.cummax()
    valid_dd = return_index.notna() & peak.notna() & peak.gt(0)
    drawdown_pct = pd.Series(float("nan"), index=frame.index, dtype=float)
    drawdown_pct.loc[valid_dd] = (
        (return_index.loc[valid_dd] - peak.loc[valid_dd]) / peak.loc[valid_dd] * 100
    )
    return pd.DataFrame(
        {
            "date": frame["date"],
            "profit_pct": profit_pct,
            "drawdown_pct": drawdown_pct,
        },
        index=frame.index,
    )


def build_portfolio_history_option(df, mode="value", full_history=None):
    valid_modes = {key for key, _ in PORTFOLIO_CHART_MODES}
    if mode not in valid_modes:
        raise ValueError(f"Nieobsługiwany tryb wykresu portfela: {mode}")
    if df is None or df.empty:
        return {}

    frame = df.sort_values(by="date").copy()
    # Compute drawdown/metrics on full history when supplied so short ranges keep the true peak.
    metrics_source = (
        full_history.sort_values(by="date")
        if full_history is not None and not full_history.empty
        else frame
    )
    metrics_all = calculate_portfolio_metrics(metrics_source)
    metrics_by_date = metrics_all.drop_duplicates(
        subset=["date"], keep="last"
    ).set_index("date")
    frame_dates = frame["date"]
    profit_pct = metrics_by_date["profit_pct"].reindex(frame_dates).to_numpy()
    drawdown_pct = metrics_by_date["drawdown_pct"].reindex(frame_dates).to_numpy()

    dates = [pd.Timestamp(value).strftime("%Y-%m-%d") for value in frame["date"]]
    portfolio_values = pd.to_numeric(frame["portfolio_value"], errors="coerce")
    invested_values = pd.to_numeric(frame["invested_capital"], errors="coerce")
    profit_values = pd.to_numeric(frame["profit"], errors="coerce")
    if "available_funds" in frame.columns:
        cash_values = pd.to_numeric(frame["available_funds"], errors="coerce")
    else:
        cash_values = pd.Series(float("nan"), index=frame.index)

    if mode == "value":
        primary_values = portfolio_values.tolist()
    elif mode == "profit":
        primary_values = profit_values.tolist()
    elif mode == "profit_pct":
        primary_values = list(profit_pct)
    else:
        primary_values = list(drawdown_pct)

    non_null_primary = [_to_float_or_none(v) for v in primary_values]
    valid_primary = [v for v in non_null_primary if v is not None]
    if not valid_primary:
        return {}

    primary_points = [
        {
            "value": value,
            "portfolio_value": _to_float_or_none(pv),
            "invested_capital": _to_float_or_none(ic),
            "profit": _to_float_or_none(pr),
            "available_funds": _to_float_or_none(af),
        }
        for value, pv, ic, pr, af in zip(
            non_null_primary,
            portfolio_values,
            invested_values,
            profit_values,
            cash_values,
        )
    ]

    y_axis = {"type": "value", "splitArea": {"show": False}}
    visual_map = None

    if mode == "value":
        all_non_null = [
            v
            for v in (
                *valid_primary,
                *(_to_float_or_none(x) for x in invested_values),
            )
            if v is not None
        ]
        if all_non_null and min(all_non_null) >= 0:
            y_axis["min"] = 0
        visual_map = {
            "show": False,
            "seriesIndex": 0,
            "dimension": 0,
            "pieces": _build_loss_visual_map_pieces(profit_values.tolist()),
        }
        series = [
            {
                "name": "Wartość portfela",
                "type": "line",
                "data": primary_points,
                "smooth": False,
                "showSymbol": False,
                "lineStyle": {"width": 2},
                "areaStyle": {"opacity": 0.16},
            },
            {
                "name": "Kapitał wpłacony",
                "type": "line",
                "data": [_to_float_or_none(v) for v in invested_values],
                "smooth": False,
                "showSymbol": False,
                "lineStyle": {"width": 2, "type": "dashed", "color": CAPITAL_COLOR},
                "itemStyle": {"color": CAPITAL_COLOR},
            },
        ]
        legend_data = ["Wartość portfela", "Kapitał wpłacony"]
    elif mode in {"profit", "profit_pct"}:
        is_pct = mode == "profit_pct"
        series_name = "Zysk %" if is_pct else "Zysk"
        if min(valid_primary) >= 0:
            y_axis["min"] = 0
        elif max(valid_primary) <= 0:
            y_axis["max"] = 0
        if is_pct:
            y_axis["axisLabel"] = {"formatter": "{value}%"}
        visual_map = {
            "show": False,
            "seriesIndex": 0,
            "dimension": 0,
            "pieces": _build_loss_visual_map_pieces(non_null_primary),
        }
        series = [
            {
                "name": series_name,
                "type": "line",
                "data": primary_points,
                "smooth": False,
                "showSymbol": False,
                "lineStyle": {"width": 2},
                "areaStyle": {"opacity": 0.16},
                "markLine": {
                    "symbol": ["none", "none"],
                    "silent": True,
                    "lineStyle": {"color": "#64748b", "type": "dashed", "width": 1},
                    "label": {"show": False},
                    "data": [{"yAxis": 0}],
                },
            }
        ]
        legend_data = [series_name]
    else:
        y_axis["max"] = 0
        y_axis["axisLabel"] = {"formatter": "{value}%"}
        series = [
            {
                "name": "Drawdown %",
                "type": "line",
                "data": primary_points,
                "smooth": False,
                "showSymbol": False,
                "lineStyle": {"width": 2, "color": DOWN_COLOR},
                "itemStyle": {"color": DOWN_COLOR},
                "areaStyle": {"color": LOSS_AREA_COLOR},
                "markLine": {
                    "symbol": ["none", "none"],
                    "silent": True,
                    "lineStyle": {"color": "#64748b", "type": "dashed", "width": 1},
                    "label": {"show": False},
                    "data": [{"yAxis": 0}],
                },
            }
        ]
        legend_data = ["Drawdown %"]

    option = {
        "backgroundColor": "transparent",
        "animation": False,
        "legend": {
            "top": 8,
            "data": legend_data,
            "textStyle": {"color": "#cbd5e1"},
        },
        "tooltip": {
            "trigger": "axis",
            "axisPointer": {"type": "line"},
            ":formatter": _build_portfolio_tooltip_formatter(mode),
        },
        "grid": {"left": 70, "right": 24, "top": 48, "bottom": 68},
        "xAxis": {
            "type": "category",
            "data": dates,
            "boundaryGap": False,
            "axisLine": {"onZero": False},
            "splitLine": {"show": False},
        },
        "yAxis": y_axis,
        "dataZoom": [
            {"type": "inside", "xAxisIndex": [0], "start": 0, "end": 100},
            {
                "type": "slider",
                "xAxisIndex": [0],
                "bottom": 12,
                "height": 22,
                "start": 0,
                "end": 100,
            },
        ],
        "series": series,
    }
    if visual_map is not None:
        option["visualMap"] = visual_map
    return option


def _format_pln_pl(value):
    return f"{float(value):,.2f}".replace(",", " ").replace(".", ",") + " PLN"


def build_composition_donut_option(composition_df):
    if composition_df is None or composition_df.empty:
        return {}
    values = pd.to_numeric(composition_df["value"], errors="coerce")
    total_value = float(values.sum(min_count=1))
    if pd.isna(total_value) or total_value <= 0:
        return {}

    data = []
    legend_meta = {}
    color_idx = 0
    for record in composition_df.to_dict("records"):
        raw_value = float(record["value"])
        if pd.isna(raw_value) or raw_value <= 0:
            continue
        raw_ticker = str(record["ticker"])
        is_cash = raw_ticker == DEFAULT_CURRENCY or raw_ticker == CASH_LABEL
        name = CASH_LABEL if is_cash else raw_ticker
        weight_pct = (
            float(record["percentage"])
            if "percentage" in record and not pd.isna(record["percentage"])
            else (raw_value / total_value * 100)
        )
        if is_cash:
            color = CASH_DONUT_COLOR
        else:
            color = DONUT_PALETTE[color_idx % len(DONUT_PALETTE)]
            color_idx += 1
        data.append(
            {
                "name": name,
                "value": raw_value,
                "ticker": raw_ticker,
                "is_cash": is_cash,
                "weight_pct": weight_pct,
                "itemStyle": {
                    "color": color,
                    "borderColor": "#1e293b",
                    "borderWidth": 2,
                },
            }
        )
        legend_meta[name] = {
            "value": raw_value,
            "weight_pct": weight_pct,
        }

    if not data:
        return {}

    meta_json = json.dumps(legend_meta, ensure_ascii=False)
    legend_formatter = (
        "(name) => { "
        f"const meta = ({meta_json})[name]; "
        "if (!meta) return name; "
        "const val = Number(meta.value).toLocaleString('pl-PL', "
        "{ minimumFractionDigits: 2, maximumFractionDigits: 2 }); "
        "const pct = Number(meta.weight_pct).toLocaleString('pl-PL', "
        "{ minimumFractionDigits: 2, maximumFractionDigits: 2 }); "
        "return `${name}  ${val} PLN (${pct}%)`; }"
    )
    tooltip_formatter = (
        "(params) => { "
        "const d = params.data || {}; "
        "const val = Number(d.value || 0).toLocaleString('pl-PL', "
        "{ minimumFractionDigits: 2, maximumFractionDigits: 2 }); "
        "const pct = Number(d.weight_pct || 0).toLocaleString('pl-PL', "
        "{ minimumFractionDigits: 2, maximumFractionDigits: 2 }); "
        "return `<b>${params.name}</b><br/>${val} PLN (${pct}%)`; }"
    )

    return {
        "backgroundColor": "transparent",
        "animation": False,
        "title": {
            "text": _format_pln_pl(total_value),
            "subtext": "Suma",
            "left": "center",
            "top": "30%",
            "textStyle": {
                "color": "#f8fafc",
                "fontSize": 15,
                "fontWeight": "bold",
            },
            "subtextStyle": {
                "color": "#94a3b8",
                "fontSize": 11,
            },
            "itemGap": 4,
        },
        "tooltip": {
            "trigger": "item",
            ":formatter": tooltip_formatter,
        },
        "legend": {
            "type": "scroll",
            "orient": "vertical",
            "bottom": 0,
            "left": 8,
            "right": 8,
            "height": 110,
            "textStyle": {"color": "#cbd5e1", "fontSize": 11},
            ":formatter": legend_formatter,
        },
        "series": [
            {
                "name": "Skład portfela",
                "type": "pie",
                "radius": ["52%", "76%"],
                "center": ["50%", "36%"],
                "avoidLabelOverlap": False,
                "label": {"show": False},
                "labelLine": {"show": False},
                "emphasis": {
                    "scale": True,
                    "scaleSize": 5,
                },
                "data": data,
            }
        ],
    }
