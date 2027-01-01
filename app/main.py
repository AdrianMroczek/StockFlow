import asyncio
import os
from contextlib import contextmanager
from dataclasses import asdict, dataclass

import pandas as pd
from charts import (
    PORTFOLIO_CHART_MODES,
    build_candlestick_option,
    build_composition_donut_option,
    build_portfolio_history_option,
    calculate_moving_averages,
)
from constants import (
    DEFAULT_CHART_DAYS,
    DEFAULT_CURRENCY,
    MARKET_DATA_PROVIDER,
    MARKET_NOTICE_DURATION_SECONDS,
    SHARE_TOLERANCE,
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
from nicegui import app, ui
from portfolio import (
    Portfolio,
    calculate_year_return,
    get_available_return_years,
)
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
CHART_RANGE_OPTIONS = (
    (30, "1M"),
    (90, "3M"),
    (180, "6M"),
    (365, "1R"),
    (1095, "3R"),
    (1826, "5R"),
    (None, "Max"),
)
TAB_GENERAL = "general"
TAB_DETAILS = "details"
TAB_DATA = "data"
VALID_TABS = (TAB_GENERAL, TAB_DETAILS, TAB_DATA)
VALID_RANGE_DAYS = frozenset(days for days, _ in CHART_RANGE_OPTIONS)
VALID_CHART_MODES = frozenset(mode for mode, _ in PORTFOLIO_CHART_MODES)
VALID_MA_MODES = frozenset({"SMA", "EMA"})
STORAGE_SECRET = os.environ.get(
    "STOCKFLOW_STORAGE_SECRET", "stockflow-local-dev-secret"
)
VIEW_STATE_STORAGE_KEY = "view_state"
GRID_STATES_STORAGE_KEY = "grid_states"


@dataclass
class ViewState:
    active_portfolio_id: int | None = None
    active_tab: str = TAB_GENERAL
    selected_ticker: str | None = None
    main_days: int | None = DEFAULT_CHART_DAYS
    details_days: int | None = DEFAULT_CHART_DAYS
    chart_mode: str = "value"
    ma_mode: str = "SMA"
    selected_return_year: int | None = None


def _safe_int_or_none(value):
    if value is None or isinstance(value, bool):
        return None
    try:
        return int(value)
    except (TypeError, ValueError):
        return None


def _sanitize_range_days(value):
    if value is None:
        return None
    parsed = _safe_int_or_none(value)
    if parsed is None or parsed not in VALID_RANGE_DAYS:
        return DEFAULT_CHART_DAYS
    return parsed


def load_view_state(storage, default_portfolio_id=None):
    raw = storage.get(VIEW_STATE_STORAGE_KEY) if storage is not None else None
    if not isinstance(raw, dict):
        return ViewState(active_portfolio_id=default_portfolio_id)

    portfolio_id = _safe_int_or_none(raw.get("active_portfolio_id"))
    if portfolio_id is None:
        portfolio_id = default_portfolio_id

    active_tab = raw.get("active_tab")
    if active_tab not in VALID_TABS:
        active_tab = TAB_GENERAL

    selected_ticker = raw.get("selected_ticker")
    if not isinstance(selected_ticker, str) or not selected_ticker.strip():
        selected_ticker = None

    main_days = _sanitize_range_days(raw.get("main_days", DEFAULT_CHART_DAYS))
    details_days = _sanitize_range_days(raw.get("details_days", DEFAULT_CHART_DAYS))

    chart_mode = raw.get("chart_mode")
    if chart_mode not in VALID_CHART_MODES:
        chart_mode = "value"

    ma_mode = raw.get("ma_mode")
    if ma_mode not in VALID_MA_MODES:
        ma_mode = "SMA"

    selected_return_year = _safe_int_or_none(raw.get("selected_return_year"))

    return ViewState(
        active_portfolio_id=portfolio_id,
        active_tab=active_tab,
        selected_ticker=selected_ticker,
        main_days=main_days,
        details_days=details_days,
        chart_mode=chart_mode,
        ma_mode=ma_mode,
        selected_return_year=selected_return_year,
    )


def save_view_state(storage, state):
    if storage is None or not isinstance(state, ViewState):
        return
    storage[VIEW_STATE_STORAGE_KEY] = asdict(state)


def load_grid_state(storage, grid_key):
    if storage is None:
        return None
    all_states = storage.get(GRID_STATES_STORAGE_KEY)
    if not isinstance(all_states, dict):
        return None
    entry = all_states.get(grid_key)
    if not isinstance(entry, dict):
        return None
    column_state = entry.get("column_state")
    filter_model = entry.get("filter_model")
    return {
        "column_state": column_state if isinstance(column_state, list) else None,
        "filter_model": filter_model if isinstance(filter_model, dict) else None,
    }


def save_grid_state(storage, grid_key, column_state, filter_model):
    if storage is None:
        return
    all_states = dict(storage.get(GRID_STATES_STORAGE_KEY) or {})
    all_states[grid_key] = {
        "column_state": column_state if isinstance(column_state, list) else None,
        "filter_model": filter_model if isinstance(filter_model, dict) else None,
    }
    storage[GRID_STATES_STORAGE_KEY] = all_states


def get_searchable_tickers(portfolio_tickers, transactions_df=None):
    tickers = {
        str(ticker).strip().upper()
        for ticker in (portfolio_tickers or ())
        if str(ticker).strip() and str(ticker).strip().upper() != DEFAULT_CURRENCY
    }
    if transactions_df is not None and not transactions_df.empty:
        security_rows = transactions_df[
            transactions_df["type"]
            .fillna("")
            .astype(str)
            .str.strip()
            .str.upper()
            .isin(SECURITY_OPERATION_TYPES)
        ]
        for value in security_rows["ticker"].dropna().tolist():
            symbol = str(value).strip().upper()
            if symbol and symbol != DEFAULT_CURRENCY:
                tickers.add(symbol)
    return sorted(tickers)


SHORTCUT_ACTIONS = {
    "1": "tab_general",
    "2": "tab_details",
    "3": "tab_data",
    "r": "refresh",
    "n": "new_transaction",
    "/": "focus_search",
}


def resolve_keyboard_shortcut(
    key,
    *,
    ctrl=False,
    meta=False,
    alt=False,
    is_keydown=True,
    blocked_by_ui=False,
):
    if not is_keydown or blocked_by_ui or ctrl or meta or alt:
        return None
    normalized = str(key or "").lower()
    return SHORTCUT_ACTIONS.get(normalized)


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
            result["unrealized_pnl"] = _to_grid_number(
                securities["profit_loss"].sum(min_count=1)
            )
    return result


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
    def __init__(self, storage=None):
        self._market_refresh_task = None
        self._last_market_notice = None
        self._storage_override = storage
        self.tabs = None
        self._ticker_search_select = None
        self._new_tx_ticker_input = None
        self.portfolios = list_portfolios()
        default_portfolio_id = (
            int(self.portfolios.iloc[0]["id"]) if not self.portfolios.empty else None
        )
        self.view_state = load_view_state(
            self._get_user_storage(), default_portfolio_id=default_portfolio_id
        )
        self._update_state(refresh_ui=False)

    def _get_user_storage(self):
        if self._storage_override is not None:
            return self._storage_override
        try:
            return app.storage.user
        except RuntimeError:
            return None

    def _persist_view_state(self):
        save_view_state(self._get_user_storage(), self.view_state)

    def _attach_grid_persistence(self, grid, grid_key):
        grid.on(
            "gridReady",
            lambda _e, g=grid, k=grid_key: self._restore_grid_state(g, k),
        )
        grid.on(
            "sortChanged",
            lambda _e, g=grid, k=grid_key: self._save_grid_state(g, k),
        )
        grid.on(
            "filterChanged",
            lambda _e, g=grid, k=grid_key: self._save_grid_state(g, k),
        )
        grid.on(
            "columnResized",
            lambda e, g=grid, k=grid_key: (
                self._save_grid_state(g, k)
                if isinstance(e.args, dict) and e.args.get("finished")
                else None
            ),
        )
        grid.on(
            "columnMoved",
            lambda e, g=grid, k=grid_key: (
                self._save_grid_state(g, k)
                if isinstance(e.args, dict) and e.args.get("finished")
                else None
            ),
        )

    async def _restore_grid_state(self, grid, grid_key):
        saved = load_grid_state(self._get_user_storage(), grid_key)
        if not saved:
            return
        try:
            if saved["column_state"]:
                await grid.run_grid_method(
                    "applyColumnState",
                    {"state": saved["column_state"], "applyOrder": True},
                )
            if saved["filter_model"] is not None:
                await grid.run_grid_method("setFilterModel", saved["filter_model"])
        except Exception:  # noqa: BLE001
            return

    async def _save_grid_state(self, grid, grid_key):
        storage = self._get_user_storage()
        if storage is None:
            return
        try:
            column_state = await grid.run_grid_method("getColumnState")
            filter_model = await grid.run_grid_method("getFilterModel")
        except Exception:  # noqa: BLE001
            return
        save_grid_state(storage, grid_key, column_state, filter_model)

    @property
    def active_portfolio_name(self):
        if self.view_state.active_portfolio_id is None or self.portfolios.empty:
            return None
        match = self.portfolios[
            self.portfolios["id"].eq(self.view_state.active_portfolio_id)
        ]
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
            self.view_state.selected_ticker is None
            or self.view_state.selected_ticker not in self.portfolio.tickers
        ):
            self.view_state.selected_ticker = self.portfolio.tickers[0]
        elif not self.portfolio.tickers:
            self.view_state.selected_ticker = None
        available_years = get_available_return_years(self.df_history)
        current_year = int(pd.Timestamp.today().year)
        if not available_years:
            self.view_state.selected_return_year = None
        elif self.view_state.selected_return_year not in available_years:
            self.view_state.selected_return_year = (
                current_year if current_year in available_years else available_years[0]
            )

    def _update_state(self, refresh_ui=True):
        self.portfolios = list_portfolios()
        portfolio_ids = [int(value) for value in self.portfolios["id"].tolist()]
        if self.view_state.active_portfolio_id not in portfolio_ids:
            self.view_state.active_portfolio_id = (
                portfolio_ids[0] if portfolio_ids else None
            )
        if self.view_state.active_portfolio_id is None:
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
            self.transactions = get_all_transactions(
                self.view_state.active_portfolio_id
            )
        self.portfolio = Portfolio(self.transactions, refresh_prices=False)
        self._apply_portfolio_state()
        self._persist_view_state()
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

    @staticmethod
    def _format_money_pl(value):
        if value is None or pd.isna(value):
            return "—"
        return f"{float(value):,.2f}".replace(",", " ").replace(".", ",") + " PLN"

    @staticmethod
    def _format_signed_delta(value, pct):
        if value is None or pd.isna(value):
            return "—"
        val = 0.0 if abs(float(value)) < 0.005 else float(value)
        sign = "+" if val > 0 else ""
        money = f"{sign}{val:,.2f}".replace(",", " ").replace(".", ",") + " PLN"
        if pct is None or pd.isna(pct):
            return money
        p_val = 0.0 if abs(float(pct)) < 0.005 else float(pct)
        p_sign = "+" if p_val > 0 else ""
        return f"{money} ({p_sign}{p_val:.2f}%)"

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
                    if self.view_state.active_portfolio_id is not None:
                        ui.select(
                            label="Portfel",
                            value=self.view_state.active_portfolio_id,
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
                        searchable_tickers = get_searchable_tickers(
                            self.portfolio.tickers, self.transactions
                        )
                        self._ticker_search_select = (
                            ui.select(
                                options=searchable_tickers,
                                value=None,
                                with_input=True,
                                clearable=True,
                                label="Szukaj tickera (/)",
                                on_change=lambda e: self._handle_ticker_search_select(
                                    e.value
                                ),
                            )
                            .classes("w-48")
                            .props("dense outlined hide-bottom-space")
                        )
                    ui.label(f"Stan notowań: {state_label}").classes("text-sm")
                    if self.portfolio.estimated_tickers:
                        estimated = ", ".join(sorted(self.portfolio.estimated_tickers))
                        ui.label(f"Cena szacowana: {estimated}").classes(
                            "text-sm text-amber-400"
                        )
                with ui.row().classes("items-center gap-4 flex-wrap"):
                    ui.label(
                        "Skróty: 1/2/3 zakładki · R odśwież · N nowa transakcja · / szukaj"
                    ).classes(f"text-xs {MUTED_TEXT_CLASSES}")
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
        deltas = calculate_kpi_deltas(self.df_history, self.positions)
        value_sublabel = (
            f"Dzień: {self._format_signed_delta(deltas['day_delta'], deltas['day_delta_pct'])} · "
            f"Tydzień: {self._format_signed_delta(deltas['week_delta'], deltas['week_delta_pct'])}"
        )
        cash_sublabel = (
            f"Waga: {deltas['cash_weight_pct']:.2f}% portfela"
            if deltas["cash_weight_pct"] is not None
            else None
        )
        profit_sublabel = (
            f"Niezrealizowany (pozycje): {self._format_signed_delta(deltas['unrealized_pnl'], None)}"
            if deltas["unrealized_pnl"] is not None
            else None
        )

        with ui.element("div").classes(
            "grid grid-cols-1 sm:grid-cols-2 2xl:grid-cols-4 gap-4 mb-4 w-full"
        ):
            kpi_card(
                "Wartość Portfela",
                self._format_money(self.latest["portfolio_value"]),
                sublabel=value_sublabel,
            )
            kpi_card(
                "Zainwestowany Kapitał",
                self._format_money(self.latest["invested_capital"]),
            )
            kpi_card(
                "Zysk / Strata",
                profit_label,
                f"text-2xl font-bold {profit_loss_color}",
                sublabel=profit_sublabel,
            )
            kpi_card(
                "Dostępne Środki",
                self._format_money(self.latest["available_funds"]),
                sublabel=cash_sublabel,
            )

        available_years = get_available_return_years(self.df_history)
        year_return = (
            calculate_year_return(
                self.df_history,
                self.transactions,
                self.view_state.selected_return_year,
            )
            if self.view_state.selected_return_year is not None
            else None
        )
        with ui.element("div").classes(
            "grid grid-cols-1 md:grid-cols-2 gap-4 mb-4 w-full"
        ):
            if deltas["largest_ticker"] is not None:
                largest_sub = (
                    f"Wartość: {self._format_money_pl(deltas['largest_value'])}"
                    + (
                        f" · Waga: {deltas['largest_weight_pct']:.2f}%"
                        if deltas["largest_weight_pct"] is not None
                        else ""
                    )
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
                        year_return["title"]
                        if year_return is not None
                        else "Zwrot roczny"
                    )
                    ui.label(title_text).classes(f"text-sm {MUTED_TEXT_CLASSES}")
                    if available_years:
                        ui.select(
                            value=self.view_state.selected_return_year,
                            options={y: str(y) for y in available_years},
                            on_change=lambda e: self._handle_return_year_change(
                                e.value
                            ),
                        ).classes("w-24").props("dense outlined")
                if year_return is None:
                    ui.label("Brak danych").classes("text-2xl font-bold")
                else:
                    ui.label(
                        f"Kapitał roku: {self._format_money_pl(year_return['year_capital'])}"
                    ).classes("text-2xl font-bold")
                    yr_profit = year_return["profit"]
                    yr_pct = year_return["return_pct"]
                    yr_color = (
                        NEGATIVE_CLASSES
                        if not pd.isna(yr_profit) and yr_profit < 0
                        else POSITIVE_CLASSES
                    )
                    ui.label(self._format_signed_delta(yr_profit, yr_pct)).classes(
                        f"text-sm font-semibold {yr_color}"
                    )
                    start_label = (
                        f"Start ({year_return['period_start']}): "
                        if year_return["is_partial_start_year"]
                        else "Start (1.01): "
                    )
                    breakdown = (
                        f"{start_label}{self._format_money_pl(year_return['starting_capital'])}"
                        f" + Wpłaty: {self._format_money_pl(year_return['deposits'])}"
                        f" − Wypłaty: {self._format_money_pl(year_return['withdrawals'])}"
                    )
                    ui.label(breakdown).classes(f"text-xs {MUTED_TEXT_CLASSES}")
                    if year_return["is_partial_start_year"]:
                        ui.label(
                            f"Okres od startu portfela ({year_return['period_start']})"
                        ).classes("text-xs text-amber-400")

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
            self._attach_grid_persistence(grid, "positions")

    @ui.refreshable
    def build_pie_chart(self):
        option = build_composition_donut_option(self.composition)
        if not option:
            with card("w-full h-96 items-center justify-center"):
                message = (
                    "Brak notowań rynku - wycena jest niedostępna"
                    if self.portfolio.has_open_holdings
                    else "Brak aktywnych pozycji"
                )
                ui.label(message).classes(MUTED_TEXT_CLASSES)
            return
        with card("w-full"):
            section_title("Skład portfela", "text-base font-bold mb-1")
            chart = ui.echart(option).classes("w-full").style("height: 390px")
            chart.on("chart:click", self._handle_donut_click)

    @ui.refreshable
    def build_main_chart(self):
        if self.df_history.empty:
            with card("w-full h-[clamp(340px,55vh,560px)] items-center justify-center"):
                ui.label("Brak historii portfela").classes(MUTED_TEXT_CLASSES)
            return
        if self.view_state.main_days is None:
            df_filtered = self.df_history
        else:
            max_date = self.df_history["date"].max()
            start_date = max_date - pd.Timedelta(days=self.view_state.main_days)
            df_filtered = self.df_history[self.df_history["date"] >= start_date]
        option = build_portfolio_history_option(
            df_filtered,
            mode=self.view_state.chart_mode,
            full_history=self.df_history,
        )
        if not option:
            with card("w-full h-[clamp(340px,55vh,560px)] items-center justify-center"):
                ui.label("Wycena niedostępna z powodu braku notowań rynku").classes(
                    MUTED_TEXT_CLASSES
                )
            return
        with card("w-full"):
            ui.echart(option).classes("w-full").style(
                "height: clamp(340px, 55vh, 560px)"
            )

    @ui.refreshable
    def build_ticker_selection_controls(self):
        with ui.row().classes("w-auto gap-4 items-center"):
            options = self.portfolio.tickers if self.portfolio.tickers else []
            ui.select(
                value=self.view_state.selected_ticker,
                options=options,
                on_change=lambda e: self._handle_ticker_selection(e.value),
            ).classes(SELECT_CLASSES)

    @ui.refreshable
    def build_ticker_details_chart(self):
        if (
            self.view_state.selected_ticker is None
            or self.view_state.selected_ticker not in self.portfolio.tickers
        ):
            with card(
                "w-full h-[clamp(380px,60vh,640px)] items-center justify-center mb-4"
            ):
                ui.label("Wybierz spółkę, aby zobaczyć szczegóły").classes(
                    MUTED_TEXT_CLASSES
                )
            return
        df_ticker_details = self.portfolio.get_ticker_history_ohlc(
            self.view_state.selected_ticker
        ).sort_index()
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
            mode=self.view_state.ma_mode,
            windows=SMA_WINDOWS,
        )
        if self.view_state.details_days is None:
            df_filtered = df_ticker_details
        else:
            max_date = df_ticker_details.index.max()
            start_date = max_date - pd.Timedelta(days=self.view_state.details_days)
            df_filtered = df_ticker_details[df_ticker_details.index >= start_date]
        cost = self.portfolio.get_position_cost(self.view_state.selected_ticker)
        avg_price = (
            cost["average_price"]
            if cost["shares"] > SHARE_TOLERANCE and cost["average_price"] > 0
            else None
        )
        ticker_transactions = (
            self.portfolio.transactions[
                self.portfolio.transactions["ticker"].eq(
                    self.view_state.selected_ticker
                )
            ]
            if not self.portfolio.transactions.empty
            else pd.DataFrame()
        )
        option = build_candlestick_option(
            df_filtered,
            averages=averages,
            transactions=ticker_transactions,
            avg_price=avg_price,
        )
        with card("w-full mb-4"):
            ui.echart(option).classes("w-full").style(
                "height: clamp(380px, 60vh, 640px)"
            )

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
        self._attach_grid_persistence(grid, "transactions")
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
                        self._new_tx_ticker_input = ticker_input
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

    @ui.refreshable
    def build_main_chart_days_controls(self):
        with ui.row().classes("w-auto gap-1 flex-wrap items-center"):
            for days, label in CHART_RANGE_OPTIONS:
                is_active = self.view_state.main_days == days
                ui.button(
                    label,
                    on_click=lambda d=days: self._handle_main_chart_days_selection(d),
                    color="primary" if is_active else None,
                ).props("dense" if is_active else "dense outline").classes("min-w-12")

    @ui.refreshable
    def build_details_chart_days_controls(self):
        with ui.row().classes("w-auto gap-1 flex-wrap items-center"):
            for days, label in CHART_RANGE_OPTIONS:
                is_active = self.view_state.details_days == days
                button = ui.button(
                    label,
                    on_click=lambda d=days: self._handle_details_chart_days_selection(
                        d
                    ),
                    color="primary" if is_active else None,
                ).props("dense" if is_active else "dense outline")
                button.classes("min-w-12")

    @ui.refreshable
    def build_ma_mode_controls(self):
        with ui.row().classes("w-auto gap-1 items-center"):
            for mode in ("SMA", "EMA"):
                is_active = self.view_state.ma_mode == mode
                ui.button(
                    mode,
                    on_click=lambda m=mode: self._handle_ma_mode_selection(m),
                    color="primary" if is_active else None,
                ).props("dense" if is_active else "dense outline").classes("min-w-12")

    @ui.refreshable
    def build_chart_mode_controls(self):
        with ui.row().classes("w-auto gap-1 flex-wrap items-center"):
            for mode, label in PORTFOLIO_CHART_MODES:
                is_active = self.view_state.chart_mode == mode
                ui.button(
                    label,
                    on_click=lambda m=mode: self._handle_chart_mode_selection(m),
                    color="primary" if is_active else None,
                ).props("dense" if is_active else "dense outline")

    ### ---Helper methods--- ###

    def _handle_tab_change(self, tab_key):
        if tab_key in VALID_TABS:
            self.view_state.active_tab = tab_key
            self._persist_view_state()

    def _set_active_tab(self, tab_key):
        if tab_key not in VALID_TABS:
            return
        self.view_state.active_tab = tab_key
        self._persist_view_state()
        if self.tabs is not None:
            self.tabs.set_value(tab_key)

    def _handle_portfolio_switch(self, portfolio_id):
        if (
            portfolio_id is None
            or int(portfolio_id) == self.view_state.active_portfolio_id
        ):
            return
        self.view_state.active_portfolio_id = int(portfolio_id)
        self.view_state.selected_ticker = None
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
                self.view_state.active_portfolio_id = portfolio_id
                self.view_state.selected_ticker = None
                self._update_state()
                self._start_market_refresh()
                ui.notify("Portfel został utworzony.", color="green")

            with ui.row().classes("justify-end gap-2"):
                ui.button("Anuluj", on_click=dialog.close)
                ui.button("Utwórz", on_click=create)
        dialog.open()

    def _open_rename_portfolio_dialog(self):
        if self.view_state.active_portfolio_id is None:
            return
        with ui.dialog() as dialog, card("w-full sm:w-96 max-w-[calc(100vw-2rem)]"):
            section_title("Zmień nazwę portfela")
            name_input = ui.input(
                label="Nazwa portfela", value=self.active_portfolio_name
            ).classes("w-full")

            def rename():
                try:
                    rename_portfolio(
                        self.view_state.active_portfolio_id, name_input.value
                    )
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
        if self.view_state.active_portfolio_id is None:
            return
        portfolio_id = self.view_state.active_portfolio_id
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
                self.view_state.active_portfolio_id = int(remaining.iloc[0]["id"])
                self.view_state.selected_ticker = None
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
        self.view_state.main_days = days
        self._persist_view_state()
        self.build_main_chart_days_controls.refresh()
        self.build_main_chart.refresh()

    def _handle_details_chart_days_selection(self, days):
        self.view_state.details_days = days
        self._persist_view_state()
        self.build_details_chart_days_controls.refresh()
        self.build_ticker_details_chart.refresh()

    def _handle_ma_mode_selection(self, mode):
        self.view_state.ma_mode = mode
        self._persist_view_state()
        self.build_ma_mode_controls.refresh()
        self.build_ticker_details_chart.refresh()

    def _handle_chart_mode_selection(self, mode):
        self.view_state.chart_mode = mode
        self._persist_view_state()
        self.build_chart_mode_controls.refresh()
        self.build_main_chart.refresh()

    def _handle_return_year_change(self, year):
        if year is None:
            return
        self.view_state.selected_return_year = int(year)
        self._persist_view_state()
        self.build_kpi_cards.refresh()

    async def _open_ticker_details(self, ticker):
        self.view_state.selected_ticker = ticker
        self.build_ticker_selection_controls.refresh()
        self._set_active_tab(TAB_DETAILS)
        await self._handle_ticker_selection(ticker)

    async def _handle_position_click(self, event):
        ticker = extract_clickable_position_ticker(event.args, self.portfolio.tickers)
        if ticker is None:
            return
        await self._open_ticker_details(ticker)

    async def _handle_donut_click(self, event):
        ticker = extract_clickable_donut_ticker(event.args, self.portfolio.tickers)
        if ticker is None:
            return
        await self._open_ticker_details(ticker)

    async def _handle_ticker_search_select(self, ticker):
        if not ticker or ticker not in self.portfolio.tickers:
            return
        if self._ticker_search_select is not None:
            self._ticker_search_select.set_value(None)
        await self._open_ticker_details(ticker)

    async def _handle_keyboard_shortcut(self, event):
        key_name = getattr(event.key, "name", "")
        action = resolve_keyboard_shortcut(
            key_name,
            ctrl=bool(event.modifiers.ctrl),
            meta=bool(event.modifiers.meta),
            alt=bool(event.modifiers.alt),
            is_keydown=bool(event.action.keydown),
            blocked_by_ui=False,
        )
        if action is None:
            return
        blocked = bool(
            await ui.run_javascript(
                "Boolean(document.querySelector('.q-dialog') || "
                "document.activeElement?.closest("
                "'input, textarea, select, [contenteditable=\"true\"], .q-dialog'))"
            )
        )
        action = resolve_keyboard_shortcut(
            key_name,
            ctrl=bool(event.modifiers.ctrl),
            meta=bool(event.modifiers.meta),
            alt=bool(event.modifiers.alt),
            is_keydown=bool(event.action.keydown),
            blocked_by_ui=blocked,
        )
        if action is None:
            return
        if action == "tab_general":
            self._set_active_tab(TAB_GENERAL)
        elif action == "tab_details":
            self._set_active_tab(TAB_DETAILS)
        elif action == "tab_data":
            self._set_active_tab(TAB_DATA)
        elif action == "refresh":
            await self._handle_refresh()
        elif action == "new_transaction":
            self._set_active_tab(TAB_DATA)
            if self._new_tx_ticker_input is not None:
                self._new_tx_ticker_input.run_method("focus")
        elif action == "focus_search":
            if self._ticker_search_select is not None:
                self._ticker_search_select.run_method("focus")
                self._ticker_search_select.run_method("showPopup")

    async def _handle_ticker_selection(self, ticker):
        self.view_state.selected_ticker = ticker
        self._persist_view_state()
        portfolio = self.portfolio
        self.build_ticker_details_chart.refresh()
        self.build_transactions_table.refresh()
        await asyncio.to_thread(portfolio.refresh_ticker_history_ohlc, ticker)
        if portfolio is not self.portfolio or self.view_state.selected_ticker != ticker:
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
                if self.view_state.selected_ticker:
                    await asyncio.to_thread(
                        portfolio.refresh_ticker_history_ohlc,
                        self.view_state.selected_ticker,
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
        if self.view_state.active_portfolio_id is None:
            ui.notify("Najpierw załóż portfel.", color="orange")
            return
        safe_name = "".join(
            char if char.isalnum() or char in "-_" else "-"
            for char in (self.active_portfolio_name or "portfel")
        ).strip("-")
        try:
            if file_format == "csv":
                ui.download(
                    export_transactions_csv(self.view_state.active_portfolio_id),
                    filename=f"stockflow-{safe_name}.csv",
                    media_type="text/csv;charset=utf-8",
                )
            elif file_format == "json":
                ui.download(
                    export_transactions_json(self.view_state.active_portfolio_id),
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
        if self.view_state.active_portfolio_id is None:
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
                portfolio_id=self.view_state.active_portfolio_id,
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
            add_transactions_df(df, self.view_state.active_portfolio_id)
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
        ui.keyboard(
            on_key=self._handle_keyboard_shortcut,
            repeating=False,
            ignore=("input", "select", "textarea"),
        )
        ui.timer(0.1, self._start_market_refresh, once=True)
        self.build_app_header()

        if self.view_state.active_portfolio_id is None:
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
            ui.tab(TAB_GENERAL, label="Ogólne")
            ui.tab(TAB_DETAILS, label="Szczegóły")
            ui.tab(TAB_DATA, label="Dane i Ustawienia")
        self.tabs = tabs

        with ui.tab_panels(
            tabs,
            value=self.view_state.active_tab,
            on_change=lambda e: self._handle_tab_change(e.value),
        ).classes("w-full bg-transparent"):
            with ui.tab_panel(TAB_GENERAL):
                with ui.row().classes(
                    "w-full flex-col xl:flex-row xl:flex-nowrap gap-4 items-start"
                ):
                    with ui.element("div").classes("w-full xl:w-auto grow min-w-0"):
                        self.build_kpi_cards()
                        self.build_positions_table()
                    with ui.element("div").classes("w-full xl:w-96 shrink-0"):
                        self.build_pie_chart()
                with ui.row().classes(
                    "w-full items-center justify-between gap-3 flex-wrap mb-3"
                ):
                    self.build_chart_mode_controls()
                    self.build_main_chart_days_controls()
                self.build_main_chart()

            with ui.tab_panel(TAB_DETAILS):
                with ui.row().classes(
                    "w-full items-center justify-between gap-3 flex-wrap mb-3"
                ):
                    with ui.row().classes("items-center gap-3 flex-wrap"):
                        self.build_ticker_selection_controls()
                        self.build_ma_mode_controls()
                    self.build_details_chart_days_controls()
                self.build_ticker_details_chart()
                with ui.row().classes("w-full flex-wrap gap-4"):
                    self.build_best_worst_transactions()

            with ui.tab_panel(TAB_DATA):
                with ui.row().classes("w-full flex-wrap gap-4 items-start"):
                    self.build_insert_transaction_form()
                    self.build_csv_upload_form()
                    self.build_export_form()
                with card("w-full mt-4"):
                    section_title("Zarządzanie transakcjami", "text-lg font-bold mb-3")
                    self.build_transactions_table()


def main_page():
    init_db()
    dashboard = Dashboard()
    dashboard.build()


if __name__ in {"__main__", "__mp_main__"}:
    init_db()
    ui.run(
        root=main_page,
        title="StockFlow",
        port=8001,
        dark=True,
        reload=False,
        host="0.0.0.0",
        storage_secret=STORAGE_SECRET,
    )
