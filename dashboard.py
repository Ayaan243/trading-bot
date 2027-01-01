import os, html, smtplib
from collections import defaultdict
from datetime import datetime, timedelta
from zoneinfo import ZoneInfo
from email.message import EmailMessage
import json
import pandas as pd

INDIA_START = 1_000_000
INDIA_COST = 0.001
v = lambda e: getattr(e, "value", e)
esc = lambda x: html.escape(str(x))
inr = lambda x: f"₹{x:,.0f}"
usd = lambda x: f"${x:,.2f}"

CSS = """
:root{--bg:#f6f7f9;--card:#fff;--text:#1c2330;--muted:#667085;--line:#e4e7ec;--good:#0a7d3c;--bad:#c0392b;--bot:#2563eb;--bench:#9aa4b2}
@media (prefers-color-scheme:dark){:root{--bg:#0e1116;--card:#171b22;--text:#e6e9ef;--muted:#9aa3b2;--line:#2a303a;--good:#3ddc84;--bad:#ff6b5e;--bot:#6ea8ff;--bench:#6b7686}}
body{margin:0;background:var(--bg);color:var(--text);font:15px/1.5 system-ui,sans-serif}
main{max-width:900px;margin:0 auto;padding:20px 16px 60px}
.card{background:var(--card);border:1px solid var(--line);border-radius:12px;padding:18px;margin:16px 0}
h1{font-size:22px}h2{font-size:18px;margin:0 0 12px}h3{font-size:14px;margin:18px 0 6px}
.grid{display:grid;grid-template-columns:repeat(auto-fit,minmax(130px,1fr));gap:10px}
.k{border:1px solid var(--line);border-radius:10px;padding:10px}.k b{display:block;font-size:19px}.k span{color:var(--muted);font-size:12px}
.good{color:var(--good)}.bad{color:var(--bad)}.muted{color:var(--muted);font-size:13px}
table{width:100%;border-collapse:collapse;font-size:13px}th,td{text-align:left;padding:6px 8px;border-bottom:1px solid var(--line)}
.scroll{overflow-x:auto}ul{margin:4px 0;padding-left:20px}svg{width:100%;height:auto}
.legend span{margin-right:14px;font-size:12px}
"""

# ---------- helpers ----------
def pair_trades(rows, cost):
    open_, closed = {}, []
    for r in rows:
        if r["side"] == "BUY":
            open_[r["symbol"]] = r
        elif r["symbol"] in open_:
            b = open_.pop(r["symbol"])
            q = r["qty"]
            pnl = q * (r["price"] * (1 - cost) - b["price"] * (1 + cost))
            closed.append({"symbol": r["symbol"], "entry": str(b["date"]), "exit": str(r["date"]),
                           "qty": q, "buy": b["price"], "sell": r["price"], "pnl": pnl,
                           "pct": r["price"] * (1 - cost) / (b["price"] * (1 + cost)) - 1,
                           "reason": r["reason"]})
    return closed

def benchmark(ticker, dates):
    import yfinance as yf
    start = (dates[0] - pd.Timedelta(days=10)).strftime("%Y-%m-%d")
    h = yf.Ticker(ticker).history(start=start, auto_adjust=True)["Close"].dropna()
    h.index = h.index.tz_localize(None).normalize()
    return h.reindex(dates, method="ffill").ffill().bfill()

# ---------- data loaders ----------
def india():
    if not os.path.exists("india_equity.csv"):
        return None
    import yfinance as yf
    eq = pd.read_csv("india_equity.csv").drop_duplicates("date", keep="last")
    eq["date"] = pd.to_datetime(eq["date"])
    eq = eq.set_index("date")["equity"].astype(float)
    rows = pd.read_csv("india_trades.csv").to_dict("records") if os.path.exists("india_trades.csv") else []
    costs = sum(r["qty"] * r["price"] * INDIA_COST for r in rows)
    pos = []
    if os.path.exists("india_portfolio.json"):
        st = json.load(open("india_portfolio.json"))
        for sym, p in st["positions"].items():
            try:
                now = float(yf.Ticker(sym).history(period="5d")["Close"].dropna().iloc[-1])
            except Exception:
                now = p["entry"]
            pos.append({"symbol": sym.replace(".NS", ""), "qty": p["qty"], "entry": p["entry"],
                        "now": now, "pnl": (now - p["entry"]) * p["qty"]})
    return {"eq": eq, "closed": pair_trades(rows, INDIA_COST), "pos": pos, "fmt": inr,
            "base": INDIA_START, "bench": benchmark("^NSEI", eq.index), "bench_name": "the Nifty 50",
            "costs": costs, "ntrades": len(rows)}

