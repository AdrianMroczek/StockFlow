from contextlib import contextmanager

import pandas as pd
from nicegui import ui
from portfolio import calculate_year_return, get_available_return_years
from ui.theme import (
    CARD_CLASSES,
    MUTED_TEXT_CLASSES,
    NEGATIVE_CLASSES,
    POSITIVE_CLASSES,
    format_money,
    format_money_pl,
    format_signed_delta,
)


@contextmanager
def card(classes=""):
    with ui.card().classes(f"{CARD_CLASSES} {classes}".strip()) as element:
        yield element


def kpi_card(
    label,
    value,
    value_classes="text-2xl font-bold",
    sublabel=None,
    sublabel_classes=None,
):
    with card("w-full"):
        ui.label(label).classes(f"text-sm {MUTED_TEXT_CLASSES}")
        ui.label(value).classes(value_classes)
        if sublabel:
            ui.label(sublabel).classes(
                sublabel_classes or f"text-xs {MUTED_TEXT_CLASSES}"
            )


def section_title(text, classes="text-lg font-bold mb-2"):
    ui.label(text).classes(classes)


def _to_number(value):
    return None if pd.isna(value) else float(value)


def _compute_value_delta(
    latest_value, ref_value, latest_invested=None, ref_invested=None
):
    if (
        ref_value is None
        or pd.isna(ref_value)
        or latest_value is None
        or pd.isna(latest_value)
    ):
        return None, None
    current = float(latest_value)
    previous = float(ref_value)
    diff = current - previous
    if (
        latest_invested is not None
        and ref_invested is not None
        and not pd.isna(latest_invested)
        and not pd.isna(ref_invested)
    ):
        diff -= float(latest_invested) - float(ref_invested)
    pct = (diff / previous * 100) if previous > 0 else None
    return diff, pct


def calculate_kpi_deltas(history_df, positions_df):
    result = {
        "day_delta": None,
        "day_delta_pct": None,
        "week_delta": None,
        "week_delta_pct": None,
        "cash_weight_pct": None,
        "largest_ticker": None,
        "largest_value": None,
        "largest_weight_pct": None,
        "unrealized_pnl": None,
    }

    if history_df is not None and not history_df.empty:
        history = history_df.copy()
        history["date"] = pd.to_datetime(history["date"], errors="coerce")
        history["portfolio_value"] = pd.to_numeric(
            history["portfolio_value"], errors="coerce"
        )
        history["available_funds"] = pd.to_numeric(
            history["available_funds"], errors="coerce"
        )
        if "invested_capital" in history.columns:
            history["invested_capital"] = pd.to_numeric(
                history["invested_capital"], errors="coerce"
            )
        else:
            history["invested_capital"] = float("nan")
        valid = history[history["portfolio_value"].notna()].sort_values(by="date")
        if not valid.empty:
            latest_row = valid.iloc[-1]
            latest_val = float(latest_row["portfolio_value"])
            latest_invested = latest_row["invested_capital"]
            latest_date = pd.Timestamp(latest_row["date"])
            latest_cash = float(latest_row["available_funds"])
            if latest_val > 0 and not pd.isna(latest_cash):
                result["cash_weight_pct"] = latest_cash / latest_val * 100

            weekdays = valid[valid["date"].dt.day_of_week < 5]
            ref_series = weekdays if len(weekdays) >= 2 else valid
            if len(ref_series) >= 2:
                prev_row = ref_series.iloc[-2]
                result["day_delta"], result["day_delta_pct"] = _compute_value_delta(
                    latest_val,
                    prev_row["portfolio_value"],
                    latest_invested,
                    prev_row["invested_capital"],
                )

            week_cutoff = latest_date - pd.Timedelta(days=7)
            week_candidates = valid[valid["date"] <= week_cutoff]
            if not week_candidates.empty:
                week_row = week_candidates.iloc[-1]
                result["week_delta"], result["week_delta_pct"] = _compute_value_delta(
                    latest_val,
                    week_row["portfolio_value"],
                    latest_invested,
                    week_row["invested_capital"],
                )

    if positions_df is not None and not positions_df.empty:
        securities = positions_df[
            ~positions_df["is_cash"].astype(bool)
            & ~positions_df["missing_price"].astype(bool)
            & positions_df["value"].notna()
        ]
        if not securities.empty:
            largest = securities.sort_values(by="value", ascending=False).iloc[0]
            result["largest_ticker"] = str(largest["ticker"])
            result["largest_value"] = float(largest["value"])
            result["largest_weight_pct"] = (
                float(largest["weight_pct"])
                if not pd.isna(largest["weight_pct"])
                else None
            )
            result["unrealized_pnl"] = _to_number(
                securities["profit_loss"].sum(min_count=1)
            )
    return result


