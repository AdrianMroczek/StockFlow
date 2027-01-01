import pandas as pd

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
SHARES_PRECISION = 6
PRICE_PRECISION = 4
COMMISSION_PRECISION = 2
SHARES_FORMATTER = (
    "(params) => params.value == null ? '' : "
    "Number(params.value).toLocaleString('pl-PL', "
    "{ minimumFractionDigits: 0, maximumFractionDigits: 6 })"
)
PNL_CLASS_RULES = {
    POSITIVE_CLASSES: "x != null && Number(x) >= 0.005",
    NEGATIVE_CLASSES: "x != null && Number(x) <= -0.005",
}


def format_money(value):
    return "Niedostępne" if pd.isna(value) else f"{float(value):.2f} PLN"


def format_money_pl(value):
    if value is None or pd.isna(value):
        return "—"
    return f"{float(value):,.2f}".replace(",", " ").replace(".", ",") + " PLN"


def format_signed_delta(value, pct):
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
