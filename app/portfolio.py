from database import get_all_transactions
from transaction_rules import (
    BUY,
    DEPOSIT,
    SECURITY_OPERATION_TYPES,
    SELL,
    WITHDRAW,
    cash_change,
    share_change,
    validate_no_oversell,
)
import yfinance as yf
import pandas as pd
import requests


class Portfolio:
    def __init__(self, df_transactions):
        self.transactions = validate_no_oversell(df_transactions)
        security_transactions = self.transactions[
            self.transactions['type'].isin(SECURITY_OPERATION_TYPES)
        ]
        self.tickers = security_transactions['ticker'].unique().tolist()

        today = pd.Timestamp.today().normalize()
        first_transaction_date = (
            self.transactions['date'].min() if not self.transactions.empty else today
        )
        last_transaction_date = (
            self.transactions['date'].max() if not self.transactions.empty else today
        )
        self.start_date = first_transaction_date.strftime('%Y-%m-%d')
        self.history_index = pd.date_range(
            start=first_transaction_date,
            end=max(today, last_transaction_date),
        )
        self.prices = self._fetch_and_prepare_prices()

    def _fetch_and_prepare_prices(self):
        if not self.tickers:
            return pd.DataFrame(index=self.history_index)
        prices_dict = {}
        headers = {'User-Agent': 'Mozilla/5.0'}
        full_idx = self.history_index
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
        available_cash = pd.Series(0.0, index=self.history_index)
        for _, row in self.transactions.iterrows():
            t_date = pd.Timestamp(row['date']).normalize()
            if t_date in available_cash.index:
                available_cash.loc[t_date] += cash_change(row)
        return available_cash.cumsum()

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
        if self.transactions.empty:
            return pd.DataFrame(
                columns=['date', 'portfolio_value', 'invested_capital', 'profit', 'available_funds']
            )
        shares_history = pd.DataFrame(0.0, index=self.history_index, columns=self.tickers)
        security_transactions = self.transactions[
            self.transactions['type'].isin(SECURITY_OPERATION_TYPES)
        ]
        for _, row in security_transactions.iterrows():
            t_date = pd.Timestamp(row['date']).normalize()
            if t_date in shares_history.index:
                shares_history.loc[t_date, row['ticker']] += share_change(row)

        shares_history = shares_history.cumsum()
        prices = self.prices.reindex(index=self.history_index, columns=self.tickers)
        missing_prices = (shares_history.abs() > 1e-9) & (~prices.notna() | (prices <= 0))
        prices = prices.fillna(0.0)
        total_stock_value = (shares_history * prices).sum(axis=1)
        has_missing_prices = missing_prices.any(axis=1)

        capital_flows = pd.Series(0.0, index=self.history_index)
        for _, row in self.transactions.iterrows():
            if row['type'] == DEPOSIT:
                change = float(row['price'])
            elif row['type'] == WITHDRAW:
                change = -float(row['price'])
            else:
                continue
            c_date = pd.Timestamp(row['date']).normalize()
            if c_date in capital_flows.index:
                capital_flows.loc[c_date] += change
        invested_capital = capital_flows.cumsum()
        available_funds = self._get_free_cash_history()
        portfolio_value = total_stock_value + available_funds
        profit = portfolio_value - invested_capital
        portfolio_value.loc[has_missing_prices] = float('nan')
        profit.loc[has_missing_prices] = float('nan')

        return pd.DataFrame({
            'date': self.history_index,
            'portfolio_value': portfolio_value,
            'invested_capital': invested_capital,
            'profit': profit,
            'available_funds': available_funds
        }).reset_index(drop=True)

    def get_current_composition(self):
        latest_prices = self.prices.iloc[-1] if not self.prices.empty else pd.Series(dtype=float)
        current_shares = {}
        for ticker in self.tickers:
            ticker_transactions = self.transactions[
                (self.transactions['ticker'] == ticker)
                & self.transactions['type'].isin(SECURITY_OPERATION_TYPES)
            ]
            current_shares[ticker] = sum(share_change(row) for _, row in ticker_transactions.iterrows())

        composition = []
        has_unpriced_holding = False
        for ticker, shares in current_shares.items():
            if shares > 1e-9:
                price = float(latest_prices.get(ticker, 0.0))
                if pd.isna(price) or price <= 0:
                    has_unpriced_holding = True
                    continue
                composition.append({
                    'ticker': ticker,
                    'shares': shares,
                    'price': price,
                    'value': shares * price
                })

        if has_unpriced_holding:
            return pd.DataFrame(columns=['ticker', 'shares', 'price', 'value', 'percentage'])

        available_funds = float(self._get_free_cash_history().iloc[-1])
        if available_funds > 0:
            composition.append({
                'ticker': 'PLN',
                'shares': available_funds,
                'price': 1.0,
                'value': available_funds
            })

        comp_df = pd.DataFrame(composition)
        if comp_df.empty:
            return pd.DataFrame(columns=['ticker', 'shares', 'price', 'value', 'percentage'])
        total_val = comp_df['value'].sum()
        comp_df['percentage'] = (comp_df['value'] / total_val) * 100 if total_val else 0.0
        return comp_df


if __name__ == '__main__':
    df_transactions = get_all_transactions()
    portfolio = Portfolio(df_transactions)
    print("--- HISTORIA PORTFELA ---")
    print(portfolio.get_portfolio_history().tail())
    print("\n--- AKTUALNY SKŁAD ---")
    print(portfolio.get_current_composition())