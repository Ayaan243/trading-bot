import os, json, smtplib
from datetime import datetime
from zoneinfo import ZoneInfo
from email.message import EmailMessage
import pandas as pd

MARKET = (os.environ.get("MARKET") or "india").lower()   # india / us / both
FORCE = (os.environ.get("FORCE") or "").lower() == "true"
START = 1_000_000
v = lambda e: getattr(e, "value", e)

# ---------------- INDIA ----------------
def india_report():
    import yfinance as yf
    IST = ZoneInfo("Asia/Kolkata")
    today = datetime.now(IST).date()

    nifty = yf.Ticker("^NSEI").history(period="5d", auto_adjust=True).dropna()
    if nifty.empty:
        return "INDIA: could not fetch market data."
    if nifty.index[-1].date() != today and not FORCE:
        return None   # market was closed today
    nifty_chg = nifty["Close"].iloc[-1] / nifty["Close"].iloc[-2] - 1

    if not os.path.exists("india_portfolio.json"):
        return "INDIA: no portfolio file yet (the India bot hasn't run)."
    st = json.load(open("india_portfolio.json"))
    cash, pos = st["cash"], st["positions"]

    pos_lines, pos_value = [], 0
    for sym, p in pos.items():
        px = float(yf.Ticker(sym).history(period="5d")["Close"].dropna().iloc[-1])
        pos_value += px * p["qty"]
        pnl = (px - p["entry"]) * p["qty"]
        pos_lines.append(f"  {sym.replace('.NS','')}: {p['qty']} @ {p['entry']:.2f} -> {px:.2f}"
                         f"  P&L {pnl:+,.0f} ({px / p['entry'] - 1:+.2%})")
    equity = cash + pos_value

    day_line, dd_line = "Today: n/a (first day)", ""
    if os.path.exists("india_equity.csv"):
        eq = pd.read_csv("india_equity.csv")
        prev = eq[eq["date"] < str(today)]
        if not prev.empty:
            pe = prev["equity"].iloc[-1]
            day_line = f"Today: {equity - pe:+,.0f} ({equity / pe - 1:+.2%})"
        s = eq["equity"]
        dd_line = f"Max drawdown: {(s / s.cummax() - 1).min():.2%}"

    trade_lines = []
    if os.path.exists("india_trades.csv"):
        t = pd.read_csv("india_trades.csv")
        for _, r in t[t["date"] == str(today)].iterrows():
            trade_lines.append(f"  {r['side']} {r['symbol'].replace('.NS','')} "
                               f"{int(r['qty'])} @ {r['price']:.2f} ({r['reason']})")

    out = [f"INDIA PAPER BOT - {today}",
           f"Equity: Rs {equity:,.0f}",
           day_line,
           f"Total return: {equity - START:+,.0f} ({equity / START - 1:+.2%})",
           f"Nifty today: {nifty_chg:+.2%}",
           dd_line,
           f"Cash: Rs {cash:,.0f}",
           "", "Trades today:"] + (trade_lines or ["  none"]) + \
          ["", "Open positions:"] + (pos_lines or ["  none"])
    return "\n".join(l for l in out if l is not None)

# ---------------- US ----------------
def us_report():
    from alpaca.trading.client import TradingClient
    from alpaca.trading.requests import GetOrdersRequest, GetCalendarRequest
    from alpaca.trading.enums import QueryOrderStatus

    trading = TradingClient(os.environ["ALPACA_KEY"], os.environ["ALPACA_SECRET"], paper=True)
    NY = ZoneInfo("America/New_York")
    today = datetime.now(NY).date()

    if not trading.get_calendar(GetCalendarRequest(start=today, end=today)) and not FORCE:
        return None   # market holiday / weekend

    acct = trading.get_account()
    equity, last = float(acct.equity), float(acct.last_equity)

    start = datetime(today.year, today.month, today.day, tzinfo=NY)
    orders = trading.get_orders(GetOrdersRequest(
        status=QueryOrderStatus.CLOSED, after=start, limit=100))
    trade_lines = [f"  {str(v(o.side)).upper()} {o.symbol} {o.filled_qty} @ "
                   f"{float(o.filled_avg_price):.2f} ({v(o.order_type)})"
                   for o in orders if o.filled_at and float(o.filled_qty or 0) > 0]

    pos_lines = []
    for p in trading.get_all_positions():
        pos_lines.append(f"  {p.symbol}: {p.qty} @ {float(p.avg_entry_price):.2f} -> "
                         f"{float(p.current_price):.2f}  P&L {float(p.unrealized_pl):+,.2f} "
                         f"({float(p.unrealized_plpc):+.2%})")

    out = [f"US PAPER BOT - {today}",
           f"Equity: ${equity:,.2f}",
           f"Today: {equity - last:+,.2f} ({equity / last - 1:+.2%})",
           f"Cash: ${float(acct.cash):,.2f}",
           "", "Orders filled today:"] + (trade_lines or ["  none"]) + \
          ["", "Open positions:"] + (pos_lines or ["  none"])
    return "\n".join(out)

# ---------------- Email ----------------
def send_email(text):
    user = os.environ.get("EMAIL_USER")
    pw = os.environ.get("EMAIL_PASSWORD")
    to = os.environ.get("EMAIL_TO")
    if not (user and pw and to):
        print("(Email not configured, skipping)")
        return
    msg = EmailMessage()
    msg["Subject"] = text.splitlines()[0]
    msg["From"] = user
    msg["To"] = to
    msg.set_content(text)
    try:
        with smtplib.SMTP_SSL("smtp.gmail.com", 465, timeout=30) as s:
            s.login(user, pw)
            s.send_message(msg)
        print("Email sent to", to)
    except Exception as e:
        print("Email failed:", e)

# ---------------- Run ----------------
jobs = []
if MARKET in ("india", "both"): jobs.append(("india", india_report))
if MARKET in ("us", "both"):    jobs.append(("us", us_report))

os.makedirs("reports", exist_ok=True)
date = datetime.now(ZoneInfo("UTC")).date()
for name, fn in jobs:
    try:
        text = fn()
    except Exception as e:
        print(f"{name} report failed: {e}")
        continue
    if text is None:
        print(f"{name}: market closed today, no report.")
        continue
    print(text, "\n")
    with open(f"reports/{date}_{name}.txt", "w", encoding="utf-8") as f:
        f.write(text)
    send_email(text)