def render_kpi_cards(
    latest,
    df_history,
    positions,
    transactions,
    selected_return_year,
    on_year_change,
):
    profit = latest["profit"]
    invested = latest["invested_capital"]
    profit_percentage = (
        (profit / invested * 100) if invested != 0 and not pd.isna(profit) else 0
    )
    profit_loss_color = (
        NEGATIVE_CLASSES if not pd.isna(profit) and profit < 0 else POSITIVE_CLASSES
    )
    profit_label = (
        "Niedostępne"
        if pd.isna(profit)
        else f"{profit:.2f} PLN ({profit_percentage:.2f}%)"
    )
    deltas = calculate_kpi_deltas(df_history, positions)
    value_sublabel = (
        f"Dzień: {format_signed_delta(deltas['day_delta'], deltas['day_delta_pct'])} · "
        f"Tydzień: {format_signed_delta(deltas['week_delta'], deltas['week_delta_pct'])}"
    )
    cash_sublabel = (
        f"Waga: {deltas['cash_weight_pct']:.2f}% portfela"
        if deltas["cash_weight_pct"] is not None
        else None
    )
    profit_sublabel = (
        f"Niezrealizowany (pozycje): {format_signed_delta(deltas['unrealized_pnl'], None)}"
        if deltas["unrealized_pnl"] is not None
        else None
    )

    with ui.element("div").classes(
        "grid grid-cols-1 sm:grid-cols-2 2xl:grid-cols-4 gap-4 mb-4 w-full"
    ):
        kpi_card(
            "Wartość Portfela",
            format_money(latest["portfolio_value"]),
            sublabel=value_sublabel,
        )
        kpi_card(
            "Zainwestowany Kapitał",
            format_money(latest["invested_capital"]),
        )
        kpi_card(
            "Zysk / Strata",
            profit_label,
            f"text-2xl font-bold {profit_loss_color}",
            sublabel=profit_sublabel,
        )
        kpi_card(
            "Dostępne Środki",
            format_money(latest["available_funds"]),
            sublabel=cash_sublabel,
        )

    available_years = get_available_return_years(df_history)
    year_return = (
        calculate_year_return(
            df_history,
            transactions,
            selected_return_year,
        )
        if selected_return_year is not None
        else None
    )
    with ui.element("div").classes("grid grid-cols-1 md:grid-cols-2 gap-4 mb-4 w-full"):
        if deltas["largest_ticker"] is not None:
            largest_sub = f"Wartość: {format_money_pl(deltas['largest_value'])}" + (
                f" · Waga: {deltas['largest_weight_pct']:.2f}%"
                if deltas["largest_weight_pct"] is not None
                else ""
            )
            kpi_card(
                "Największa pozycja",
                deltas["largest_ticker"],
                sublabel=largest_sub,
            )
        else:
            kpi_card(
                "Największa pozycja",
                "—",
                sublabel="Brak wycenionych pozycji akcyjnych",
            )

        with card("w-full"):
            with ui.row().classes("w-full items-center justify-between gap-2"):
                title_text = (
                    year_return["title"] if year_return is not None else "Zwrot roczny"
                )
                ui.label(title_text).classes(f"text-sm {MUTED_TEXT_CLASSES}")
                if available_years:
                    ui.select(
                        value=selected_return_year,
                        options={y: str(y) for y in available_years},
                        on_change=lambda e: on_year_change(e.value),
                    ).classes("w-24").props("dense outlined")
            if year_return is None:
                ui.label("Brak danych").classes("text-2xl font-bold")
            else:
                ui.label(
                    f"Kapitał roku: {format_money_pl(year_return['year_capital'])}"
                ).classes("text-2xl font-bold")
                yr_profit = year_return["profit"]
                yr_pct = year_return["return_pct"]
                yr_color = (
                    NEGATIVE_CLASSES
                    if not pd.isna(yr_profit) and yr_profit < 0
                    else POSITIVE_CLASSES
                )
                ui.label(format_signed_delta(yr_profit, yr_pct)).classes(
                    f"text-sm font-semibold {yr_color}"
                )
                start_label = (
                    f"Start ({year_return['period_start']}): "
                    if year_return["is_partial_start_year"]
                    else "Start (1.01): "
                )
                breakdown = (
                    f"{start_label}{format_money_pl(year_return['starting_capital'])}"
                    f" + Wpłaty: {format_money_pl(year_return['deposits'])}"
                    f" − Wypłaty: {format_money_pl(year_return['withdrawals'])}"
                )
                ui.label(breakdown).classes(f"text-xs {MUTED_TEXT_CLASSES}")
                if year_return["is_partial_start_year"]:
                    ui.label(
                        f"Okres od startu portfela ({year_return['period_start']})"
                    ).classes("text-xs text-amber-400")
