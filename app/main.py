from database import init_db
from nicegui import ui
from ui.dashboard import STORAGE_SECRET, Dashboard


def main_page():
    init_db()
    dashboard = Dashboard()
    dashboard.build()


if __name__ in {"__main__", "__mp_main__"}:
    init_db()
    ui.run(
        root=main_page,
        title="StockFlow",
        port=8005,
        dark=True,
        reload=False,
        host="0.0.0.0",
        storage_secret=STORAGE_SECRET,
    )
