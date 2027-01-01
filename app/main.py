import asyncio
from contextlib import contextmanager

import pandas as pd
import plotly.graph_objects as go
from constants import (
    DEFAULT_CHART_DAYS,
    DEFAULT_CURRENCY,
    MARKET_DATA_PROVIDER,
    MARKET_NOTICE_DURATION_SECONDS,
    SMA_COLORS,
    SMA_WINDOWS,
)
from database import (
    add_transactions,
    add_transactions_df,
    count_portfolio_transactions,
    create_portfolio,
    delete_portfolio,
    delete_transaction,
    export_transactions_csv,
    export_transactions_json,
    get_all_transactions,
    init_db,
    list_portfolios,
    rename_portfolio,
    update_transaction,
)
from nicegui import ui
from portfolio import Portfolio
from transaction_rules import (
    BUY,
    CASH_OPERATION_TYPES,
    DIVIDEND,
    SECURITY_OPERATION_TYPES,
    SUPPORTED_OPERATION_TYPES,
)

CARD_CLASSES = "bg-slate-800 text-white"
MUTED_TEXT_CLASSES = "text-gray-400"
SELECT_CLASSES = "w-32 bg-slate-700 text-white"
POSITIVE_CLASSES = "text-green-400"
NEGATIVE_CLASSES = "text-red-400"
MONEY_FORMATTER = (
    "(params) => params.value == null ? '' : "
    "`${Number(params.value).toLocaleString('pl-PL', "
    "{ minimumFractionDigits: 2, maximumFractionDigits: 2 })} PLN`"
)
SIGNED_MONEY_FORMATTER = (
    "(params) => { if (params.value == null) return ''; "
    "const raw = Number(params.value); "
    "const v = Math.abs(raw) < 0.005 ? 0 : raw; "
    "const sign = v > 0 ? '+' : ''; "
    "return `${sign}${v.toLocaleString('pl-PL', "
    "{ minimumFractionDigits: 2, maximumFractionDigits: 2 })} PLN`; }"
)
SHARES_FORMATTER = (
    "(params) => params.value == null ? '' : "
    "Number(params.value).toLocaleString('pl-PL', "
    "{ minimumFractionDigits: 0, maximumFractionDigits: 6 })"
)
PNL_CLASS_RULES = {
    POSITIVE_CLASSES: "x != null && Number(x) >= 0.005",
    NEGATIVE_CLASSES: "x != null && Number(x) <= -0.005",
}


@contextmanager
def card(classes=""):
    with ui.card().classes(f"{CARD_CLASSES} {classes}".strip()) as element:
        yield element


def kpi_card(label, value, value_classes="text-2xl font-bold"):
    with card("w-full"):
        ui.label(label).classes(f"text-sm {MUTED_TEXT_CLASSES}")
        ui.label(value).classes(value_classes)


def section_title(text, classes="text-lg font-bold mb-2"):
    ui.label(text).classes(classes)


def _to_grid_number(value):
    return None if pd.isna(value) else float(value)


def build_positions_grid_data(positions):
    if positions is None or positions.empty:
        return [], []

    rows = []
    for record in positions.to_dict("records"):
        rows.append(
            {
                "ticker": str(record["ticker"]),
                "shares": _to_grid_number(record["shares"]),
                "average_price": _to_grid_number(record["average_price"]),
                "current_price": _to_grid_number(record["current_price"]),
                "value": _to_grid_number(record["value"]),
                "weight_pct": _to_grid_number(record["weight_pct"]),
                "profit_loss": _to_grid_number(record["profit_loss"]),
                "profit_loss_pct": _to_grid_number(record["profit_loss_pct"]),
                "daily_change_pct": _to_grid_number(record["daily_change_pct"]),
                "is_cash": bool(record["is_cash"]),
                "missing_price": bool(record["missing_price"]),
                "is_summary": False,
            }
        )

    security_rows = positions[~positions["is_cash"].astype(bool)]
    summary_row = {
        "ticker": "Suma",
        "shares": None,
        "average_price": None,
        "current_price": None,
        "value": _to_grid_number(positions["value"].sum(min_count=1)),
        "weight_pct": _to_grid_number(positions["weight_pct"].sum(min_count=1)),
        "profit_loss": _to_grid_number(security_rows["profit_loss"].sum(min_count=1)),
        "profit_loss_pct": None,
        "daily_change_pct": None,
        "is_cash": False,
        "missing_price": False,
        "is_summary": True,
    }
    return rows, [summary_row]


def extract_clickable_position_ticker(event_args, valid_tickers):
    if not isinstance(event_args, dict):
        return None
    if event_args.get("rowPinned"):
        return None
    data = event_args.get("data")
    if not isinstance(data, dict):
        return None
    if data.get("is_cash") or data.get("is_summary"):
        return None
    ticker = data.get("ticker")
    if not ticker or ticker not in valid_tickers:
        return None
    return str(ticker)


def build_transactions_grid_rows(transactions):
    if transactions is None or transactions.empty:
        return []

    rows = []
    for record in transactions.to_dict("records"):
        operation_type = str(record["type"])
        shares = 0.0 if pd.isna(record["shares"]) else float(record["shares"])
        price = 0.0 if pd.isna(record["price"]) else float(record["price"])
        commission = (
            0.0 if pd.isna(record["commission"]) else float(record["commission"])
        )
        value = shares * price if operation_type in SECURITY_OPERATION_TYPES else price
        currency = (
            str(record["currency"])
            if pd.notna(record.get("currency"))
            else DEFAULT_CURRENCY
        )
        rows.append(
            {
                "id": int(record["id"]),
                "date": pd.Timestamp(record["date"]).strftime("%Y-%m-%d"),
                "type": operation_type,
                "ticker": str(record["ticker"]),
                "shares": shares,
                "price": price,
                "commission": commission,
                "currency": currency,
                "value": value,
            }
        )
    return rows


def build_ranking_grid_rows(ranking, ascending=False):
    if ranking is None or ranking.empty:
        return []
    sorted_ranking = ranking.sort_values(by="profit_loss", ascending=ascending)
    return [
        {
            "ticker": str(record["ticker"]),
            "profit_loss": float(record["profit_loss"]),
        }
        for record in sorted_ranking.to_dict("records")
    ]


def split_ranking_grid_rows(ranking):
    if ranking is None or ranking.empty:
        return [], []
    best = ranking[ranking["profit_loss"] >= 0]
    worst = ranking[ranking["profit_loss"] < 0]
    return build_ranking_grid_rows(best, ascending=False), build_ranking_grid_rows(
        worst, ascending=True
    )


