import os, json, csv
from datetime import datetime, date
from zoneinfo import ZoneInfo
import yfinance as yf

# ---- Settings (unchanged from version 2) ----
SYMBOLS = ["RELIANCE.NS", "TCS.NS", "HDFCBANK.NS", "INFY.NS", "ICICIBANK.NS"]
START_CASH = 1_000_000
POSITION_PCT = 0.05
STOP_LOSS_PCT = 0.05
TAKE_PROFIT_PCT = 0.15
MAX_POSITIONS = 3
COST_PCT = 0.001
MIN_GAP = 0.01
COOLDOWN_DAYS = 7
FORCE = os.environ.get("FORCE", "").lower() == "true"

STATE = "india_portfolio.json"
TRADES = "india_trades.csv"
EQUITY = "india_equity.csv"
JOURNAL = "india_journal.csv"
JOURNAL_COLS = ["entry_date", "exit_date", "symbol", "qty", "entry_price", "exit_price",
                "net_return_pct", "pnl_rs", "days_held", "exit_reason",
                "nifty_above_200d", "nifty_dist_pct", "ma_gap_pct",
                "vol20_pct", "rsi14", "ret20_pct"]
IST = ZoneInfo("Asia/Kolkata")
today = datetime.now(IST).date()

def load_state():
    if os.path.exists(STATE):
        with open(STATE) as f:
            s = json.load(f)
    else:
        s = {"cash": START_CASH, "positions": {}}
    s.setdefault("cooldown", {})
    return s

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

def journal_exit(sym, p, exit_price, reason):
    """One row per finished trade, with the conditions it was entered under."""
    net = exit_price * (1 - COST_PCT) / (p["entry"] * (1 + COST_PCT)) - 1
    pnl = p["qty"] * (exit_price * (1 - COST_PCT) - p["entry"] * (1 + COST_PCT))
    ed = p.get("entry_date")
    days = (today - date.fromisoformat(ed)).days if ed else ""
    c = p.get("context", {})
    row = [ed or "", today, sym.replace(".NS", ""), p["qty"], round(p["entry"], 2),
           round(exit_price, 2), round(net * 100, 2), round(pnl, 2), days, reason,
           c.get("nifty_above_200d", ""), c.get("nifty_dist_pct", ""),
           c.get("ma_gap_pct", ""), c.get("vol20_pct", ""),
           c.get("rsi14", ""), c.get("ret20_pct", "")]
    new = not os.path.exists(JOURNAL)
    with open(JOURNAL, "a", newline="") as f:
        w = csv.writer(f)
        if new:
            w.writerow(JOURNAL_COLS)
        w.writerow(row)

def get_data(sym):
    d = yf.Ticker(sym).history(period="1y", interval="1d", auto_adjust=True)
    return d.dropna()

def market_state():
    """(is Nifty above its 200-day average, how far above/below as a fraction)"""
    try:
        n = yf.Ticker("^NSEI").history(period="2y", interval="1d",
                                       auto_adjust=True).dropna()["Close"]
        ma = float(n.rolling(200).mean().iloc[-1])
        last = float(n.iloc[-1])
        return last > ma, last / ma - 1
    except Exception as e:
        print("Nifty check failed, treating market as NOT ok:", e)
        return False, None

def entry_context(close, fast, slow, mkt_ok, mkt_dist):
    d = close.diff()
    up = float(d.clip(lower=0).ewm(alpha=1 / 14).mean().iloc[-1])
    dn = float((-d.clip(upper=0)).ewm(alpha=1 / 14).mean().iloc[-1])
    rsi = 100 - 100 / (1 + up / dn) if dn > 0 else 100.0
    return {
        "nifty_above_200d": bool(mkt_ok),
        "nifty_dist_pct": round(mkt_dist * 100, 2) if mkt_dist is not None else "",
        "ma_gap_pct": round((fast / slow - 1) * 100, 2),
        "vol20_pct": round(float(close.pct_change().rolling(20).std().iloc[-1]) * 100, 2),
        "rsi14": round(rsi, 1),
        "ret20_pct": round((float(close.iloc[-1]) / float(close.iloc[-21]) - 1) * 100, 2),
    }

def main():
    state = load_state()
    cash, positions, cooldown = state["cash"], state["positions"], state["cooldown"]

    data = {s: get_data(s) for s in SYMBOLS}
    for s, d in data.items():
        if len(d) < 60:
            print(f"{s}: not enough data, exiting"); return

    last_bar = data[SYMBOLS[0]].index[-1].date()
    if last_bar != today and not FORCE:
        print(f"No bar for {today} (weekend/holiday, last bar {last_bar}). Exiting.")
        return

    mkt_ok, mkt_dist = market_state()
    print("Nifty above 200-day average:", mkt_ok)

    # 1) Stops / targets on held positions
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
            journal_exit(sym, p, exit_price, reason)
            print(f"{sym}: SELL {p['qty']} @ {exit_price:.2f} ({reason})")
            if reason == "stop-loss":
                cooldown[sym] = str(today)
            del positions[sym]

    # 2) Mark-to-market equity
    equity = cash + sum(p["qty"] * data[s]["Close"].iloc[-1]
                        for s, p in positions.items())

    # 3) Strategy
    for sym in SYMBOLS:
        close = data[sym]["Close"]
        price = float(close.iloc[-1])
        fast = float(close.rolling(20).mean().iloc[-1])
        slow = float(close.rolling(50).mean().iloc[-1])
        entry = fast > slow * (1 + MIN_GAP) and price > slow
        exit_sig = fast < slow
        held = sym in positions
        print(f"{sym}: price={price:.2f} fast={fast:.2f} slow={slow:.2f} "
              f"entry={entry} held={held}")

        if held:
            if exit_sig:
                p = positions.pop(sym)
                cash += p["qty"] * price * (1 - COST_PCT)
                log_trade(sym, "SELL", p["qty"], price, "signal off")
                journal_exit(sym, p, price, "signal off")
                print(f"   -> SELL {p['qty']}")
            else:
                print("   -> holding")
            continue

        if not entry:
            print("   -> no entry signal"); continue
        if not mkt_ok:
            print("   -> Nifty below 200-day average, no new buys"); continue
        cd = cooldown.get(sym)
        if cd and (today - date.fromisoformat(cd)).days < COOLDOWN_DAYS:
            print(f"   -> cooling down after stop-loss ({cd})"); continue
        if len(positions) >= MAX_POSITIONS:
            print("   -> max positions reached"); continue
        qty = int((equity * POSITION_PCT) // price)
        cost = qty * price * (1 + COST_PCT)
        if qty < 1 or cost > cash:
            print("   -> not enough size/cash"); continue
        cash -= cost
        positions[sym] = {"qty": qty, "entry": price,
                          "stop": round(price * (1 - STOP_LOSS_PCT), 2),
                          "target": round(price * (1 + TAKE_PROFIT_PCT), 2),
                          "entry_date": str(today),
                          "context": entry_context(close, fast, slow, mkt_ok, mkt_dist)}
        log_trade(sym, "BUY", qty, price, "signal")
        print(f"   -> BUY {qty}")

    equity = cash + sum(p["qty"] * data[s]["Close"].iloc[-1]
                        for s, p in positions.items())
    state["cash"], state["positions"], state["cooldown"] = cash, positions, cooldown
    save_state(state)
    log_equity(equity)
    print(f"\nCash: {cash:,.0f} | Equity: {equity:,.0f} | "
          f"Return: {(equity / START_CASH - 1):.2%}")

main()
