import os, json, csv
from datetime import datetime
from zoneinfo import ZoneInfo
import yfinance as yf

# ---- Settings ----
SYMBOLS = ["RELIANCE.NS", "TCS.NS", "HDFCBANK.NS", "INFY.NS", "ICICIBANK.NS"]
START_CASH = 1_000_000      # virtual rupees
POSITION_PCT = 0.10         # each trade uses 10% of equity
STOP_LOSS_PCT = 0.05
TAKE_PROFIT_PCT = 0.15
MAX_POSITIONS = 5
COST_PCT = 0.001            # 0.1% per trade to mimic brokerage/taxes/slippage
FORCE = os.environ.get("FORCE", "").lower() == "true"

STATE = "india_portfolio.json"
TRADES = "india_trades.csv"
EQUITY = "india_equity.csv"
IST = ZoneInfo("Asia/Kolkata")
today = datetime.now(IST).date()

def load_state():
    if os.path.exists(STATE):
        with open(STATE) as f:
            return json.load(f)
    return {"cash": START_CASH, "positions": {}}

def save_state(s):
    with open(STATE, "w") as f:
        json.dump(s, f, indent=2)

def log_trade(sym, side, qty, price, reason):
    new = not os.path.exists(TRADES)
    with open(TRADES, "a", newline="") as f:
        w = csv.writer(f)
        if new:
            w.writerow(["date", "symbol", "side", "qty", "price", "reason"])
        w.writerow([today, sym, side, qty, round(price, 2), reason])

def log_equity(eq):
    new = not os.path.exists(EQUITY)
    with open(EQUITY, "a", newline="") as f:
        w = csv.writer(f)
        if new:
            w.writerow(["date", "equity"])
        w.writerow([today, round(eq, 2)])

def get_data(sym):
    d = yf.Ticker(sym).history(period="1y", interval="1d", auto_adjust=True)
    return d.dropna()

def main():
    state = load_state()
    cash, positions = state["cash"], state["positions"]

    data = {s: get_data(s) for s in SYMBOLS}
    for s, d in data.items():
        if len(d) < 60:
            print(f"{s}: not enough data, exiting"); return

    last_bar = data[SYMBOLS[0]].index[-1].date()
    if last_bar != today and not FORCE:
        print(f"No bar for {today} (weekend/holiday, last bar {last_bar}). Exiting.")
        return

    # 1) Check stops / targets on held positions
    for sym in list(positions):
        p = positions[sym]
        bar = data[sym].iloc[-1]
        exit_price, reason = None, None
        if bar["Low"] <= p["stop"]:
            exit_price, reason = p["stop"], "stop-loss"
        elif bar["High"] >= p["target"]:
            exit_price, reason = p["target"], "take-profit"
        if exit_price:
            cash += p["qty"] * exit_price * (1 - COST_PCT)
            log_trade(sym, "SELL", p["qty"], exit_price, reason)
            print(f"{sym}: SELL {p['qty']} @ {exit_price:.2f} ({reason})")
            del positions[sym]

    # 2) Mark-to-market equity
    equity = cash + sum(p["qty"] * data[s]["Close"].iloc[-1]
                        for s, p in positions.items())

    # 3) Strategy signals
    for sym in SYMBOLS:
        close = data[sym]["Close"]
        price = float(close.iloc[-1])
        signal = int(close.rolling(20).mean().iloc[-1] > close.rolling(50).mean().iloc[-1])
        held = sym in positions
        print(f"{sym}: price={price:.2f} signal={'BUY' if signal else 'OUT'} held={held}")

        if signal == 1 and not held:
            if len(positions) >= MAX_POSITIONS:
                print("   -> max positions reached"); continue
            qty = int((equity * POSITION_PCT) // price)
            cost = qty * price * (1 + COST_PCT)
            if qty < 1 or cost > cash:
                print("   -> not enough size/cash"); continue
            cash -= cost
            positions[sym] = {"qty": qty, "entry": price,
                              "stop": round(price * (1 - STOP_LOSS_PCT), 2),
                              "target": round(price * (1 + TAKE_PROFIT_PCT), 2)}
            log_trade(sym, "BUY", qty, price, "signal")
            print(f"   -> BUY {qty}")
        elif signal == 0 and held:
            p = positions.pop(sym)
            cash += p["qty"] * price * (1 - COST_PCT)
            log_trade(sym, "SELL", p["qty"], price, "signal off")
            print(f"   -> SELL {p['qty']}")
        else:
            print("   -> no action")

    equity = cash + sum(p["qty"] * data[s]["Close"].iloc[-1]
                        for s, p in positions.items())
    state["cash"], state["positions"] = cash, positions
    save_state(state)
    log_equity(equity)
    print(f"\nCash: {cash:,.0f} | Equity: {equity:,.0f} | "
          f"Return: {(equity / START_CASH - 1):.2%}")

main()
