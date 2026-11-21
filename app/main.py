from nicegui import ui
import plotly.graph_objects as go
from portfolio import Portfolio
from database import add_transactions, get_all_transactions, add_transactions_df, init_db
import pandas as pd


class Dashboard:
    def __init__(self):
        self._update_state(refresh_ui=False)
        self.selected_days = 30
        self.chart_mode = 'all'

    def _update_state(self, refresh_ui=True):
        self.portfolio = Portfolio(get_all_transactions())
        self.df_history = self.portfolio.get_portfolio_history()
        self.composition = self.portfolio.get_current_composition()
        self.latest = self.df_history.iloc[-1] if not self.df_history.empty else {
            'portfolio_value': 0.0,
            'invested_capital': 0.0,
            'profit': 0.0,
            'available_funds': 0.0
        }
        if self.portfolio.tickers and (not hasattr(self, 'selected_ticker') or self.selected_ticker is None or self.selected_ticker not in self.portfolio.tickers):
            self.selected_ticker = self.portfolio.tickers[0]
        elif not self.portfolio.tickers:
            self.selected_ticker = None
        if refresh_ui:
            self.build_kpi_cards.refresh()
            self.build_pie_chart.refresh()
            self.build_main_chart.refresh()
            self.build_ticker_selection_controls.refresh()
            self.build_ticker_details_chart.refresh()
            self.build_transactions_table.refresh()
            self.build_best_worst_transactions.refresh()

    ### ---Widgets methods--- ###

    @ui.refreshable
    def build_kpi_cards(self):
        with ui.row().classes('w-auto gap-4 mb-4'):
            with ui.card().classes('w-64 bg-slate-800 text-white'):
                ui.label('Wartość Portfela').classes('text-sm text-gray-400')
                ui.label(f"{self.latest['portfolio_value']:.2f} PLN").classes('text-2xl font-bold')

            with ui.card().classes('w-64 bg-slate-800 text-white'):
                ui.label('Zainwestowany Kapitał').classes('text-sm text-gray-400')
                ui.label(f"{self.latest['invested_capital']:.2f} PLN").classes('text-2xl font-bold')

            with ui.card().classes('w-64 bg-slate-800 text-white'):
                ui.label('Zysk / Strata').classes('text-sm text-gray-400')
                profit_percentage = (self.latest['profit'] / self.latest['invested_capital'] * 100) if self.latest['invested_capital'] != 0 else 0
                profit_loss_color = 'text-red-400' if self.latest['profit'] < 0 else 'text-green-400'
                ui.label(f"{self.latest['profit']:.2f} ({profit_percentage:.2f}%)").classes(
                    f'text-2xl font-bold {profit_loss_color}')

            with ui.card().classes('w-64 bg-slate-800 text-white'):
                ui.label('Dostępne Środki').classes('text-sm text-gray-400')
                ui.label(f"{self.latest['available_funds']:.2f} PLN").classes('text-2xl font-bold')

    @ui.refreshable
    def build_pie_chart(self):
        if self.composition.empty or self.composition['value'].sum() == 0:
            with ui.card().classes('w-96 h-96 bg-slate-800 text-white items-center justify-center'):
                ui.label('Brak danych w portfelu').classes('text-gray-400')
            return
        muted_colors = [
            '#60a5fa', '#34d399', '#fbbf24', '#f87171', '#a78bfa',
            '#f472b6', '#2dd4bf', '#818cf8', '#e879f9', '#fb923c',
            '#4ade80', '#94a3b8', '#a3e635', '#38bdf8', '#fb7185',
            '#c084fc', '#5eead4', '#fca5a5', '#d8b4fe', '#fde047',
            '#64748b', '#71717a'
        ]
        fig_pie = go.Figure(data=[go.Pie(
            labels=self.composition['ticker'],
            values=self.composition['value'],
            marker=dict(colors=muted_colors, line=dict(color='#1e293b', width=2))
        )])
        fig_pie.update_layout(margin=dict(t=0, b=0, l=0, r=0), template='plotly_dark')
        ui.plotly(fig_pie).classes('w-auto h-96')

    @ui.refreshable
    def build_main_chart(self):
        if self.df_history.empty:
            with ui.card().classes('w-full h-96 bg-slate-800 text-white items-center justify-center'):
                ui.label('Brak historii portfela').classes('text-gray-400')
            return
        max_date = self.df_history['date'].max()
        start_date = max_date - pd.Timedelta(days=self.selected_days)
        df_filtered = self.df_history[self.df_history['date'] >= start_date]
        fig = go.Figure()
        if self.chart_mode == 'all':
            min_yaxis = (df_filtered['portfolio_value'].min() * 0.4) if df_filtered['portfolio_value'].min() >= 0 else (
                        df_filtered['portfolio_value'].min() * 1.15)
            max_yaxis = (df_filtered['portfolio_value'].max() * 1.2) if df_filtered['portfolio_value'].max() >= \
                                                                        df_filtered['invested_capital'].max() else (
                        df_filtered['invested_capital'].max() * 1.15)
            fig.add_trace(go.Bar(
                x=df_filtered['date'],
                y=df_filtered['portfolio_value'],
                hovertemplate='%{y:.2f} PLN',
                name='Wartość',
                marker_color=['green' if p >= 0 else 'red' for p in df_filtered['profit']]
            ))
            fig.add_trace(go.Scatter(
                x=df_filtered['date'],
                y=df_filtered['invested_capital'],
                hovertemplate='%{y:.2f} PLN',
                mode='lines',
                name='Kapitał',
                marker_color='lightgray'
            ))
            fig.update_yaxes(range=[min_yaxis, max_yaxis], tickformat=".2f")
            fig.update_layout(margin=dict(t=10, b=10, l=5, r=5), barmode='stack', template='plotly_dark')
        elif self.chart_mode == 'profit':
            min_yaxis = 0 if df_filtered['profit'].min() >= 0 else (df_filtered['profit'].min() * 1.15)
            max_yaxis = (df_filtered['profit'].max() * 1.2)
            fig.add_trace(go.Bar(
                x=df_filtered['date'],
                y=df_filtered['profit'],
                hovertemplate='%{y:.2f} PLN',
                name='Zysk / Strata',
                marker_color=['green' if p >= 0 else 'red' for p in df_filtered['profit']]
            ))
            fig.add_trace(go.Scatter(
                x=df_filtered['date'],
                y=df_filtered['profit'],
                hovertemplate='%{y:.2f} PLN',
                mode='lines',
                name='Zysk / Strata',
                marker_color='lightgray'
            ))
            fig.update_yaxes(range=[min_yaxis, max_yaxis], tickformat=".2f")
            fig.update_layout(margin=dict(t=10, b=10, l=5, r=5), template='plotly_dark')
        ui.plotly(fig).classes('w-full h-96')

    @ui.refreshable
    def build_ticker_selection_controls(self):
        with ui.row().classes('w-auto gap-4 mb-4'):
            options = self.portfolio.tickers if self.portfolio.tickers else []
            ui.select(value=self.selected_ticker, options=options,
                      on_change=lambda e: self._handle_ticker_selection(e.value)).classes(
                'w-32 bg-slate-700 text-white')

    @ui.refreshable
    def build_ticker_details_chart(self):
        if self.selected_ticker is None or self.selected_ticker not in self.portfolio.tickers:
            with ui.card().classes('w-full h-96 bg-slate-800 text-white items-center justify-center'):
                ui.label('Wybierz spółkę, aby zobaczyć szczegóły').classes('text-gray-400')
            return
        df_ticker_details = self.portfolio.get_ticker_history_ohlc(self.selected_ticker)
        max_date = df_ticker_details.index.max()
        start_date = max_date - pd.Timedelta(days=self.selected_days)
        for window in [12, 50, 100, 200]:
            df_ticker_details[f'SMA{window}'] = df_ticker_details['Close'].rolling(window=window).mean()
        df_filtered = df_ticker_details[df_ticker_details.index >= start_date]
        fig = go.Figure()
        fig.add_trace(go.Candlestick(
            x=df_filtered.index,
            open=df_filtered['Open'],
            high=df_filtered['High'],
            low=df_filtered['Low'],
            close=df_filtered['Close'],
            name=self.selected_ticker
        ))
        for window, color in [(12, 'blue'), (50, 'yellow'), (100, 'white'), (200, 'orange')]:
            fig.add_trace(go.Scatter(
                x=df_filtered.index,
                y=df_filtered[f'SMA{window}'],
                mode='lines',
                name=f'SMA {window}',
                line=dict(width=2, color=color)
            ))
        fig.add_trace(go.Scatter(
            x=df_filtered.index,
            y=df_filtered['Close'],
            mode='lines',
            name='Close Price',
            line=dict(width=2, color='green')
        ))
        fig.update_layout(margin=dict(t=10, b=10, l=5, r=5), template='plotly_dark')
        ui.plotly(fig).classes('w-full h-96')

    @ui.refreshable
    def build_transactions_table(self):
        if self.selected_ticker is None or self.selected_ticker not in self.portfolio.tickers:
            return
        df_filtered = self.portfolio.transactions[
            self.portfolio.transactions['ticker'] == self.selected_ticker
        ].copy()
        df_filtered['value'] = df_filtered['price']
        security_operations = df_filtered['type'].isin(['BUY', 'SELL'])
        df_filtered.loc[security_operations, 'value'] = (
            df_filtered.loc[security_operations, 'shares']
            * df_filtered.loc[security_operations, 'price']
        )
        df_display = df_filtered[['date', 'type', 'ticker', 'shares', 'price', 'commission', 'value']]
        df_display = df_display.rename(
            columns={'date': 'Data', 'type': 'Typ', 'ticker': 'Ticker', 'shares': 'Ilość', 'price': 'Cena',
                     'commission': 'Prowizja', 'value': 'Wartość'})
        ui.table.from_pandas(df_display).classes('w-full bg-slate-800 text-white')

    @ui.refreshable
    def build_best_worst_transactions(self):
        ranking = self.portfolio.get_trades_profit_loss_ranking()
        if ranking.empty:
            ui.label('Brak zamkniętych transakcji.').classes('text-gray-400')
            return
        ranking['profit_loss'] = ranking['profit_loss'].round(2)
        ranking = ranking.rename(columns={'ticker': 'Ticker', 'profit_loss': 'Zysk / Strata'})
        best_three = ranking.head(3)
        worst_three = ranking.tail(3)
        with ui.row().classes('w-full gap-4'):
            with ui.card().classes('w-64 bg-slate-800 text-white'):
                ui.label('Najlepsze Transakcje').classes('text-lg font-bold mb-2')
                ui.table.from_pandas(best_three).classes('w-full bg-slate-800 text-green')
            with ui.card().classes('w-64 bg-slate-800 text-white'):
                ui.label('Najgorsze Transakcje').classes('text-lg font-bold mb-2')
                ui.table.from_pandas(worst_three).classes('w-full bg-slate-800 text-red')

    def build_insert_transaction_form(self):
        with ui.card().classes('w-auto bg-slate-800 text-white'):
            ui.label('Dodaj Transakcję').classes('text-lg font-bold mb-2')
            with ui.row().classes('w-auto gap-4'):
                with ui.column().classes('gap-4'):
                    date_input = ui.date().props('outlined color=blue-grey-9').classes('bg-slate-800')
                with ui.column().classes('gap-4'):
                    ticker_input = ui.input(label='Ticker').props('outlined').classes('bg-slate-800')
                    type_input = ui.select(label='Typ',
                                           options=['BUY', 'SELL', 'DIVIDEND', 'DEPOSIT', 'WITHDRAW']).props(
                        'outlined').classes('bg-slate-800')
                    shares_input = ui.number(label='Ilość', precision=2).props('outlined').classes('bg-slate-800')
                with ui.column().classes('gap-4'):
                    currency_input = ui.input(label='Waluta', value='PLN').props('outlined')
                    price_input = ui.number(label='Cena / kwota', precision=2).props('outlined')
                    commission_input = ui.number(label='Prowizja', precision=2).props('outlined')
                    ui.button('Dodaj', on_click=lambda: self._handle_insert_transaction(
                        date_input.value,
                        ticker_input.value,
                        type_input.value,
                        shares_input.value,
                        price_input.value,
                        currency_input.value,
                        commission_input.value
                    ), color='blue-grey-9').classes('text-white')

    def build_csv_upload_form(self):
        with ui.card().classes('w-96 bg-slate-800 text-white mt-4'):
            ui.label('Wgraj Transakcje z CSV').classes('text-lg font-bold mb-2')
            ui.upload(on_upload=self._handle_csv_upload, auto_upload=True).classes('max-w-full').props(
                'color=blue-grey-9 text-white')

    def build_main_chart_days_controls(self):
        with ui.row().classes('w-auto gap-4 mb-4'):
            ui.select(value=self.selected_days, options={30: '30d', 90: '90d', 180: '180d', 365: '1y', 9999: 'All'},
                      on_change=lambda e: self._handle_main_chart_days_selection(e.value)).classes(
                'w-32 bg-slate-700 text-white')

    def build_details_chart_days_controls(self):
        with ui.row().classes('w-auto gap-4 mb-4'):
            ui.select(value=self.selected_days,
                      options={30: '30d', 90: '90d', 180: '180d', 365: '1y', 1095: '3y', 1826: '5y'},
                      on_change=lambda e: self._handle_details_chart_days_selection(e.value)).classes(
                'w-32 bg-slate-700 text-white')

    def build_chart_mode_controls(self):
        with ui.row().classes('w-auto gap-4 mb-4'):
            ui.select(value=self.chart_mode, options={'all': 'Całość', 'profit': 'Zysk / Strata'},
                      on_change=lambda e: self._handle_chart_mode_selection(e.value)).classes(
                'w-32 bg-slate-700 text-white')

    def build_refresh_button(self):
        with ui.row().classes('w-auto gap-4 mb-4'):
            ui.button('Odśwież', on_click=self._handle_refresh, color='blue-grey-9').classes('text-white')

    ### ---Helper methods--- ###

    def _handle_main_chart_days_selection(self, days):
        self.selected_days = days
        self.build_main_chart.refresh()

    def _handle_details_chart_days_selection(self, days):
        self.selected_days = days
        self.build_ticker_details_chart.refresh()

    def _handle_chart_mode_selection(self, mode):
        self.chart_mode = mode
        self.build_main_chart.refresh()

    def _handle_ticker_selection(self, ticker):
        self.selected_ticker = ticker
        self.build_ticker_details_chart.refresh()
        self.build_transactions_table.refresh()

    def _handle_insert_transaction(self, date_input, ticker_input, type_input, shares_input, price_input,
                                   currency_input, commission_input):
        try:
            add_transactions(date_input, ticker_input, type_input, shares_input, price_input, currency_input,
                             commission_input)
        except Exception as ex:
            ui.notify(f'Nie dodano transakcji: {ex}', color='red', duration=10.0)
            return
        try:
            self._update_state()
        except Exception as ex:
            ui.notify(
                f'Transakcja została dodana, ale nie udało się odświeżyć panelu: {ex}',
                color='red',
                duration=10.0,
            )
            return
        ui.notify('Transakcja została pomyślnie dodana!', color='green')

    def _handle_refresh(self):
        self._update_state()
        ui.notify('Dane portfela zostały odświeżone!', color='green')

    async def _handle_csv_upload(self, e):
        import io
        import inspect
        try:
            if hasattr(e, 'file'):
                res = e.file.read()
            elif hasattr(e, 'content'):
                res = e.content.read()
            else:
                raise AttributeError("Brak atrybutu pliku w obiekcie zdarzenia.")
            if inspect.isawaitable(res):
                content_bytes = await res
            else:
                content_bytes = res
            try:
                df = pd.read_csv(io.BytesIO(content_bytes), sep=None, engine='python')
            except Exception:
                df = pd.read_csv(io.BytesIO(content_bytes), sep=';')
            df.columns = [str(c).lower().strip() for c in df.columns]
            column_mapping = {
                'time': 'date', 'data': 'date',
                'symbol': 'ticker', 'akcja': 'ticker',
                'shares': 'shares', 'ilosc': 'shares', 'ilość': 'shares',
                'price': 'price', 'cena': 'price',
                'commission': 'commission', 'prowizja': 'commission',
                'currency': 'currency', 'waluta': 'currency'
            }
            df = df.rename(columns=column_mapping)
            required_defaults = {
                'currency': 'PLN',
                'commission': 0.0,
                'shares': 0.0,
                'price': 0.0
            }
            for col, default_val in required_defaults.items():
                if col not in df.columns:
                    df[col] = default_val
            if 'date' in df.columns:
                df['date'] = pd.to_datetime(df['date']).dt.strftime('%Y-%m-%d')
            add_transactions_df(df)
        except Exception as ex:
            ui.notify(f'Błąd podczas wczytywania pliku: {ex}', color='red', duration=10.0)
            return
        try:
            self._update_state()
        except Exception as ex:
            ui.notify(
                f'Transakcje zostały dodane, ale nie udało się odświeżyć panelu: {ex}',
                color='red',
                duration=10.0,
            )
            return
        ui.notify(f'Pomyślnie załadowano {len(df)} transakcji!', color='green')

    ### ---Build UI--- ###

    def build(self):
        ui.add_head_html('<style>.q-field__native { justify-content: center; }</style>')

        with ui.tabs().classes('w-full') as tabs:
            tab_general = ui.tab('Ogólne')
            tab_details = ui.tab('Szczegóły')
            tab_data_settings = ui.tab('Dane i Ustawienia')

        with ui.tab_panels(tabs, value=tab_general).classes('w-full bg-transparent'):
            with ui.tab_panel(tab_general):
                with ui.row().classes('w-full justify-between flex-nowrap'):
                    self.build_kpi_cards()
                    self.build_pie_chart()
                with ui.row().classes('w-full justify-between flex-nowrap'):
                    with ui.column().classes('gap-2'):
                        self.build_main_chart_days_controls()
                        self.build_chart_mode_controls()
                    with ui.element('div').classes('grow'):
                        self.build_main_chart()

            with ui.tab_panel(tab_details):
                with ui.row().classes('w-full justify-between flex-nowrap'):
                    with ui.column().classes('gap-2'):
                        self.build_ticker_selection_controls()
                        self.build_details_chart_days_controls()
                    with ui.element('div').classes('grow'):
                        self.build_ticker_details_chart()
                with ui.row().classes('w-full justify-between flex-nowrap'):
                    self.build_transactions_table()
                with ui.row().classes('w-full justify-between flex-nowrap'):
                    self.build_best_worst_transactions()

            with ui.tab_panel(tab_data_settings):
                with ui.row().classes('w-full flex-nowrap'):
                    self.build_insert_transaction_form()
                    self.build_csv_upload_form()
                    self.build_refresh_button()

if __name__ in {"__main__", "__mp_main__"}:
    init_db()
    dashboard = Dashboard()
    dashboard.build()
    ui.run(title='StockFlow', port=8001, dark=True, reload=False, host='0.0.0.0')