def us():
    from alpaca.trading.client import TradingClient
    from alpaca.trading.requests import GetPortfolioHistoryRequest, GetOrdersRequest
    from alpaca.trading.enums import QueryOrderStatus
    tr = TradingClient(os.environ["ALPACA_KEY"], os.environ["ALPACA_SECRET"], paper=True)
    h = tr.get_portfolio_history(GetPortfolioHistoryRequest(period="3M", timeframe="1D"))
    eq = pd.Series(h.equity, index=pd.to_datetime(h.timestamp, unit="s").normalize(), dtype="float").dropna()
    eq = eq[eq > 0]
    eq = eq[~eq.index.duplicated(keep="last")]
    orders = tr.get_orders(GetOrdersRequest(status=QueryOrderStatus.CLOSED,
                                            after=datetime.now() - timedelta(days=90), limit=500))
    fl = sorted([o for o in orders if o.filled_at and float(o.filled_qty or 0) > 0],
                key=lambda o: o.filled_at)
    kinds = {"stop": "stop-loss", "stop_limit": "stop-loss", "limit": "take-profit"}
    rows = [{"date": o.filled_at.date(), "symbol": o.symbol, "side": str(v(o.side)).upper(),
             "qty": float(o.filled_qty), "price": float(o.filled_avg_price),
             "reason": kinds.get(str(v(o.order_type)).lower(), "signal/manual")} for o in fl]
    pos = [{"symbol": p.symbol, "qty": float(p.qty), "entry": float(p.avg_entry_price),
            "now": float(p.current_price), "pnl": float(p.unrealized_pl)} for p in tr.get_all_positions()]
    return {"eq": eq, "closed": pair_trades(rows, 0.0), "pos": pos, "fmt": usd,
            "base": float(eq.iloc[0]), "bench": benchmark("SPY", eq.index), "bench_name": "the S&P 500",
            "costs": None, "ntrades": len(rows)}

# ---------- analysis ----------
def analyze(d):
    eq, closed, bench, f = d["eq"], d["closed"], d["bench"], d["fmt"]
    m = {"equity": eq.iloc[-1], "total": eq.iloc[-1] / d["base"] - 1,
         "day": eq.iloc[-1] / eq.iloc[-2] - 1 if len(eq) > 1 else None,
         "dd": (eq / eq.cummax() - 1).min(),
         "win_ret": eq.iloc[-1] / eq.iloc[0] - 1 if len(eq) > 1 else 0.0}
    m["bench"] = bench.iloc[-1] / bench.iloc[0] - 1 if bench is not None and len(bench) > 1 else None
    m["bench_dd"] = (bench / bench.cummax() - 1).min() if m["bench"] is not None else None
    wins = [t for t in closed if t["pnl"] > 0]
    losses = [t for t in closed if t["pnl"] <= 0]
    m["n"], m["wins"] = len(closed), len(wins)
    m["avg_win"] = sum(t["pnl"] for t in wins) / len(wins) if wins else 0
    m["avg_loss"] = sum(t["pnl"] for t in losses) / len(losses) if losses else 0
    by = defaultdict(lambda: [0, 0.0])
    for t in closed:
        by[t["reason"]][0] += 1
        by[t["reason"]][1] += t["pnl"]
    m["by"] = dict(by)

    good, bad = [], []
    if m["bench"] is not None:
        diff = m["win_ret"] - m["bench"]
        msg = (f"Over the same dates the bot returned {m['win_ret']:+.1%} while {d['bench_name']} "
               f"returned {m['bench']:+.1%}, so the bot is {abs(diff):.1%} {'ahead' if diff > 0 else 'behind'}.")
        (good if diff > 0 else bad).append(msg)
        if abs(m["dd"]) < abs(m["bench_dd"]):
            good.append(f"Its worst drop ({m['dd']:.1%}) was smaller than {d['bench_name']}'s ({m['bench_dd']:.1%}).")
    if m["total"] > 0:
        good.append(f"The portfolio is up {m['total']:+.2%} since the start.")
    elif m["total"] < 0:
        bad.append(f"The portfolio is down {m['total']:+.2%} since the start.")
    if closed:
        b = max(closed, key=lambda t: t["pnl"])
        w = min(closed, key=lambda t: t["pnl"])
        if b["pnl"] > 0:
            good.append(f"Best trade: {b['symbol']} {f(b['pnl'])} ({b['pct']:+.1%}, exit: {b['reason']}).")
        if w["pnl"] < 0:
            bad.append(f"Worst trade: {w['symbol']} {f(w['pnl'])} ({w['pct']:+.1%}, exit: {w['reason']}).")
        tp = m["by"].get("take-profit")
        if tp and tp[1] > 0:
            good.append(f"{tp[0]} take-profit exit(s) locked in {f(tp[1])}.")
        sl = m["by"].get("stop-loss")
        if sl and sl[1] < 0:
            bad.append(f"{sl[0]} stop-loss exit(s) cost {f(-sl[1])}. Stops limit damage, but many of them in a row means choppy markets.")
        if m["n"] >= 5 and m["wins"] / m["n"] < 0.4:
            bad.append(f"Only {m['wins']} of {m['n']} closed trades won ({m['wins'] / m['n']:.0%}).")
        if wins and losses and abs(m["avg_loss"]) > m["avg_win"]:
            bad.append(f"Average loss ({f(m['avg_loss'])}) is bigger than average win ({f(m['avg_win'])}).")
        elif wins and losses and m["avg_win"] > abs(m["avg_loss"]):
            good.append(f"Average win ({f(m['avg_win'])}) is bigger than average loss ({f(m['avg_loss'])}).")
    if d["costs"]:
        bad.append(f"Simulated trading costs so far: about {f(d['costs'])} (0.1% per buy or sell).")
    if not closed:
        good.append("No closed trades yet, so there is nothing to judge.")
    m["good"], m["bad"] = good, bad
    return m