def filter_transactions(
    transactions, start_date=None, end_date=None, ticker="", operation_type=None
):
    filtered = transactions.copy()
    if filtered.empty:
        return filtered

    dates = pd.to_datetime(filtered["date"], errors="coerce")
    if start_date:
        filtered = filtered[dates >= pd.Timestamp(start_date)]
        dates = dates.loc[filtered.index]
    if end_date:
        filtered = filtered[dates <= pd.Timestamp(end_date)]
    ticker_query = (ticker or "").strip().upper()
    if ticker_query:
        filtered = filtered[
            filtered["ticker"]
            .astype(str)
            .str.upper()
            .str.contains(ticker_query, regex=False)
        ]
    if operation_type and operation_type != "ALL":
        filtered = filtered[filtered["type"].eq(operation_type)]
    return filtered


def transaction_field_config(operation_type):
    is_security = operation_type in SECURITY_OPERATION_TYPES
    return {
        "show_ticker": is_security or operation_type == DIVIDEND,
        "show_shares": is_security,
        "show_commission": is_security,
        "price_label": "Cena za jednostkę" if is_security else "Kwota",
    }


def normalize_transaction_form_values(operation_type, ticker, shares, commission):
    if operation_type in CASH_OPERATION_TYPES:
        shares = 0.0
        commission = 0.0
        if operation_type != DIVIDEND:
            ticker = DEFAULT_CURRENCY
    return ticker, shares, commission


