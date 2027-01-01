import asyncio
import inspect
import os
from dataclasses import asdict, dataclass

import pandas as pd
from charts import PORTFOLIO_CHART_MODES
from constants import (
    DEFAULT_CHART_DAYS,
    DEFAULT_CURRENCY,
    MARKET_DATA_PROVIDER,
    MARKET_NOTICE_DURATION_SECONDS,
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
    list_portfolios,
    rename_portfolio,
    restore_deleted_transaction,
    update_transaction,
)
from nicegui import app, ui
from portfolio import (
    Portfolio,
    get_available_return_years,
)
from transaction_rules import SECURITY_OPERATION_TYPES
from ui.charts import (
    CHART_RANGE_OPTIONS,
    extract_clickable_donut_ticker,
    render_composition_donut,
    render_main_chart,
    render_ticker_details_chart,
)
from ui.components import card, render_kpi_cards, section_title
from ui.forms import (
    build_export_filename,
    find_duplicate_transactions,
    normalize_transaction_form_values,
    open_csv_preview_dialog,
    open_edit_transaction_dialog,
    preview_csv_import,
    render_csv_upload_form,
    render_export_form,
    render_insert_transaction_form,
    validate_transaction_form_fields,
)
from ui.grids import (
    extract_clickable_position_ticker,
    load_grid_state,
    render_positions_grid,
    render_ranking_cards,
    render_transactions_grid,
    save_grid_state,
)
from ui.theme import (
    MUTED_TEXT_CLASSES,
    SELECT_CLASSES,
    format_money,
    format_money_pl,
    format_signed_delta,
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
            self.build_insert_transaction_form.refresh()
            self.build_csv_upload_form.refresh()
            self.build_export_form.refresh()

    _format_money = staticmethod(format_money)
    _format_money_pl = staticmethod(format_money_pl)
    _format_signed_delta = staticmethod(format_signed_delta)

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
    @ui.refreshable
    def build_kpi_cards(self):
        render_kpi_cards(
            self.latest,
            self.df_history,
            self.positions,
            self.transactions,
            self.view_state.selected_return_year,
            self._handle_return_year_change,
        )

    @ui.refreshable
    @ui.refreshable
    def build_positions_table(self):
        render_positions_grid(
            self.positions,
            on_row_click=self._handle_position_click,
            on_attach_persistence=self._attach_grid_persistence,
        )

    @ui.refreshable
    @ui.refreshable
    def build_pie_chart(self):
        render_composition_donut(
            self.composition,
            on_click=self._handle_donut_click,
            has_open_holdings=self.portfolio.has_open_holdings,
        )

    @ui.refreshable
    @ui.refreshable
    def build_main_chart(self):
        render_main_chart(
            self.df_history,
            self.view_state.main_days,
            self.view_state.chart_mode,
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
    @ui.refreshable
    def build_ticker_details_chart(self):
        render_ticker_details_chart(
            self.portfolio,
            self.view_state.selected_ticker,
            self.view_state.details_days,
            self.view_state.ma_mode,
        )

    @ui.refreshable
    @ui.refreshable
    def build_transactions_table(self):
        render_transactions_grid(
            self.transactions,
            on_double_click=lambda e: self._open_edit_transaction_dialog_for_row(
                e.args.get("data") if isinstance(e.args, dict) else None
            ),
            on_edit=self._open_edit_transaction_dialog,
            on_delete=self._open_delete_transaction_dialog,
            on_attach_persistence=self._attach_grid_persistence,
        )

    @ui.refreshable
    @ui.refreshable
    def build_best_worst_transactions(self):
        render_ranking_cards(self.portfolio.get_trades_profit_loss_ranking())

    @ui.refreshable
    def build_insert_transaction_form(self):
        ticker_options = get_searchable_tickers(
            self.portfolio.tickers, self.transactions
        )
        self._new_tx_ticker_input = render_insert_transaction_form(
            ticker_options,
            on_submit=self._handle_insert_transaction,
        )

    @ui.refreshable
    def build_csv_upload_form(self):
        render_csv_upload_form(self.active_portfolio_name, self._handle_csv_upload)

    @ui.refreshable
    def build_export_form(self):
        render_export_form(
            self.active_portfolio_name, self._download_transaction_export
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
        filename = build_export_filename(self.active_portfolio_name, file_format)
        try:
            if file_format == "csv":
                ui.download(
                    export_transactions_csv(self.view_state.active_portfolio_id),
                    filename=filename,
                    media_type="text/csv;charset=utf-8",
                )
            elif file_format == "json":
                ui.download(
                    export_transactions_json(self.view_state.active_portfolio_id),
                    filename=filename,
                    media_type="application/json;charset=utf-8",
                )
            else:
                raise ValueError(f"Nieobsługiwany format eksportu: {file_format}")
        except Exception as ex:
            ui.notify(
                f"Nie udało się wyeksportować danych: {ex}", color="red", duration=10.0
            )

    def _commit_insert_transaction(
        self,
        date_input,
        ticker_input,
        type_input,
        shares_input,
        price_input,
        currency_input,
        commission_input,
    ):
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

    def _handle_insert_transaction(
        self,
        date_input,
        ticker_input,
        type_input,
        shares_input,
        price_input,
        currency_input,
        commission_input,
        error_labels=None,
    ):
        if self.view_state.active_portfolio_id is None:
            ui.notify("Najpierw załóż portfel.", color="orange")
            return

        errors = validate_transaction_form_fields(
            date_input,
            ticker_input,
            type_input,
            shares_input,
            price_input,
            currency_input,
            commission_input,
        )
        if error_labels is not None:
            for field, label in error_labels.items():
                message = errors.get(field, "")
                label.text = message
                label.set_visibility(bool(message))
        if errors:
            return

        ticker_norm, shares_norm, commission_norm = normalize_transaction_form_values(
            type_input, ticker_input, shares_input, commission_input
        )
        candidate = pd.DataFrame(
            [
                {
                    "date": date_input,
                    "ticker": ticker_norm,
                    "type": type_input,
                    "shares": shares_norm if shares_norm is not None else 0.0,
                    "price": price_input if price_input is not None else 0.0,
                    "currency": currency_input,
                    "commission": (
                        commission_norm if commission_norm is not None else 0.0
                    ),
                }
            ]
        )
        duplicates = find_duplicate_transactions(self.transactions, candidate)
        if duplicates:
            with ui.dialog() as dialog, card("w-full sm:w-96 max-w-[calc(100vw-2rem)]"):
                section_title("Możliwa duplikacja")
                ui.label(
                    f"W portfelu {self.active_portfolio_name} istnieje już transakcja "
                    f"z datą {date_input}, tickerem {ticker_norm}, ilością "
                    f"{shares_norm:g} i ceną {float(price_input):g}."
                ).classes("text-amber-400")

                def confirm_insert():
                    dialog.close()
                    self._commit_insert_transaction(
                        date_input,
                        ticker_norm,
                        type_input,
                        shares_norm,
                        price_input,
                        currency_input,
                        commission_norm,
                    )

                with ui.row().classes("justify-end gap-2 mt-2"):
                    ui.button("Anuluj", on_click=dialog.close).props("outline")
                    ui.button("Zapisz mimo to", on_click=confirm_insert)
            dialog.open()
            return

        self._commit_insert_transaction(
            date_input,
            ticker_norm,
            type_input,
            shares_norm,
            price_input,
            currency_input,
            commission_norm,
        )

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
        open_edit_transaction_dialog(transaction, on_save=self._save_transaction_edit)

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

    def _show_undo_delete_toast(self, deleted_transaction_id):
        toast = ui.element("div").classes(
            "fixed bottom-6 left-1/2 -translate-x-1/2 z-50 "
            "bg-slate-900 border border-slate-600 text-white "
            "rounded-lg px-4 py-3 shadow-xl flex items-center gap-4"
        )
        timer = ui.timer(10.0, toast.delete, once=True)

        def dismiss():
            timer.cancel()
            toast.delete()

        def undo():
            dismiss()
            try:
                restore_deleted_transaction(transaction_id=deleted_transaction_id)
                self._update_state()
                self._start_market_refresh()
                ui.notify("Transakcja została przywrócona.", color="green")
            except Exception as ex:  # noqa: BLE001
                ui.notify(
                    f"Nie udało się przywrócić transakcji: {ex}",
                    color="red",
                    duration=10.0,
                )

        with toast:
            ui.label(f"Usunięto transakcję #{deleted_transaction_id}.").classes(
                "text-sm"
            )
            ui.button("Cofnij", on_click=undo, color="primary").props("dense")
            ui.button("Zamknij", on_click=dismiss).props("flat dense size=sm")

    def _remove_transaction(self, dialog, transaction_id):
        try:
            delete_transaction(transaction_id)
            dialog.close()
            self._update_state()
            self._start_market_refresh()
            self._show_undo_delete_toast(int(transaction_id))
        except Exception as ex:
            ui.notify(f"Nie usunięto transakcji: {ex}", color="red", duration=10.0)

    def _open_csv_preview_dialog(self, preview):
        target_portfolio_id = self.view_state.active_portfolio_id
        target_portfolio_name = self.active_portfolio_name
        errors = preview["errors"]
        prepared_df = preview["prepared_df"]

        def confirm_import(dialog):
            if errors or prepared_df.empty:
                return
            try:
                add_transactions_df(prepared_df, target_portfolio_id)
            except Exception as ex:  # noqa: BLE001
                ui.notify(f"Nie zapisano importu: {ex}", color="red", duration=10.0)
                return
            dialog.close()
            self._update_state()
            self._start_market_refresh()
            ui.notify(
                f"Zaimportowano {len(prepared_df)} transakcji do portfela "
                f"{target_portfolio_name}!",
                color="green",
            )

        open_csv_preview_dialog(
            preview, target_portfolio_name, on_confirm=confirm_import
        )

    async def _handle_csv_upload(self, e):
        if self.view_state.active_portfolio_id is None:
            ui.notify("Najpierw załóż portfel.", color="orange")
            return
        try:
            if hasattr(e, "file"):
                res = e.file.read()
            elif hasattr(e, "content"):
                res = e.content.read()
            else:
                raise AttributeError("Brak atrybutu pliku w obiekcie zdarzenia.")
            content_bytes = await res if inspect.isawaitable(res) else res
            preview = preview_csv_import(content_bytes, self.transactions)
        except Exception as ex:
            ui.notify(
                f"Błąd podczas wczytywania pliku: {ex}", color="red", duration=10.0
            )
            return
        self._open_csv_preview_dialog(preview)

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
