import pandas as pd
from charts import (
    build_candlestick_option,
    build_composition_donut_option,
    build_portfolio_history_option,
    calculate_moving_averages,
)
from constants import SHARE_TOLERANCE, SMA_WINDOWS
from nicegui import ui
from ui.components import card, section_title
from ui.theme import MUTED_TEXT_CLASSES

CHART_RANGE_OPTIONS = (
    (30, "1M"),
    (90, "3M"),
    (180, "6M"),
    (365, "1R"),
    (1095, "3R"),
    (1826, "5R"),
    (None, "Max"),
)


def extract_clickable_donut_ticker(event_args, valid_tickers):
    if not isinstance(event_args, dict):
        return None
    data = event_args.get("data")
    if not isinstance(data, dict):
        return None
    if data.get("is_cash"):
        return None
    ticker = data.get("ticker")
    if not ticker or ticker not in valid_tickers:
        return None
    return str(ticker)


def render_composition_donut(composition, on_click, *, has_open_holdings=False):
    option = build_composition_donut_option(composition)
    if not option:
        with card("w-full h-96 items-center justify-center"):
            message = (
                "Brak notowań rynku - wycena jest niedostępna"
                if has_open_holdings
                else "Brak aktywnych pozycji"
            )
            ui.label(message).classes(MUTED_TEXT_CLASSES)
        return
    with card("w-full"):
        section_title("Skład portfela", "text-base font-bold mb-1")
        chart = ui.echart(option).classes("w-full").style("height: 390px")
        chart.on("chart:click", on_click)


def render_main_chart(df_history, main_days, chart_mode):
    if df_history.empty:
        with card("w-full h-[clamp(340px,55vh,560px)] items-center justify-center"):
            ui.label("Brak historii portfela").classes(MUTED_TEXT_CLASSES)
        return
    if main_days is None:
        df_filtered = df_history
    else:
        max_date = df_history["date"].max()
        start_date = max_date - pd.Timedelta(days=main_days)
        df_filtered = df_history[df_history["date"] >= start_date]
    option = build_portfolio_history_option(
        df_filtered,
        mode=chart_mode,
        full_history=df_history,
    )
    if not option:
        with card("w-full h-[clamp(340px,55vh,560px)] items-center justify-center"):
            ui.label("Wycena niedostępna z powodu braku notowań rynku").classes(
                MUTED_TEXT_CLASSES
            )
        return
    with card("w-full"):
        ui.echart(option).classes("w-full").style("height: clamp(340px, 55vh, 560px)")


def render_ticker_details_chart(portfolio, selected_ticker, details_days, ma_mode):
    if selected_ticker is None or selected_ticker not in portfolio.tickers:
        with card(
            "w-full h-[clamp(380px,60vh,640px)] items-center justify-center mb-4"
        ):
            ui.label("Wybierz spółkę, aby zobaczyć szczegóły").classes(
                MUTED_TEXT_CLASSES
            )
        return
    df_ticker_details = portfolio.get_ticker_history_ohlc(selected_ticker).sort_index()
    if df_ticker_details.empty:
        with card(
            "w-full h-[clamp(380px,60vh,640px)] items-center justify-center mb-4"
        ):
            ui.label("Ładowanie danych OHLC lub brak dostępnych notowań").classes(
                MUTED_TEXT_CLASSES
            )
        return
    # Compute averages on full history before slicing so short ranges keep long MAs.
    averages = calculate_moving_averages(
        df_ticker_details["Close"],
        mode=ma_mode,
        windows=SMA_WINDOWS,
    )
    if details_days is None:
        df_filtered = df_ticker_details
    else:
        max_date = df_ticker_details.index.max()
        start_date = max_date - pd.Timedelta(days=details_days)
        df_filtered = df_ticker_details[df_ticker_details.index >= start_date]
    cost = portfolio.get_position_cost(selected_ticker)
    avg_price = (
        cost["average_price"]
        if cost["shares"] > SHARE_TOLERANCE and cost["average_price"] > 0
        else None
    )
    ticker_transactions = (
        portfolio.transactions[portfolio.transactions["ticker"].eq(selected_ticker)]
        if not portfolio.transactions.empty
        else pd.DataFrame()
    )
    option = build_candlestick_option(
        df_filtered,
        averages=averages,
        transactions=ticker_transactions,
        avg_price=avg_price,
    )
    with card("w-full mb-4"):
        ui.echart(option).classes("w-full").style("height: clamp(380px, 60vh, 640px)")