class Dashboard:
    def __init__(self):
        self._market_refresh_task = None
        self._last_market_notice = None
        self.main_days = DEFAULT_CHART_DAYS
        self.details_days = DEFAULT_CHART_DAYS
        self.chart_mode = "all"
        self.tabs = None
        self.tab_details = None
        self.portfolios = list_portfolios()
        self.active_portfolio_id = (
            int(self.portfolios.iloc[0]["id"]) if not self.portfolios.empty else None
        )
        self._update_state(refresh_ui=False)

    @property
    def active_portfolio_name(self):
        if self.active_portfolio_id is None or self.portfolios.empty:
            return None
        match = self.portfolios[self.portfolios["id"].eq(self.active_portfolio_id)]
        return str(match.iloc[0]["name"]) if not match.empty else None

    def _apply_portfolio_state(self):
        self.df_history = self.portfolio.get_portfolio_history()
        self.composition = self.portfolio.get_current_composition()
        self.positions = self.portfolio.get_positions()
        self.latest = (
            self.df_history.iloc[-1]
            if not self.df_history.empty
            else {
                "portfolio_value": 0.0,
                "invested_capital": 0.0,
                "profit": 0.0,
                "available_funds": 0.0,
            }
        )
        if self.portfolio.tickers and (
            not hasattr(self, "selected_ticker")
            or self.selected_ticker is None
            or self.selected_ticker not in self.portfolio.tickers
        ):
            self.selected_ticker = self.portfolio.tickers[0]
        elif not self.portfolio.tickers:
            self.selected_ticker = None

    def _update_state(self, refresh_ui=True):
        self.portfolios = list_portfolios()
        portfolio_ids = [int(value) for value in self.portfolios["id"].tolist()]
        if self.active_portfolio_id not in portfolio_ids:
            self.active_portfolio_id = portfolio_ids[0] if portfolio_ids else None
        if self.active_portfolio_id is None:
            self.transactions = pd.DataFrame(
                columns=[
                    "id",
                    "portfolio_id",
                    "date",
                    "ticker",
                    "type",
                    "shares",
                    "price",
                    "currency",
                    "commission",
                ]
            )
        else:
            self.transactions = get_all_transactions(self.active_portfolio_id)
        self.portfolio = Portfolio(self.transactions, refresh_prices=False)
        self._apply_portfolio_state()
        if refresh_ui:
            self.build_app_header.refresh()
            self.build_kpi_cards.refresh()
            self.build_positions_table.refresh()
            self.build_pie_chart.refresh()
            self.build_main_chart.refresh()
            self.build_app_header.refresh()
            self.build_ticker_selection_controls.refresh()
            self.build_ticker_details_chart.refresh()
            self.build_transactions_table.refresh()
            self.build_best_worst_transactions.refresh()

    @staticmethod
    def _format_money(value):
        return "Niedostępne" if pd.isna(value) else f"{float(value):.2f} PLN"

    ### ---Widgets methods--- ###

    @ui.refreshable
    def build_app_header(self):
        status = self.portfolio.market_status
        if status and status != self._last_market_notice:
            if self.portfolio.estimated_tickers:
                details = ", ".join(sorted(self.portfolio.estimated_tickers))
                notice = f"{status} Tickery: {details}."
            else:
                notice = status
            ui.notify(
                notice,
                type="warning",
                close_button="Zamknij",
                timeout=MARKET_NOTICE_DURATION_SECONDS * 1000,
                multi_line=True,
            )
            self._last_market_notice = self.portfolio.market_status
        elif not status:
            self._last_market_notice = None

        updated_at = self.portfolio.market_updated_at
        if updated_at is None:
            updated_label = "jeszcze nieaktualizowano"
        else:
            updated_label = (
                pd.Timestamp(updated_at)
                .tz_convert("UTC")
                .strftime("%d.%m.%Y %H:%M UTC")
            )
        if status:
            state_label = status
        elif updated_at is None:
            state_label = "Oczekiwanie na aktualizację"
        else:
            state_label = "Dane aktualne"
        with card("w-full mb-4 py-3"):
            with ui.row().classes(
                "w-full items-center justify-between gap-3 flex-wrap"
            ):
                with ui.row().classes("items-center gap-4 flex-wrap"):
                    ui.label("StockFlow").classes("text-xl font-bold")
                    if self.active_portfolio_id is not None:
                        ui.select(
                            label="Portfel",
                            value=self.active_portfolio_id,
                            options={
                                int(row["id"]): str(row["name"])
                                for _, row in self.portfolios.iterrows()
                            },
                            on_change=lambda e: self._handle_portfolio_switch(e.value),
                        ).classes("w-40")
                        ui.button(
                            "Nowy portfel",
                            on_click=self._open_create_portfolio_dialog,
                        ).props("outline")
                        ui.button(
                            "Zmień nazwę",
                            on_click=self._open_rename_portfolio_dialog,
                        ).props("outline")
                        ui.button(
                            "Usuń portfel",
                            on_click=self._open_delete_portfolio_dialog,
                            color="red",
                        ).props("outline")
                    ui.label(f"Stan notowań: {state_label}").classes("text-sm")
                    if self.portfolio.estimated_tickers:
                        estimated = ", ".join(sorted(self.portfolio.estimated_tickers))
                        ui.label(f"Cena szacowana: {estimated}").classes(
                            "text-sm text-amber-400"
                        )
                with ui.row().classes("items-center gap-4 flex-wrap"):
                    ui.label(
                        f"Ostatnia aktualizacja: {updated_label} · "
                        f"Waluta: {DEFAULT_CURRENCY} · Źródło: {MARKET_DATA_PROVIDER}"
                    ).classes(f"text-xs {MUTED_TEXT_CLASSES}")
                    ui.button(
                        "Odśwież",
                        on_click=self._handle_refresh,
                        color="blue-grey-9",
                    ).classes("text-white")

    @ui.refreshable
    def build_kpi_cards(self):
        profit = self.latest["profit"]
        invested = self.latest["invested_capital"]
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
        with ui.element("div").classes(
            "grid grid-cols-1 sm:grid-cols-2 2xl:grid-cols-4 gap-4 mb-4 w-full"
        ):
            kpi_card(
                "Wartość Portfela", self._format_money(self.latest["portfolio_value"])
            )
            kpi_card(
                "Zainwestowany Kapitał",
                self._format_money(self.latest["invested_capital"]),
            )
            kpi_card(
                "Zysk / Strata",
                profit_label,
                f"text-2xl font-bold {profit_loss_color}",
            )
            kpi_card(
                "Dostępne Środki", self._format_money(self.latest["available_funds"])
            )

    @ui.refreshable
    def build_positions_table(self):
        rows, pinned_bottom_rows = build_positions_grid_data(self.positions)
        price_formatter = (
            "(params) => { "
            "if (params.data && params.data.missing_price) return 'Brak kursu'; "
            "if (params.value == null) return ''; "
            "return `${Number(params.value).toLocaleString('pl-PL', "
            "{ minimumFractionDigits: 2, maximumFractionDigits: 2 })} PLN`; }"
        )
        pct_formatter = (
            "(params) => params.value == null ? '' : "
            "`${Number(params.value).toLocaleString('pl-PL', "
            "{ minimumFractionDigits: 2, maximumFractionDigits: 2 })}%`"
        )
        signed_pct_formatter = (
            "(params) => { if (params.value == null) return ''; "
            "const raw = Number(params.value); "
            "const v = Math.abs(raw) < 0.005 ? 0 : raw; "
            "const sign = v > 0 ? '+' : ''; "
            "return `${sign}${v.toLocaleString('pl-PL', "
            "{ minimumFractionDigits: 2, maximumFractionDigits: 2 })}%`; }"
        )
        options = {
            "defaultColDef": {
                "sortable": True,
                "filter": True,
                "resizable": True,
            },
            "columnDefs": [
                {
                    "headerName": "Ticker",
                    "field": "ticker",
                    "pinned": "left",
                    "filter": "agTextColumnFilter",
                    "minWidth": 110,
                    "width": 120,
                },
                {
                    "headerName": "Ilość",
                    "field": "shares",
                    "filter": "agNumberColumnFilter",
                    "type": "rightAligned",
                    "minWidth": 80,
                    ":valueFormatter": SHARES_FORMATTER,
                },
                {
                    "headerName": "Śr. cena",
                    "field": "average_price",
                    "filter": "agNumberColumnFilter",
                    "type": "rightAligned",
                    "minWidth": 110,
                    ":valueFormatter": MONEY_FORMATTER,
                },
                {
                    "headerName": "Kurs",
                    "field": "current_price",
                    "filter": "agNumberColumnFilter",
                    "type": "rightAligned",
                    "minWidth": 110,
                    ":valueFormatter": price_formatter,
                    "cellClassRules": {
                        "text-amber-400": "data && data.missing_price === true",
                    },
                },
                {
                    "headerName": "Wartość",
                    "field": "value",
                    "filter": "agNumberColumnFilter",
                    "type": "rightAligned",
                    "minWidth": 120,
                    ":valueFormatter": MONEY_FORMATTER,
                },
                {
                    "headerName": "Waga %",
                    "field": "weight_pct",
                    "filter": "agNumberColumnFilter",
                    "type": "rightAligned",
                    "minWidth": 90,
                    ":valueFormatter": pct_formatter,
                },
                {
                    "headerName": "P/L (PLN)",
                    "field": "profit_loss",
                    "filter": "agNumberColumnFilter",
                    "type": "rightAligned",
                    "minWidth": 125,
                    ":valueFormatter": SIGNED_MONEY_FORMATTER,
                    "cellClassRules": PNL_CLASS_RULES,
                },
                {
                    "headerName": "P/L %",
                    "field": "profit_loss_pct",
                    "filter": "agNumberColumnFilter",
                    "type": "rightAligned",
                    "minWidth": 95,
                    ":valueFormatter": signed_pct_formatter,
                    "cellClassRules": PNL_CLASS_RULES,
                },
                {
                    "headerName": "Zmiana dz. %",
                    "field": "daily_change_pct",
                    "filter": "agNumberColumnFilter",
                    "type": "rightAligned",
                    "minWidth": 135,
                    ":valueFormatter": signed_pct_formatter,
                    "cellClassRules": PNL_CLASS_RULES,
                },
            ],
            "rowData": rows,
            "pinnedBottomRowData": pinned_bottom_rows,
            "rowClassRules": {
                "font-bold": "data && data.is_summary === true",
                "cursor-pointer": "data && !data.is_cash && !data.is_summary",
            },
            "domLayout": "autoHeight",
            "localeText": {
                "noRowsToShow": "Brak pozycji w portfelu",
            },
        }
        with card("w-full mb-4"):
            section_title("Pozycje portfela")
            # Override NiceGUI's fixed .nicegui-aggrid height (16rem) so autoHeight stays inside the card.
            grid = ui.aggrid(options).classes("w-full").style("height: auto")
            grid.on("rowClicked", self._handle_position_click)

    @ui.refreshable
    def build_pie_chart(self):
        if self.composition.empty or self.composition["value"].sum() == 0:
            with card("w-full h-96 items-center justify-center"):
                message = (
                    "Brak notowań rynku - wycena jest niedostępna"
                    if self.portfolio.has_open_holdings
                    else "Brak aktywnych pozycji"
                )
                ui.label(message).classes(MUTED_TEXT_CLASSES)
            return
        muted_colors = [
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
            "#94a3b8",
            "#a3e635",
            "#38bdf8",
            "#fb7185",
            "#c084fc",
            "#5eead4",
            "#fca5a5",
            "#d8b4fe",
            "#fde047",
            "#64748b",
            "#71717a",
        ]
        fig_pie = go.Figure(
            data=[
                go.Pie(
                    labels=self.composition["ticker"],
                    values=self.composition["value"],
                    marker=dict(
                        colors=muted_colors, line=dict(color="#1e293b", width=2)
                    ),
                )
            ]
        )
        fig_pie.update_layout(margin=dict(t=0, b=0, l=0, r=0), template="plotly_dark")
        ui.plotly(fig_pie).classes("w-full h-96")

    @ui.refreshable
    def build_main_chart(self):
        if self.df_history.empty:
            with card("w-full h-[clamp(320px,55vh,560px)] items-center justify-center"):
                ui.label("Brak historii portfela").classes(MUTED_TEXT_CLASSES)
            return
        max_date = self.df_history["date"].max()
        start_date = max_date - pd.Timedelta(days=self.main_days)
        df_filtered = self.df_history[self.df_history["date"] >= start_date].copy()
        chart_column = "portfolio_value" if self.chart_mode == "all" else "profit"
        if df_filtered[chart_column].dropna().empty:
            with card("w-full h-[clamp(320px,55vh,560px)] items-center justify-center"):
                ui.label("Wycena niedostępna z powodu braku notowań rynku").classes(
                    MUTED_TEXT_CLASSES
                )
            return
        fig = go.Figure()
        if self.chart_mode == "all":
            min_yaxis = (
                (df_filtered["portfolio_value"].min() * 0.4)
                if df_filtered["portfolio_value"].min() >= 0
                else (df_filtered["portfolio_value"].min() * 1.15)
            )
            max_yaxis = (
                (df_filtered["portfolio_value"].max() * 1.2)
                if df_filtered["portfolio_value"].max()
                >= df_filtered["invested_capital"].max()
                else (df_filtered["invested_capital"].max() * 1.15)
            )
            fig.add_trace(
                go.Bar(
                    x=df_filtered["date"],
                    y=df_filtered["portfolio_value"],
                    hovertemplate="%{y:.2f} PLN",
                    name="Wartość",
                    marker_color=[
                        "green" if p >= 0 else "red" for p in df_filtered["profit"]
                    ],
                )
            )
            fig.add_trace(
                go.Scatter(
                    x=df_filtered["date"],
                    y=df_filtered["invested_capital"],
                    hovertemplate="%{y:.2f} PLN",
                    mode="lines",
                    name="Kapitał",
                    marker_color="lightgray",
                )
            )
            fig.update_yaxes(range=[min_yaxis, max_yaxis], tickformat=".2f")
            fig.update_layout(
                margin=dict(t=10, b=10, l=5, r=5),
                barmode="stack",
                template="plotly_dark",
            )
        elif self.chart_mode == "profit":
            min_yaxis = (
                0
                if df_filtered["profit"].min() >= 0
                else (df_filtered["profit"].min() * 1.15)
            )
            max_yaxis = df_filtered["profit"].max() * 1.2
            fig.add_trace(
                go.Bar(
                    x=df_filtered["date"],
                    y=df_filtered["profit"],
                    hovertemplate="%{y:.2f} PLN",
                    name="Zysk / Strata",
                    marker_color=[
                        "green" if p >= 0 else "red" for p in df_filtered["profit"]
                    ],
                )
            )
            fig.add_trace(
                go.Scatter(
                    x=df_filtered["date"],
                    y=df_filtered["profit"],
                    hovertemplate="%{y:.2f} PLN",
                    mode="lines",
                    name="Zysk / Strata",
                    marker_color="lightgray",
                )
            )
            fig.update_yaxes(range=[min_yaxis, max_yaxis], tickformat=".2f")
            fig.update_layout(margin=dict(t=10, b=10, l=5, r=5), template="plotly_dark")
        ui.plotly(fig).classes("w-full h-[clamp(320px,55vh,560px)]")

    @ui.refreshable
    def build_ticker_selection_controls(self):
        with ui.row().classes("w-auto gap-4 mb-4"):
            options = self.portfolio.tickers if self.portfolio.tickers else []
            ui.select(
                value=self.selected_ticker,
                options=options,
                on_change=lambda e: self._handle_ticker_selection(e.value),
            ).classes(SELECT_CLASSES)

    @ui.refreshable
    def build_ticker_details_chart(self):
        if (
            self.selected_ticker is None
            or self.selected_ticker not in self.portfolio.tickers
        ):
            with card("w-full h-[clamp(320px,55vh,560px)] items-center justify-center"):
                ui.label("Wybierz spółkę, aby zobaczyć szczegóły").classes(
                    MUTED_TEXT_CLASSES
                )
            return
        df_ticker_details = self.portfolio.get_ticker_history_ohlc(self.selected_ticker)
        if df_ticker_details.empty:
            with card("w-full h-[clamp(320px,55vh,560px)] items-center justify-center"):
                ui.label("Ładowanie danych OHLC lub brak dostępnych notowań").classes(
                    MUTED_TEXT_CLASSES
                )
            return
        max_date = df_ticker_details.index.max()
        start_date = max_date - pd.Timedelta(days=self.details_days)
        sma_values = {
            f"SMA{window}": df_ticker_details["Close"].rolling(window=window).mean()
            for window in SMA_WINDOWS
        }
        df_ticker_details = df_ticker_details.assign(**sma_values)
        df_filtered = df_ticker_details[df_ticker_details.index >= start_date].copy()
        fig = go.Figure()
        fig.add_trace(
            go.Candlestick(
                x=df_filtered.index,
                open=df_filtered["Open"],
                high=df_filtered["High"],
                low=df_filtered["Low"],
                close=df_filtered["Close"],
                name=self.selected_ticker,
            )
        )
        for window, color in zip(SMA_WINDOWS, SMA_COLORS):
            fig.add_trace(
                go.Scatter(
                    x=df_filtered.index,
                    y=df_filtered[f"SMA{window}"],
                    mode="lines",
                    name=f"SMA {window}",
                    line=dict(width=2, color=color),
                )
            )
        fig.add_trace(
            go.Scatter(
                x=df_filtered.index,
                y=df_filtered["Close"],
                mode="lines",
                name="Close Price",
                line=dict(width=2, color="green"),
            )
        )
        fig.update_layout(margin=dict(t=10, b=10, l=5, r=5), template="plotly_dark")
        ui.plotly(fig).classes("w-full h-[clamp(320px,55vh,560px)]")

    @ui.refreshable
    def build_transactions_table(self):
        rows = build_transactions_grid_rows(self.transactions)
        date_comparator = (
            "(filterLocalDateAtMidnight, cellValue) => { "
            "if (!cellValue) return -1; "
            "const parts = String(cellValue).slice(0, 10).split('-'); "
            "const cellDate = new Date("
            "Number(parts[0]), Number(parts[1]) - 1, Number(parts[2])); "
            "if (cellDate < filterLocalDateAtMidnight) return -1; "
            "if (cellDate > filterLocalDateAtMidnight) return 1; "
            "return 0; }"
        )
        options = {
            "defaultColDef": {
                "sortable": True,
                "filter": True,
                "resizable": True,
            },
            "columnDefs": [
                {
                    "headerName": "Data",
                    "field": "date",
                    "filter": "agDateColumnFilter",
                    "filterParams": {":comparator": date_comparator},
                    "sort": "desc",
                    "minWidth": 115,
                },
                {
                    "headerName": "Typ",
                    "field": "type",
                    "filter": "agTextColumnFilter",
                    "minWidth": 105,
                },
                {
                    "headerName": "Ticker",
                    "field": "ticker",
                    "filter": "agTextColumnFilter",
                    "minWidth": 115,
                },
                {
                    "headerName": "Ilość",
                    "field": "shares",
                    "filter": "agNumberColumnFilter",
                    "type": "rightAligned",
                    "minWidth": 90,
                    ":valueFormatter": SHARES_FORMATTER,
                },
                {
                    "headerName": "Cena",
                    "field": "price",
                    "filter": "agNumberColumnFilter",
                    "type": "rightAligned",
                    "minWidth": 115,
                    ":valueFormatter": MONEY_FORMATTER,
                },
                {
                    "headerName": "Prowizja",
                    "field": "commission",
                    "filter": "agNumberColumnFilter",
                    "type": "rightAligned",
                    "minWidth": 110,
                    ":valueFormatter": MONEY_FORMATTER,
                },
                {
                    "headerName": "Wartość",
                    "field": "value",
                    "filter": "agNumberColumnFilter",
                    "type": "rightAligned",
                    "minWidth": 125,
                    ":valueFormatter": MONEY_FORMATTER,
                },
            ],
            "rowData": rows,
            ":getRowId": "(params) => String(params.data.id)",
            "rowSelection": {
                "mode": "singleRow",
                "checkboxes": False,
                "enableClickSelection": True,
            },
            "localeText": {
                "noRowsToShow": "Brak transakcji.",
            },
        }
        grid = ui.aggrid(options).classes("w-full").style("height: 360px")
        grid.on(
            "rowDoubleClicked",
            lambda e: self._open_edit_transaction_dialog_for_row(
                e.args.get("data") if isinstance(e.args, dict) else None
            ),
        )
        with ui.row().classes("w-full justify-end gap-2 mt-2"):
            ui.button(
                "Edytuj", on_click=lambda: self._open_edit_transaction_dialog(grid)
            ).props("outline")
            ui.button(
                "Usuń",
                on_click=lambda: self._open_delete_transaction_dialog(grid),
                color="red",
            ).props("outline")

    @ui.refreshable
    def build_best_worst_transactions(self):
        ranking = self.portfolio.get_trades_profit_loss_ranking()
        best_rows, worst_rows = split_ranking_grid_rows(ranking)

        def build_card(title, rows, sort_direction, empty_text):
            options = {
                "defaultColDef": {
                    "sortable": True,
                    "filter": True,
                    "resizable": True,
                },
                "columnDefs": [
                    {
                        "headerName": "Ticker",
                        "field": "ticker",
                        "filter": "agTextColumnFilter",
                        "minWidth": 130,
                        "flex": 1,
                    },
                    {
                        "headerName": "Zrealizowany P/L",
                        "field": "profit_loss",
                        "filter": "agNumberColumnFilter",
                        "type": "rightAligned",
                        "sort": sort_direction,
                        "minWidth": 195,
                        "flex": 1,
                        ":valueFormatter": SIGNED_MONEY_FORMATTER,
                        "cellClassRules": PNL_CLASS_RULES,
                    },
                ],
                "rowData": rows,
                "headerHeight": 48,
                "rowHeight": 42,
                "localeText": {
                    "noRowsToShow": empty_text,
                },
            }
            with card("w-full md:w-[460px] max-w-full"):
                section_title(title)
                # Header (48px) + 5 rows (5 * 42px) + borders (2px) = 260px; extra rows scroll inside the grid.
                ui.aggrid(options).classes("w-full").style("height: 260px")

        empty_all = "Brak zamkniętych transakcji."
        with ui.row().classes("w-full gap-4 flex-wrap items-start"):
            build_card(
                "Ranking najlepszych",
                best_rows,
                "desc",
                empty_all if ranking.empty else "Brak pozycji z zyskiem.",
            )
            build_card(
                "Ranking najgorszych",
                worst_rows,
                "asc",
                empty_all if ranking.empty else "Brak pozycji ze stratą.",
            )

    def build_insert_transaction_form(self):
        with card("w-full lg:w-auto max-w-full"):
            section_title("Dodaj Transakcję")
            with ui.row().classes("w-auto gap-4 items-start flex-wrap"):
                with ui.column().classes("gap-4"):
                    date_input = (
                        ui.date()
                        .props("outlined color=blue-grey-9")
                        .classes("bg-slate-800")
                    )
                with ui.column().classes("gap-4"):
                    type_input = (
                        ui.select(
                            label="Typ",
                            value=BUY,
                            options=sorted(SUPPORTED_OPERATION_TYPES),
                        )
                        .props("outlined")
                        .classes("bg-slate-800")
                    )
                    ticker_container = ui.column().classes("gap-4")
                    with ticker_container:
                        ticker_input = (
                            ui.input(label="Ticker")
                            .props("outlined")
                            .classes("bg-slate-800")
                        )
                    shares_container = ui.column().classes("gap-4")
                    with shares_container:
                        shares_input = (
                            ui.number(label="Ilość", precision=2)
                            .props("outlined")
                            .classes("bg-slate-800")
                        )
                with ui.column().classes("gap-4"):
                    currency_input = ui.input(
                        label="Waluta", value=DEFAULT_CURRENCY
                    ).props("outlined")
                    price_input = ui.number(
                        label="Cena za jednostkę", precision=2
                    ).props("outlined")
                    commission_container = ui.column().classes("gap-4")
                    with commission_container:
                        commission_input = ui.number(
                            label="Prowizja", precision=2
                        ).props("outlined")
                    ui.button(
                        "Dodaj",
                        on_click=lambda: self._handle_insert_transaction(
                            date_input.value,
                            ticker_input.value,
                            type_input.value,
                            shares_input.value,
                            price_input.value,
                            currency_input.value,
                            commission_input.value,
                        ),
                        color="blue-grey-9",
                    ).classes("text-white")

            def update_field_visibility():
                config = transaction_field_config(type_input.value)
                ticker_container.set_visibility(config["show_ticker"])
                shares_container.set_visibility(config["show_shares"])
                commission_container.set_visibility(config["show_commission"])
                price_input.label = config["price_label"]

            type_input.on_value_change(update_field_visibility)
            update_field_visibility()

    def build_csv_upload_form(self):
        with card("w-full sm:w-96 max-w-full mt-4"):
            section_title("Wgraj Transakcje z CSV")
            ui.label(f"Import do portfela: {self.active_portfolio_name}").classes(
                f"text-sm {MUTED_TEXT_CLASSES}"
            )
            ui.upload(on_upload=self._handle_csv_upload, auto_upload=True).classes(
                "max-w-full"
            ).props("color=blue-grey-9 text-white")

    def build_export_form(self):
        with card("w-full sm:w-72 max-w-full mt-4"):
            section_title("Eksportuj transakcje")
            ui.label(f"Eksport portfela: {self.active_portfolio_name}").classes(
                f"text-sm {MUTED_TEXT_CLASSES}"
            )
            with ui.row().classes("gap-2"):
                ui.button(
                    "CSV",
                    on_click=lambda: self._download_transaction_export("csv"),
                    color="blue-grey-9",
                )
                ui.button(
                    "JSON",
                    on_click=lambda: self._download_transaction_export("json"),
                    color="blue-grey-9",
                )

    def build_main_chart_days_controls(self):
        with ui.row().classes("w-auto gap-4 mb-4"):
            ui.select(
                value=self.main_days,
                options={30: "30d", 90: "90d", 180: "180d", 365: "1y", 9999: "All"},
                on_change=lambda e: self._handle_main_chart_days_selection(e.value),
            ).classes(SELECT_CLASSES)

    def build_details_chart_days_controls(self):
        with ui.row().classes("w-auto gap-4 mb-4"):
            ui.select(
                value=self.details_days,
                options={
                    30: "30d",
                    90: "90d",
                    180: "180d",
                    365: "1y",
                    1095: "3y",
                    1826: "5y",
                },
                on_change=lambda e: self._handle_details_chart_days_selection(e.value),
            ).classes(SELECT_CLASSES)

    def build_chart_mode_controls(self):
        with ui.row().classes("w-auto gap-4 mb-4"):
            ui.select(
                value=self.chart_mode,
                options={"all": "Całość", "profit": "Zysk / Strata"},
                on_change=lambda e: self._handle_chart_mode_selection(e.value),
            ).classes(SELECT_CLASSES)

    ### ---Helper methods--- ###

    def _handle_portfolio_switch(self, portfolio_id):
        if portfolio_id is None or int(portfolio_id) == self.active_portfolio_id:
            return
        self.active_portfolio_id = int(portfolio_id)
        self.selected_ticker = None
        self._update_state()
        self._start_market_refresh()

    def _open_create_portfolio_dialog(self):
        with ui.dialog() as dialog, card("w-full sm:w-96 max-w-[calc(100vw-2rem)]"):
            section_title("Nowy portfel")
            name_input = ui.input(label="Nazwa portfela").classes("w-full")

            def create():
                try:
                    portfolio_id = create_portfolio(name_input.value)
                except Exception as ex:
                    ui.notify(f"Nie utworzono portfela: {ex}", color="red")
                    return
                dialog.close()
                self.active_portfolio_id = portfolio_id
                self.selected_ticker = None
                self._update_state()
                self._start_market_refresh()
                ui.notify("Portfel został utworzony.", color="green")

            with ui.row().classes("justify-end gap-2"):
                ui.button("Anuluj", on_click=dialog.close)
                ui.button("Utwórz", on_click=create)
        dialog.open()

    def _open_rename_portfolio_dialog(self):
        if self.active_portfolio_id is None:
            return
        with ui.dialog() as dialog, card("w-full sm:w-96 max-w-[calc(100vw-2rem)]"):
            section_title("Zmień nazwę portfela")
            name_input = ui.input(
                label="Nazwa portfela", value=self.active_portfolio_name
            ).classes("w-full")

            def rename():
                try:
                    rename_portfolio(self.active_portfolio_id, name_input.value)
                except Exception as ex:
                    ui.notify(f"Nie zmieniono nazwy: {ex}", color="red")
                    return
                dialog.close()
                self._update_state()
                ui.notify("Nazwa portfela została zmieniona.", color="green")

            with ui.row().classes("justify-end gap-2"):
                ui.button("Anuluj", on_click=dialog.close)
                ui.button("Zapisz", on_click=rename)
        dialog.open()

    def _open_delete_portfolio_dialog(self):
        if self.active_portfolio_id is None:
            return
        portfolio_id = self.active_portfolio_id
        name = self.active_portfolio_name
        count = count_portfolio_transactions(portfolio_id)
        with ui.dialog() as dialog, card("w-full sm:w-96 max-w-[calc(100vw-2rem)]"):
            section_title(f'Usunąć portfel "{name}"?')
            ui.label(f"Portfel zawiera {count} operacji. Usunięcie jest nieodwracalne.")
            ui.label("Przed usunięciem zrób eksport historii tego portfela.").classes(
                "text-amber-400"
            )

            def delete():
                try:
                    delete_portfolio(portfolio_id)
                except Exception as ex:
                    ui.notify(f"Nie usunięto portfela: {ex}", color="red")
                    return
                dialog.close()
                remaining = list_portfolios()
                if remaining.empty:
                    ui.navigate.reload()
                    return
                self.active_portfolio_id = int(remaining.iloc[0]["id"])
                self.selected_ticker = None
                self._update_state()
                self._start_market_refresh()
                ui.notify("Portfel został usunięty.", color="green")

            with ui.row().classes("justify-end gap-2 flex-wrap"):
                ui.button("Anuluj", on_click=dialog.close)
                ui.button(
                    "Eksportuj historię",
                    on_click=lambda: self._download_transaction_export("csv"),
                ).props("outline")
                ui.button("Usuń portfel", color="red", on_click=delete)
        dialog.open()

    def _handle_main_chart_days_selection(self, days):
        self.main_days = days
        self.build_main_chart.refresh()

    def _handle_details_chart_days_selection(self, days):
        self.details_days = days
        self.build_ticker_details_chart.refresh()

    def _handle_chart_mode_selection(self, mode):
        self.chart_mode = mode
        self.build_main_chart.refresh()

    async def _handle_position_click(self, event):
        ticker = extract_clickable_position_ticker(event.args, self.portfolio.tickers)
        if ticker is None:
            return
        self.selected_ticker = ticker
        self.build_ticker_selection_controls.refresh()
        if self.tabs is not None and self.tab_details is not None:
            self.tabs.set_value(self.tab_details)
        await self._handle_ticker_selection(ticker)

    async def _handle_ticker_selection(self, ticker):
        self.selected_ticker = ticker
        portfolio = self.portfolio
        self.build_ticker_details_chart.refresh()
        self.build_transactions_table.refresh()
        await asyncio.to_thread(portfolio.refresh_ticker_history_ohlc, ticker)
        if portfolio is not self.portfolio or self.selected_ticker != ticker:
            return
        self.build_ticker_details_chart.refresh()
        self.build_app_header.refresh()

    def _start_market_refresh(self):
        if self._market_refresh_task and not self._market_refresh_task.done():
            return self._market_refresh_task
        self._market_refresh_task = asyncio.create_task(self._refresh_market_data())
        return self._market_refresh_task

    async def _refresh_market_data(self):
        try:
            while True:
                portfolio = self.portfolio
                await asyncio.to_thread(portfolio.refresh_market_data)
                if portfolio is not self.portfolio:
                    continue
                if self.selected_ticker:
                    await asyncio.to_thread(
                        portfolio.refresh_ticker_history_ohlc,
                        self.selected_ticker,
                    )
                if portfolio is self.portfolio:
                    break
            self._apply_portfolio_state()
            self.build_kpi_cards.refresh()
            self.build_positions_table.refresh()
            self.build_pie_chart.refresh()
            self.build_main_chart.refresh()
            self.build_app_header.refresh()
            self.build_ticker_details_chart.refresh()
            self.build_best_worst_transactions.refresh()
        except Exception as ex:
            ui.notify(
                f"Nie udało się odświeżyć danych rynku: {ex}",
                color="red",
                duration=10.0,
            )

    def _download_transaction_export(self, file_format):
        if self.active_portfolio_id is None:
            ui.notify("Najpierw załóż portfel.", color="orange")
            return
        safe_name = "".join(
            char if char.isalnum() or char in "-_" else "-"
            for char in (self.active_portfolio_name or "portfel")
        ).strip("-")
        try:
            if file_format == "csv":
                ui.download(
                    export_transactions_csv(self.active_portfolio_id),
                    filename=f"stockflow-{safe_name}.csv",
                    media_type="text/csv;charset=utf-8",
                )
            elif file_format == "json":
                ui.download(
                    export_transactions_json(self.active_portfolio_id),
                    filename=f"stockflow-{safe_name}.json",
                    media_type="application/json;charset=utf-8",
                )
            else:
                raise ValueError(f"Nieobsługiwany format eksportu: {file_format}")
        except Exception as ex:
            ui.notify(
                f"Nie udało się wyeksportować danych: {ex}", color="red", duration=10.0
            )

    def _handle_insert_transaction(
        self,
        date_input,
        ticker_input,
        type_input,
        shares_input,
        price_input,
        currency_input,
        commission_input,
    ):
        ticker_input, shares_input, commission_input = (
            normalize_transaction_form_values(
                type_input, ticker_input, shares_input, commission_input
            )
        )
        if self.active_portfolio_id is None:
            ui.notify("Najpierw załóż portfel.", color="orange")
            return
        try:
            add_transactions(
                date_input,
                ticker_input,
                type_input,
                shares_input,
                price_input,
                currency_input,
                commission_input,
                portfolio_id=self.active_portfolio_id,
            )
        except Exception as ex:
            ui.notify(f"Nie dodano transakcji: {ex}", color="red", duration=10.0)
            return
        try:
            self._update_state()
            self._start_market_refresh()
        except Exception as ex:
            ui.notify(
                f"Transakcja została dodana, ale nie udało się odświeżyć panelu: {ex}",
                color="red",
                duration=10.0,
            )
            return
        ui.notify("Transakcja została pomyślnie dodana!", color="green")

    async def _handle_refresh(self):
        self._update_state()
        await self._start_market_refresh()
        ui.notify("Dane portfela zostały odświeżone!", color="green")

    async def _selected_transaction(self, grid):
        row = await grid.get_selected_row()
        if not row:
            ui.notify("Najpierw wybierz transakcję.", color="orange")
            return None
        return row

    async def _open_edit_transaction_dialog(self, grid):
        transaction = await self._selected_transaction(grid)
        if transaction is None:
            return
        self._open_edit_transaction_dialog_for_row(transaction)

    def _open_edit_transaction_dialog_for_row(self, transaction):
        if not isinstance(transaction, dict) or "id" not in transaction:
            return
        with ui.dialog() as dialog, card("w-full sm:w-96 max-w-[calc(100vw-2rem)]"):
            section_title(
                f"Edytuj transakcję #{transaction['id']}", "text-lg font-bold"
            )
            date_input = ui.date(value=transaction["date"])
            type_input = ui.select(
                label="Typ",
                value=transaction["type"],
                options=sorted(SUPPORTED_OPERATION_TYPES),
            )
            ticker_container = ui.column()
            with ticker_container:
                ticker_input = ui.input(label="Ticker", value=transaction["ticker"])
            shares_container = ui.column()
            with shares_container:
                shares_input = ui.number(
                    label="Ilość", value=transaction["shares"], precision=2
                )
            currency_input = ui.input(label="Waluta", value=transaction["currency"])
            price_input = ui.number(
                label="Cena / kwota", value=transaction["price"], precision=2
            )
            commission_container = ui.column()
            with commission_container:
                commission_input = ui.number(
                    label="Prowizja", value=transaction["commission"], precision=2
                )

            def update_field_visibility():
                config = transaction_field_config(type_input.value)
                ticker_container.set_visibility(config["show_ticker"])
                shares_container.set_visibility(config["show_shares"])
                commission_container.set_visibility(config["show_commission"])
                price_input.label = config["price_label"]

            type_input.on_value_change(update_field_visibility)
            update_field_visibility()
            with ui.row().classes("justify-end gap-2"):
                ui.button("Anuluj", on_click=dialog.close)
                ui.button(
                    "Zapisz",
                    on_click=lambda: self._save_transaction_edit(
                        dialog,
                        transaction["id"],
                        date_input.value,
                        ticker_input.value,
                        type_input.value,
                        shares_input.value,
                        price_input.value,
                        currency_input.value,
                        commission_input.value,
                    ),
                )
        dialog.open()

    def _save_transaction_edit(
        self,
        dialog,
        transaction_id,
        date,
        ticker,
        type_,
        shares,
        price,
        currency,
        commission,
    ):
        ticker, shares, commission = normalize_transaction_form_values(
            type_, ticker, shares, commission
        )
        try:
            update_transaction(
                transaction_id,
                date=date,
                ticker=ticker,
                type=type_,
                shares=shares,
                price=price,
                currency=currency,
                commission=commission,
            )
            dialog.close()
            self._update_state()
            self._start_market_refresh()
            ui.notify(
                "Transakcja została zaktualizowana i objęta audytem.", color="green"
            )
        except Exception as ex:
            ui.notify(
                f"Nie zaktualizowano transakcji: {ex}", color="red", duration=10.0
            )

    async def _open_delete_transaction_dialog(self, grid):
        transaction = await self._selected_transaction(grid)
        if transaction is None:
            return
        with ui.dialog() as dialog, card():
            ui.label(f"Czy na pewno usunąć transakcję #{transaction['id']}?")
            with ui.row().classes("justify-end gap-2"):
                ui.button("Anuluj", on_click=dialog.close)
                ui.button(
                    "Usuń",
                    color="red",
                    on_click=lambda: self._remove_transaction(
                        dialog, transaction["id"]
                    ),
                )
        dialog.open()

    def _remove_transaction(self, dialog, transaction_id):
        try:
            delete_transaction(transaction_id)
            dialog.close()
            self._update_state()
            self._start_market_refresh()
            ui.notify("Transakcja została usunięta i objęta audytem.", color="green")
        except Exception as ex:
            ui.notify(f"Nie usunięto transakcji: {ex}", color="red", duration=10.0)

    async def _handle_csv_upload(self, e):
        import inspect
        import io

        try:
            if hasattr(e, "file"):
                res = e.file.read()
            elif hasattr(e, "content"):
                res = e.content.read()
            else:
                raise AttributeError("Brak atrybutu pliku w obiekcie zdarzenia.")
            if inspect.isawaitable(res):
                content_bytes = await res
            else:
                content_bytes = res
            try:
                df = pd.read_csv(io.BytesIO(content_bytes), sep=None, engine="python")
            except Exception:
                df = pd.read_csv(io.BytesIO(content_bytes), sep=";")
            df.columns = [str(c).lower().strip() for c in df.columns]
            column_mapping = {
                "time": "date",
                "data": "date",
                "symbol": "ticker",
                "akcja": "ticker",
                "shares": "shares",
                "ilosc": "shares",
                "ilość": "shares",
                "price": "price",
                "cena": "price",
                "commission": "commission",
                "prowizja": "commission",
                "currency": "currency",
                "waluta": "currency",
            }
            df = df.rename(columns=column_mapping)
            required_defaults = {
                "currency": DEFAULT_CURRENCY,
                "commission": 0.0,
                "shares": 0.0,
                "price": 0.0,
            }
            for col, default_val in required_defaults.items():
                if col not in df.columns:
                    df[col] = default_val
            if "date" in df.columns:
                df["date"] = pd.to_datetime(df["date"]).dt.strftime("%Y-%m-%d")
            add_transactions_df(df, self.active_portfolio_id)
        except Exception as ex:
            ui.notify(
                f"Błąd podczas wczytywania pliku: {ex}", color="red", duration=10.0
            )
            return
        try:
            self._update_state()
            self._start_market_refresh()
        except Exception as ex:
            ui.notify(
                f"Transakcje zostały dodane, ale nie udało się odświeżyć panelu: {ex}",
                color="red",
                duration=10.0,
            )
            return
        ui.notify(f"Pomyślnie załadowano {len(df)} transakcji!", color="green")

    ### ---Build UI--- ###

    def build(self):
        ui.add_head_html("<style>.q-field__native { justify-content: center; }</style>")
        ui.timer(0.1, self._start_market_refresh, once=True)
        self.build_app_header()

        if self.active_portfolio_id is None:
            with card("w-full sm:w-96 max-w-full"):
                section_title("Załóż pierwszy portfel")
                ui.label(
                    "Nie ma jeszcze żadnego portfela. Nadaj nazwę pierwszemu, "
                    "na przykład IKE albo OKI."
                ).classes(MUTED_TEXT_CLASSES)
                name_input = ui.input(label="Nazwa portfela").classes("w-full")

                def create_first():
                    try:
                        create_portfolio(name_input.value)
                    except Exception as ex:
                        ui.notify(f"Nie utworzono portfela: {ex}", color="red")
                        return
                    ui.navigate.reload()

                ui.button("Utwórz portfel", on_click=create_first)
            return

        with ui.tabs().classes("w-full") as tabs:
            tab_general = ui.tab("Ogólne")
            tab_details = ui.tab("Szczegóły")
            tab_data_settings = ui.tab("Dane i Ustawienia")
        self.tabs = tabs
        self.tab_details = tab_details

        with ui.tab_panels(tabs, value=tab_general).classes("w-full bg-transparent"):
            with ui.tab_panel(tab_general):
                with ui.row().classes(
                    "w-full flex-col xl:flex-row xl:flex-nowrap gap-4 items-start"
                ):
                    with ui.element("div").classes("w-full xl:w-auto grow min-w-0"):
                        self.build_kpi_cards()
                        self.build_positions_table()
                    with ui.element("div").classes("w-full xl:w-96 shrink-0"):
                        self.build_pie_chart()
                with ui.row().classes(
                    "w-full flex-col md:flex-row md:flex-nowrap gap-4"
                ):
                    with ui.column().classes(
                        "flex flex-row md:flex-col gap-2 flex-wrap"
                    ):
                        self.build_main_chart_days_controls()
                        self.build_chart_mode_controls()
                    with ui.element("div").classes("w-full md:w-auto grow min-w-0"):
                        self.build_main_chart()

            with ui.tab_panel(tab_details):
                with ui.row().classes(
                    "w-full flex-col md:flex-row md:flex-nowrap gap-4"
                ):
                    with ui.column().classes(
                        "flex flex-row md:flex-col gap-2 flex-wrap"
                    ):
                        self.build_ticker_selection_controls()
                        self.build_details_chart_days_controls()
                    with ui.element("div").classes("w-full md:w-auto grow min-w-0"):
                        self.build_ticker_details_chart()
                with ui.row().classes("w-full flex-wrap gap-4"):
                    self.build_best_worst_transactions()

            with ui.tab_panel(tab_data_settings):
                with ui.row().classes("w-full flex-wrap gap-4 items-start"):
                    self.build_insert_transaction_form()
                    self.build_csv_upload_form()
                    self.build_export_form()
                with card("w-full mt-4"):
                    section_title("Zarządzanie transakcjami", "text-lg font-bold mb-3")
                    self.build_transactions_table()


if __name__ in {"__main__", "__mp_main__"}:
    init_db()
    dashboard = Dashboard()
    dashboard.build()
    ui.run(title="StockFlow", port=8001, dark=True, reload=False, host="0.0.0.0")