# ---------- rendering ----------
def chart(bot, bench):
    n = len(bot)
    if n < 2:
        return '<p class="muted">Not enough days yet for a chart.</p>'
    W, H, P = 640, 220, 40
    vals = list(bot.values) + (list(bench.values) if bench is not None else [])
    lo, hi = min(min(vals), 0), max(max(vals), 0)
    if hi - lo < 1e-9:
        hi = lo + 0.01
    X = lambda i: P + (W - 2 * P) * i / (n - 1)
    Y = lambda x: P + (hi - x) / (hi - lo) * (H - 2 * P)
    def line(s, color):
        pts = " ".join(f"{X(i):.1f},{Y(x):.1f}" for i, x in enumerate(s.values))
        return f'<polyline fill="none" stroke="{color}" stroke-width="2" points="{pts}"/>'
    t = 'font-size="11" fill="var(--muted)"'
    o = f'<svg viewBox="0 0 {W} {H}">'
    o += f'<line x1="{P}" x2="{W - P}" y1="{Y(0):.1f}" y2="{Y(0):.1f}" stroke="var(--line)" stroke-dasharray="4"/>'
    o += f'<text x="2" y="{Y(hi) + 4:.1f}" {t}>{hi:+.1%}</text><text x="2" y="{Y(lo) + 4:.1f}" {t}>{lo:+.1%}</text>'
    if bench is not None:
        o += line(bench, "var(--bench)")
    o += line(bot, "var(--bot)")
    o += f'<text x="{P}" y="{H - 8}" {t}>{bot.index[0]:%d %b %Y}</text>'
    o += f'<text x="{W - P}" y="{H - 8}" text-anchor="end" {t}>{bot.index[-1]:%d %b %Y}</text></svg>'
    return o

def kpi(label, value, cls=""):
    return f'<div class="k"><b class="{cls}">{value}</b><span>{label}</span></div>'

def cls(x):
    return "good" if x > 0 else "bad" if x < 0 else ""

