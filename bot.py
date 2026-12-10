import os
from datetime import datetime, timedelta
from alpaca.trading.client import TradingClient
from alpaca.trading.requests import (MarketOrderRequest, StopLossRequest,
                                     TakeProfitRequest, GetOrdersRequest)
from alpaca.trading.enums import (OrderSide, TimeInForce, OrderClass,
                                  QueryOrderStatus)
from alpaca.data.historical import StockHistoricalDataClient
from alpaca.data.requests import StockBarsRequest
from alpaca.data.timeframe import TimeFrame
from alpaca.data.enums import DataFeed

API_KEY = os.environ["ALPACA_KEY"]
SECRET = os.environ["ALPACA_SECRET"]
DRY_RUN = (os.environ.get("DRY_RUN") or "true").lower() == "true"  # defaults to safe mode

SYMBOLS = ["AAPL", "MSFT", "NVDA"]
POSITION_PCT = 0.05
STOP_LOSS_PCT = 0.05
TAKE_PROFIT_PCT = 0.15
MAX_POSITIONS = 3

trading = TradingClient(API_KEY, SECRET, paper=True)
data_client = StockHistoricalDataClient(API_KEY, SECRET)

def get_signal(symbol):
    req = StockBarsRequest(symbol_or_symbols=symbol, timeframe=TimeFrame.Day,
                           start=datetime.now() - timedelta(days=150),
                           feed=DataFeed.IEX)
    d = data_client.get_stock_bars(req).df.droplevel("symbol")
    fast = d["close"].rolling(20).mean().iloc[-1]
    slow = d["close"].rolling(50).mean().iloc[-1]
    return int(fast > slow), float(d["close"].iloc[-1])

def run_once():
    if not trading.get_clock().is_open:
        print("Market closed (weekend/holiday). Exiting.")
        return

    print("DRY_RUN =", DRY_RUN)
    equity = float(trading.get_account().equity)
    positions = {p.symbol: p for p in trading.get_all_positions()}
    open_orders = trading.get_orders(GetOrdersRequest(status=QueryOrderStatus.OPEN))
    pending = {o.symbol for o in open_orders}

    for sym in SYMBOLS:
        signal, price = get_signal(sym)
        held = sym in positions
        print(f"{sym}: price={price:.2f} signal={'BUY' if signal else 'OUT'} held={held}")

        if sym in pending:
            print("   -> order already pending, skipping")
            continue

        if signal == 1 and not held:
            if len(positions) >= MAX_POSITIONS:
                print("   -> max positions reached, skipping")
                continue
            qty = int((equity * POSITION_PCT) // price)
            if qty < 1:
                print("   -> position too small, skipping")
                continue
            print(f"   -> BUY {qty}")
            if not DRY_RUN:
                trading.submit_order(MarketOrderRequest(
                    symbol=sym, qty=qty, side=OrderSide.BUY,
                    time_in_force=TimeInForce.GTC,
                    order_class=OrderClass.BRACKET,
                    stop_loss=StopLossRequest(stop_price=round(price * (1 - STOP_LOSS_PCT), 2)),
                    take_profit=TakeProfitRequest(limit_price=round(price * (1 + TAKE_PROFIT_PCT), 2)),
                ))
        elif signal == 0 and held:
            print("   -> SELL")
            if not DRY_RUN:
                try:
                    trading.close_position(sym)
                except Exception as e:
                    print("   close failed:", e)
        else:
            print("   -> no action")

run_once()
