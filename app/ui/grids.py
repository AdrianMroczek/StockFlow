import pandas as pd
from constants import DEFAULT_CURRENCY
from nicegui import ui
from transaction_rules import SECURITY_OPERATION_TYPES
from ui.components import card, section_title
from ui.theme import (
    MONEY_FORMATTER,
    PNL_CLASS_RULES,
    SHARES_FORMATTER,
    SIGNED_MONEY_FORMATTER,
)

GRID_STATES_STORAGE_KEY = "grid_states"


def _to_grid_number(value):
    return None if pd.isna(value) else float(value)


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


def render_positions_grid(positions, on_row_click, on_attach_persistence):
    rows, pinned_bottom_rows = build_positions_grid_data(positions)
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
        grid.on("rowClicked", on_row_click)
        on_attach_persistence(grid, "positions")


def render_transactions_grid(
    transactions, on_double_click, on_edit, on_delete, on_attach_persistence
):
    rows = build_transactions_grid_rows(transactions)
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
    grid.on("rowDoubleClicked", on_double_click)
    on_attach_persistence(grid, "transactions")
    with ui.row().classes("w-full justify-end gap-2 mt-2"):
        ui.button("Edytuj", on_click=lambda: on_edit(grid)).props("outline")
        ui.button("Usuń", on_click=lambda: on_delete(grid), color="red").props(
            "outline"
        )


def render_ranking_cards(ranking):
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


def render_csv_preview_grid(valid_rows):
    preview_rows = [{**row, "id": idx} for idx, row in enumerate(valid_rows)]
    ui.aggrid(
        {
            "columnDefs": [
                {"headerName": "Data", "field": "date", "minWidth": 110},
                {"headerName": "Typ", "field": "type", "minWidth": 95},
                {
                    "headerName": "Ticker",
                    "field": "ticker",
                    "minWidth": 100,
                },
                {
                    "headerName": "Ilość",
                    "field": "shares",
                    "type": "rightAligned",
                    "minWidth": 90,
                    ":valueFormatter": SHARES_FORMATTER,
                },
                {
                    "headerName": "Cena",
                    "field": "price",
                    "type": "rightAligned",
                    "minWidth": 105,
                    ":valueFormatter": MONEY_FORMATTER,
                },
                {
                    "headerName": "Prowizja",
                    "field": "commission",
                    "type": "rightAligned",
                    "minWidth": 100,
                    ":valueFormatter": MONEY_FORMATTER,
                },
            ],
            "rowData": preview_rows,
        }
    ).classes("w-full").style("height: 240px")