def render(title, d):
    m, f = analyze(d), d["fmt"]
    bot = d["eq"] / d["eq"].iloc[0] - 1
    bench = d["bench"] / d["bench"].iloc[0] - 1 if d["bench"] is not None else None
    h = f'<section class="card"><h2>{esc(title)}</h2><div class="grid">'
    h += kpi("Equity", f(m["equity"]))
    h += kpi("Total return", f"{m['total']:+.2%}", cls(m["total"]))
    if m["day"] is not None:
        h += kpi("Latest day", f"{m['day']:+.2%}", cls(m["day"]))
    h += kpi("Worst drop", f"{m['dd']:.1%}")
    h += kpi("Closed trades", m["n"])
    if m["n"]:
        h += kpi("Win rate", f"{m['wins'] / m['n']:.0%}")
    h += '</div><h3>Bot vs benchmark (% since first data point)</h3>'
    h += chart(bot, bench)
    h += f'<div class="legend"><span style="color:var(--bot)">● Bot</span><span style="color:var(--bench)">● {esc(d["bench_name"])}</span></div>'
    h += '<h3 class="good">What went right</h3><ul>' + "".join(f"<li>{esc(x)}</li>" for x in m["good"]) + "</ul>"
    h += '<h3 class="bad">What went wrong</h3><ul>' + "".join(f"<li>{esc(x)}</li>" for x in m["bad"] or ["Nothing notable yet."]) + "</ul>"
    if m["by"]:
        h += '<h3>Exits by reason</h3><div class="scroll"><table><tr><th>Reason</th><th>Trades</th><th>Total P&amp;L</th></tr>'
        for r, (c, p) in m["by"].items():
            h += f'<tr><td>{esc(r)}</td><td>{c}</td><td class="{cls(p)}">{f(p)}</td></tr>'
        h += "</table></div>"
    h += '<h3>Open positions</h3>'
    if d["pos"]:
        h += '<div class="scroll"><table><tr><th>Symbol</th><th>Qty</th><th>Entry</th><th>Now</th><th>P&amp;L</th></tr>'
        for p in d["pos"]:
            h += (f'<tr><td>{esc(p["symbol"])}</td><td>{p["qty"]:g}</td><td>{p["entry"]:.2f}</td>'
                  f'<td>{p["now"]:.2f}</td><td class="{cls(p["pnl"])}">{f(p["pnl"])}</td></tr>')
        h += "</table></div>"
    else:
        h += '<p class="muted">None.</p>'
    h += '<h3>Last closed trades</h3>'
    if d["closed"]:
        h += '<div class="scroll"><table><tr><th>Symbol</th><th>In</th><th>Out</th><th>Return</th><th>P&amp;L</th><th>Exit</th></tr>'
        for t in reversed(d["closed"][-15:]):
            h += (f'<tr><td>{esc(t["symbol"])}</td><td>{t["entry"]}</td><td>{t["exit"]}</td>'
                  f'<td class="{cls(t["pct"])}">{t["pct"]:+.1%}</td><td class="{cls(t["pnl"])}">{f(t["pnl"])}</td>'
                  f'<td>{esc(t["reason"])}</td></tr>')
        h += "</table></div>"
    else:
        h += '<p class="muted">None yet.</p>'
    return h + "</section>"

def main():
    now = datetime.now(ZoneInfo("Asia/Kolkata")).strftime("%d %b %Y, %H:%M IST")
    parts = []
    for title, fn in [("India paper bot (simulation)", india), ("US paper bot (Alpaca)", us)]:
        try:
            d = fn()
            parts.append(render(title, d) if d else
                         f'<section class="card"><h2>{esc(title)}</h2><p class="muted">No data yet.</p></section>')
        except Exception as e:
            parts.append(f'<section class="card"><h2>{esc(title)}</h2><p class="bad">Could not load: {esc(e)}</p></section>')
    page = ('<!doctype html><html><head><meta charset="utf-8">'
            '<meta name="viewport" content="width=device-width,initial-scale=1">'
            f'<title>Bot dashboard</title><style>{CSS}</style></head><body><main>'
            f'<h1>Trading bot dashboard</h1><p class="muted">Updated {now}. Simulated/paper money only.</p>'
            + "".join(parts) +
            '<section class="card"><h3>Reality check</h3><p class="muted">Results from a few days or a few trades '
            'are mostly noise. The notes above come from fixed rules applied to the numbers, not from judgment, '
            'and this is not financial advice.</p></section></main></body></html>')
    with open("dashboard.html", "w", encoding="utf-8") as fh:
        fh.write(page)
    print("dashboard.html written")

    u, p, to = os.environ.get("EMAIL_USER"), os.environ.get("EMAIL_PASSWORD"), os.environ.get("EMAIL_TO")
    if u and p and to and (os.environ.get("EMAIL_DASHBOARD") or "").lower() == "true":
        msg = EmailMessage()
        msg["Subject"], msg["From"], msg["To"] = "Trading bot dashboard", u, to
        msg.set_content("Open the attached dashboard.html in your browser.")
        msg.add_attachment(page.encode("utf-8"), maintype="text", subtype="html", filename="dashboard.html")
        try:
            with smtplib.SMTP_SSL("smtp.gmail.com", 465, timeout=30) as s:
                s.login(u, p)
                s.send_message(msg)
            print("Dashboard emailed to", to)
        except Exception as e:
            print("Email failed:", e)
        try:
        from lessons import lessons_html
        parts.append(lessons_html())
    except Exception as e:
        parts.append(f'<section class="card"><h2>Lessons</h2><p class="bad">Could not load: {esc(e)}</p></section>')

main()
