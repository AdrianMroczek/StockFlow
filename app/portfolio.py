from database import get_all_transactions
import yfinance as yf
import pandas as pd
import requests


class Portfolio:
    def __init__(self, df_transactions):
        self.transactions = df_transactions if df_transactions is not None else pd.DataFrame()
        if not self.transactions.empty and 'ticker' in self.transactions.columns:
            self.tickers = [t for t in
                            self.transactions[self.transactions['ticker'] != 'PLN']['ticker'].unique().tolist() if
                            pd.notna(t)]
        else:
            self.tickers = []
        if not self.transactions.empty and 'date' in self.transactions.columns and pd.notna(
                self.transactions['date'].min()):
            self.start_date = pd.to_datetime(self.transactions['date'].min()).strftime('%Y-%m-%d')
        else:
            self.start_date = pd.Timestamp.today().strftime('%Y-%m-%d')
        self.prices = self._fetch_and_prepare_prices()

    def _fetch_and_prepare_prices(self):
        if not self.tickers:
            return pd.DataFrame()
        prices_dict = {}
        headers = {'User-Agent': 'Mozilla/5.0'}
        full_idx = pd.date_range(start=self.start_date, end=pd.Timestamp.today().normalize())
        for ticker in self.tickers:
            try:
                data = yf.download(ticker, start=self.start_date, progress=False)['Close']
                if not data.empty:
                    if isinstance(data, pd.DataFrame):
                        data = data.iloc[:, 0]
                    data.index = data.index.tz_localize(None)
                    url = f"https://query1.finance.yahoo.com/v8/finance/chart/{ticker}"
                    response = requests.get(url, headers=headers)
                    if response.status_code == 200:
                        data_json = response.json()
                        current_price = float(data_json['chart']['result'][0]['meta']['regularMarketPrice'])
                        today = pd.Timestamp.today().normalize()
                        data.loc[today] = current_price

                    prices_dict[ticker] = data
            except Exception:
                pass
        prices = pd.DataFrame(prices_dict)
        if prices.empty:
            return pd.DataFrame(index=full_idx)
        prices = prices.reindex(full_idx)
        prices = prices.ffill().bfill()
        return prices

    def _get_free_cash_history(self):
        if self.prices.empty:
            return pd.Series(dtype=float, index=self.prices.index)
        available_cash = pd.Series(0.0, index=self.prices.index)
        for _, row in self.transactions.iterrows():
            t_date = pd.to_datetime(row['date'])
            if row['ticker'] == 'PLN':
                change = row['price'] if row['type'] in ['DEPOSIT', 'DIVIDEND'] else -row['price']
            else:
                transaction_value = row['shares'] * row['price']
                change = -(transaction_value + row['commission']) if row['type'] == 'BUY' else (
                            transaction_value - row['commission'])
            if t_date in available_cash.index:
                available_cash.loc[t_date] += change

        available_funds = available_cash.cumsum()
        return available_funds

    def _get_sold_tickers(self):
        if self.transactions.empty:
            return []
        sold_tickers = self.transactions[self.transactions['type'] == 'SELL']['ticker'].unique().tolist()
        return sold_tickers

    def _get_average_buy_price(self, ticker):
        buys = self.transactions[(self.transactions['ticker'] == ticker) & (self.transactions['type'] == 'BUY')]
        if not buys.empty:
            total_cost = (buys['shares'] * buys['price']).sum() + buys['commission'].sum()
            total_shares = buys['shares'].sum()
            return total_cost / total_shares if total_shares > 0 else 0.0
        return 0.0

    def _get_profit_loss(self, ticker):
        if ticker not in self.tickers:
            raise ValueError(f"Ticker '{ticker}' not found in the portfolio.")
        avg_buy_price = self._get_average_buy_price(ticker)
        sells = self.transactions[(self.transactions['ticker'] == ticker) & (self.transactions['type'] == 'SELL')]
        net_profit_loss = 0
        for _, sell_row in sells.iterrows():
            sell_value = sell_row['shares'] * sell_row['price'] - sell_row['commission']
            sold_shares = sell_row['shares']
            net_profit_loss += sell_value - (sold_shares * avg_buy_price)
        return net_profit_loss

    def get_trades_profit_loss_ranking(self):
        closed_trades = self._get_sold_tickers()
        if not closed_trades:
            return pd.DataFrame(columns=['ticker', 'profit_loss'])
        trades_profit_loss = []
        for ticker in closed_trades:
            profit_loss = self._get_profit_loss(ticker)
            trades_profit_loss.append({'ticker': ticker, 'profit_loss': profit_loss})
        trades_profit_loss_df = pd.DataFrame(trades_profit_loss)
        trades_profit_loss_df = trades_profit_loss_df.sort_values(by='profit_loss', ascending=False).reset_index(
            drop=True)
        return trades_profit_loss_df

    def get_ticker_history_ohlc(self, ticker):
        if ticker not in self.tickers:
            raise ValueError(f"Ticker '{ticker}' not found in the portfolio.")
        ohlc_data = yf.download(ticker, period="5y", progress=False)
        if isinstance(ohlc_data.columns, pd.MultiIndex):
            ohlc_data = ohlc_data.xs(ticker, axis=1, level=1)
        ohlc_data.index = ohlc_data.index.tz_localize(None)
        ohlc_data['Close'] = ohlc_data['Close'].ffill().bfill()
        for col in ['Open', 'High', 'Low']:
            ohlc_data[col] = ohlc_data[col].fillna(ohlc_data['Close'])

        return ohlc_data

    def get_portfolio_history(self):
        if self.prices.empty:
            return pd.DataFrame(columns=['date', 'portfolio_value', 'invested_capital', 'profit', 'available_funds'])
        shares_history = pd.DataFrame(0.0, index=self.prices.index, columns=self.tickers)

        for _, row in self.transactions[self.transactions['ticker'] != 'PLN'].iterrows():
            t_date = pd.to_datetime(row['date'])
            t_ticker = row['ticker']
            change = row['shares'] if row['type'] == 'BUY' else -row['shares']

            if t_date in shares_history.index:
                shares_history.loc[t_date, t_ticker] += change

        shares_history = shares_history.cumsum()
        portfolio_values_per_stock = shares_history * self.prices
        total_stock_value = portfolio_values_per_stock.sum(axis=1)

        cash_df = pd.Series(0.0, index=self.prices.index)
        for _, row in self.transactions[self.transactions['ticker'] == 'PLN'].iterrows():
            c_date = pd.to_datetime(row['date'])
            if row['type'] == 'DEPOSIT':
                change = row['price']
            elif row['type'] == 'WITHDRAW':
                change = -row['price']
            else:
                change = 0.0
            if c_date in cash_df.index:
                cash_df.loc[c_date] += change

        invested_capital = cash_df.cumsum()

        available_funds = self._get_free_cash_history()

        result_df = pd.DataFrame({
            'date': self.prices.index,
            'portfolio_value': total_stock_value + available_funds,
            'invested_capital': invested_capital,
            'profit': total_stock_value + available_funds - invested_capital,
            'available_funds': available_funds
        }).reset_index(drop=True)

        return result_df

    def get_current_composition(self):
        if self.prices.empty or not self.tickers:
            return pd.DataFrame(columns=['ticker', 'shares', 'price', 'value', 'percentage'])
        latest_prices = self.prices.iloc[-1]

        current_shares = {}
        for ticker in self.tickers:
            buys = self.transactions[(self.transactions['ticker'] == ticker) & (self.transactions['type'] == 'BUY')][
                'shares'].sum()
            sells = self.transactions[(self.transactions['ticker'] == ticker) & (self.transactions['type'] == 'SELL')][
                'shares'].sum()
            current_shares[ticker] = buys - sells

        composition = []
        for ticker, shares in current_shares.items():
            if shares > 0:
                price = latest_prices.get(ticker, 0.0)
                if pd.isna(price):
                    price = 0.0
                val = shares * price
                composition.append({
                    'ticker': ticker,
                    'shares': shares,
                    'price': price,
                    'value': val
                })

        comp_df = pd.DataFrame(composition)
        if comp_df.empty:
            return pd.DataFrame(columns=['ticker', 'shares', 'price', 'value', 'percentage'])
        total_val = comp_df['value'].sum()
        comp_df['percentage'] = (comp_df['value'] / total_val) * 100

        return comp_df


if __name__ == '__main__':
    df_transactions = get_all_transactions()
    portfolio = Portfolio(df_transactions)
    print("--- HISTORIA PORTFELA ---")
    print(portfolio.get_portfolio_history().tail())
    print("\n--- AKTUALNY SKŁAD ---")
    print(portfolio.get_current_composition())