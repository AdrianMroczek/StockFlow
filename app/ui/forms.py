import io

import pandas as pd
from constants import DEFAULT_CURRENCY
from nicegui import ui
from transaction_rules import (
    BUY,
    CASH_OPERATION_TYPES,
    DIVIDEND,
    SECURITY_OPERATION_TYPES,
    SUPPORTED_OPERATION_TYPES,
    prepare_transactions,
    validate_no_oversell,
)
from ui.components import card, section_title
from ui.grids import render_csv_preview_grid
from ui.theme import (
    COMMISSION_PRECISION,
    MUTED_TEXT_CLASSES,
    NEGATIVE_CLASSES,
    PRICE_PRECISION,
    SHARES_PRECISION,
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


def _duplicate_key(date_value, ticker_value, shares_value, price_value):
    date_str = pd.Timestamp(date_value).strftime("%Y-%m-%d")
    ticker_str = str(ticker_value or "").strip().upper()
    shares_num = 0.0 if pd.isna(shares_value) else round(float(shares_value), 6)
    price_num = 0.0 if pd.isna(price_value) else round(float(price_value), 6)
    return (date_str, ticker_str, shares_num, price_num)


def find_duplicate_transactions(existing_df, candidate_df):
    if (
        existing_df is None
        or existing_df.empty
        or candidate_df is None
        or candidate_df.empty
    ):
        return []
    existing_keys = {
        _duplicate_key(row["date"], row["ticker"], row["shares"], row["price"])
        for row in existing_df.to_dict("records")
    }
    matches = []
    for idx, row in enumerate(candidate_df.to_dict("records")):
        key = _duplicate_key(row["date"], row["ticker"], row["shares"], row["price"])
        if key in existing_keys:
            matches.append({"index": idx, "data": row})
    return matches


def validate_transaction_form_fields(
    date_value,
    ticker_value,
    operation_type,
    shares_value,
    price_value,
    currency_value,
    commission_value,
):
    errors = {}
    op = str(operation_type or "").strip().upper()
    if op not in SUPPORTED_OPERATION_TYPES:
        errors["type"] = "Wybierz poprawny typ operacji."

    if not date_value:
        errors["date"] = "Podaj datę operacji."
    else:
        try:
            parsed_date = pd.Timestamp(date_value).normalize()
            if pd.isna(parsed_date):
                raise ValueError("invalid date")
            if parsed_date > pd.Timestamp.today().normalize():
                errors["date"] = "Data nie może być z przyszłości."
        except (TypeError, ValueError):
            errors["date"] = "Nieprawidłowy format daty (RRRR-MM-DD)."

    is_security = op in SECURITY_OPERATION_TYPES
    normalized_ticker = str(ticker_value or "").strip().upper()
    if is_security and (not normalized_ticker or normalized_ticker == DEFAULT_CURRENCY):
        errors["ticker"] = "Podaj symbol spółki inny niż PLN."

    if is_security:
        try:
            shares_num = float(shares_value)
            if shares_num <= 0:
                errors["shares"] = "Ilość musi być większa od zera."
        except (TypeError, ValueError):
            errors["shares"] = "Podaj poprawną liczbę akcji."

    try:
        price_num = float(price_value)
        if price_num < 0:
            errors["price"] = "Wartość nie może być ujemna."
    except (TypeError, ValueError):
        errors["price"] = (
            "Podaj poprawną cenę." if is_security else "Podaj poprawną kwotę."
        )

    if is_security and commission_value is not None and commission_value != "":
        try:
            if float(commission_value) < 0:
                errors["commission"] = "Prowizja nie może być ujemna."
        except (TypeError, ValueError):
            errors["commission"] = "Podaj poprawną prowizję."

    if not str(currency_value or "").strip():
        errors["currency"] = "Podaj walutę."

    return errors


CSV_COLUMN_MAPPING = {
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


def preview_csv_import(content_bytes, existing_df):
    if not content_bytes:
        return {
            "valid_rows": [],
            "prepared_df": pd.DataFrame(),
            "errors": [{"row": 0, "message": "Plik CSV jest pusty."}],
            "duplicates": [],
        }

    text = content_bytes.decode("utf-8-sig", errors="replace")
    first_line = text.splitlines()[0] if text.splitlines() else ""
    separator = ";" if first_line.count(";") > first_line.count(",") else ","
    try:
        raw_df = pd.read_csv(io.StringIO(text), sep=separator)
    except Exception as ex:  # noqa: BLE001
        return {
            "valid_rows": [],
            "prepared_df": pd.DataFrame(),
            "errors": [{"row": 0, "message": f"Nie udało się odczytać CSV: {ex}"}],
            "duplicates": [],
        }

    raw_df.columns = [str(c).lower().strip() for c in raw_df.columns]
    raw_df = raw_df.rename(columns=CSV_COLUMN_MAPPING)
    if "schema_version" in raw_df.columns:
        raw_df = raw_df.drop(columns=["schema_version"])
    required_defaults = {
        "currency": DEFAULT_CURRENCY,
        "commission": 0.0,
        "shares": 0.0,
        "price": 0.0,
    }
    for col, default_val in required_defaults.items():
        if col not in raw_df.columns:
            raw_df[col] = default_val

    if raw_df.empty:
        return {
            "valid_rows": [],
            "prepared_df": pd.DataFrame(),
            "errors": [{"row": 0, "message": "Brak wierszy danych w pliku CSV."}],
            "duplicates": [],
        }

    valid_frames = []
    errors = []
    duplicates = []
    existing_keys = (
        {
            _duplicate_key(row["date"], row["ticker"], row["shares"], row["price"])
            for row in existing_df.to_dict("records")
        }
        if existing_df is not None and not existing_df.empty
        else set()
    )

    for idx, row in raw_df.iterrows():
        csv_row_number = int(idx) + 2
        try:
            prepared_row = prepare_transactions(pd.DataFrame([row]))
        except Exception as ex:  # noqa: BLE001
            errors.append({"row": csv_row_number, "message": str(ex)})
            continue
        valid_frames.append(prepared_row)
        rec = prepared_row.iloc[0]
        key = _duplicate_key(rec["date"], rec["ticker"], rec["shares"], rec["price"])
        if key in existing_keys:
            duplicates.append(
                {
                    "row": csv_row_number,
                    "data": {
                        "date": pd.Timestamp(rec["date"]).strftime("%Y-%m-%d"),
                        "type": str(rec["type"]),
                        "ticker": str(rec["ticker"]),
                        "shares": float(rec["shares"]),
                        "price": float(rec["price"]),
                    },
                }
            )

    prepared_df = (
        pd.concat(valid_frames, ignore_index=True) if valid_frames else pd.DataFrame()
    )
    if not errors and not prepared_df.empty:
        try:
            combined = (
                pd.concat(
                    [
                        existing_df[list(prepared_df.columns)],
                        prepared_df,
                    ],
                    ignore_index=True,
                )
                if existing_df is not None and not existing_df.empty
                else prepared_df
            )
            validate_no_oversell(combined)
        except Exception as ex:  # noqa: BLE001
            errors.append({"row": 0, "message": str(ex)})

    valid_rows = []
    if not prepared_df.empty:
        for record in prepared_df.to_dict("records"):
            valid_rows.append(
                {
                    "date": pd.Timestamp(record["date"]).strftime("%Y-%m-%d"),
                    "type": str(record["type"]),
                    "ticker": str(record["ticker"]),
                    "shares": float(record["shares"]),
                    "price": float(record["price"]),
                    "currency": str(record["currency"]),
                    "commission": float(record["commission"]),
                }
            )
    return {
        "valid_rows": valid_rows,
        "prepared_df": prepared_df,
        "errors": errors,
        "duplicates": duplicates,
    }


def build_export_filename(portfolio_name, file_format, export_date=None):
    safe_name = "".join(
        char if char.isalnum() or char in "-_" else "-"
        for char in (portfolio_name or "portfel")
    ).strip("-")
    if not safe_name:
        safe_name = "portfel"
    date_str = (
        pd.Timestamp(export_date).strftime("%Y-%m-%d")
        if export_date is not None
        else pd.Timestamp.today().strftime("%Y-%m-%d")
    )
    return f"stockflow-{safe_name}-{date_str}.{file_format}"


def render_insert_transaction_form(ticker_options, on_submit):
    today_str = pd.Timestamp.today().strftime("%Y-%m-%d")
    ticker_input_ref = None
    with card("w-full lg:w-auto max-w-full"):
        section_title("Dodaj Transakcję")
        with ui.row().classes("w-auto gap-4 items-start flex-wrap"):
            with ui.column().classes("gap-1"):
                date_input = (
                    ui.date(value=today_str)
                    .props("outlined color=blue-grey-9")
                    .classes("bg-slate-800")
                )
                date_error = ui.label("").classes(f"text-xs {NEGATIVE_CLASSES}")
                date_error.set_visibility(False)
            with ui.column().classes("gap-3"):
                type_input = (
                    ui.select(
                        label="Typ",
                        value=BUY,
                        options=sorted(SUPPORTED_OPERATION_TYPES),
                    )
                    .props("outlined")
                    .classes("bg-slate-800 min-w-44")
                )
                ticker_container = ui.column().classes("gap-1")
                with ticker_container:
                    ticker_input = (
                        ui.select(
                            label="Ticker",
                            options=ticker_options,
                            value=None,
                            with_input=True,
                            new_value_mode="add-unique",
                            clearable=True,
                        )
                        .props("outlined")
                        .classes("bg-slate-800 min-w-44")
                    )
                    ticker_error = ui.label("").classes(f"text-xs {NEGATIVE_CLASSES}")
                    ticker_error.set_visibility(False)
                    ticker_input_ref = ticker_input
                shares_container = ui.column().classes("gap-1")
                with shares_container:
                    shares_input = (
                        ui.number(
                            label="Ilość",
                            precision=SHARES_PRECISION,
                            step=0.000001,
                        )
                        .props("outlined")
                        .classes("bg-slate-800 min-w-44")
                    )
                    shares_error = ui.label("").classes(f"text-xs {NEGATIVE_CLASSES}")
                    shares_error.set_visibility(False)
            with ui.column().classes("gap-3"):
                with ui.column().classes("gap-1"):
                    currency_input = ui.input(
                        label="Waluta", value=DEFAULT_CURRENCY
                    ).props("outlined")
                    currency_error = ui.label("").classes(f"text-xs {NEGATIVE_CLASSES}")
                    currency_error.set_visibility(False)
                with ui.column().classes("gap-1"):
                    price_input = ui.number(
                        label="Cena za jednostkę",
                        precision=PRICE_PRECISION,
                        step=0.0001,
                    ).props("outlined")
                    price_error = ui.label("").classes(f"text-xs {NEGATIVE_CLASSES}")
                    price_error.set_visibility(False)
                commission_container = ui.column().classes("gap-1")
                with commission_container:
                    commission_input = ui.number(
                        label="Prowizja",
                        precision=COMMISSION_PRECISION,
                        step=0.01,
                    ).props("outlined")
                    commission_error = ui.label("").classes(
                        f"text-xs {NEGATIVE_CLASSES}"
                    )
                    commission_error.set_visibility(False)
                error_labels = {
                    "date": date_error,
                    "ticker": ticker_error,
                    "shares": shares_error,
                    "price": price_error,
                    "currency": currency_error,
                    "commission": commission_error,
                }
                ui.button(
                    "Dodaj",
                    on_click=lambda: on_submit(
                        date_input.value,
                        ticker_input.value,
                        type_input.value,
                        shares_input.value,
                        price_input.value,
                        currency_input.value,
                        commission_input.value,
                        error_labels=error_labels,
                    ),
                    color="blue-grey-9",
                ).classes("text-white")

        def update_field_visibility():
            config = transaction_field_config(type_input.value)
            ticker_container.set_visibility(config["show_ticker"])
            shares_container.set_visibility(config["show_shares"])
            commission_container.set_visibility(config["show_commission"])
            price_input.label = config["price_label"]
            for label in error_labels.values():
                label.text = ""
                label.set_visibility(False)

        type_input.on_value_change(update_field_visibility)
        update_field_visibility()
    return ticker_input_ref


def render_csv_upload_form(portfolio_name, on_upload):
    with card("w-full sm:w-96 max-w-full mt-4"):
        section_title("Wgraj Transakcje z CSV")
        ui.label(f"Import do portfela: {portfolio_name}").classes(
            f"text-sm {MUTED_TEXT_CLASSES}"
        )
        ui.upload(on_upload=on_upload, auto_upload=True).classes("max-w-full").props(
            "color=blue-grey-9 text-white"
        )


def render_export_form(portfolio_name, on_export):
    with card("w-full sm:w-72 max-w-full mt-4"):
        section_title("Eksportuj transakcje")
        ui.label(f"Eksport portfela: {portfolio_name}").classes(
            f"text-sm {MUTED_TEXT_CLASSES}"
        )
        with ui.row().classes("gap-2"):
            ui.button("CSV", on_click=lambda: on_export("csv"), color="blue-grey-9")
            ui.button("JSON", on_click=lambda: on_export("json"), color="blue-grey-9")


def open_edit_transaction_dialog(transaction, on_save):
    with ui.dialog() as dialog, card("w-full sm:w-96 max-w-[calc(100vw-2rem)]"):
        section_title(f"Edytuj transakcję #{transaction['id']}", "text-lg font-bold")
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
                label="Ilość",
                value=transaction["shares"],
                precision=SHARES_PRECISION,
                step=0.000001,
            )
        currency_input = ui.input(label="Waluta", value=transaction["currency"])
        price_input = ui.number(
            label="Cena / kwota",
            value=transaction["price"],
            precision=PRICE_PRECISION,
            step=0.0001,
        )
        commission_container = ui.column()
        with commission_container:
            commission_input = ui.number(
                label="Prowizja",
                value=transaction["commission"],
                precision=COMMISSION_PRECISION,
                step=0.01,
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
                on_click=lambda: on_save(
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


def open_csv_preview_dialog(preview, target_portfolio_name, on_confirm):
    valid_rows = preview["valid_rows"]
    errors = preview["errors"]
    duplicates = preview["duplicates"]

    with ui.dialog() as dialog, card("w-full max-w-3xl"):
        section_title(f"Podgląd importu CSV → {target_portfolio_name}")
        ui.label(
            f"Do dodania: {len(valid_rows)} · Błędy: {len(errors)} · "
            f"Możliwe duplikaty: {len(duplicates)}"
        ).classes("text-sm")

        if errors:
            with card("w-full bg-red-950/60 border border-red-700 p-3"):
                ui.label("Import zablokowany — popraw błędne wiersze w pliku:").classes(
                    f"text-sm font-bold {NEGATIVE_CLASSES}"
                )
                for err in errors[:20]:
                    prefix = f"Wiersz {err['row']}: " if err["row"] > 0 else "Błąd: "
                    ui.label(f"{prefix}{err['message']}").classes("text-xs")

        if duplicates:
            with card("w-full bg-amber-950/50 border border-amber-700 p-3"):
                ui.label(
                    f"Wykryto {len(duplicates)} możliwych duplikatów względem "
                    f"portfela {target_portfolio_name}:"
                ).classes("text-sm font-bold text-amber-400")
                for dup in duplicates[:10]:
                    d = dup["data"]
                    ui.label(
                        f"Wiersz {dup['row']}: {d['date']} {d['type']} "
                        f"{d['ticker']} · {d['shares']:g} × {d['price']:g}"
                    ).classes("text-xs")

        if valid_rows:
            render_csv_preview_grid(valid_rows)

        with ui.row().classes("w-full justify-end gap-2 mt-2"):
            ui.button("Anuluj", on_click=dialog.close).props("outline")
            confirm_button = ui.button(
                "Importuj",
                on_click=lambda: on_confirm(dialog),
                color="primary",
            )
            if errors or not valid_rows:
                confirm_button.disable()
    dialog.open()
