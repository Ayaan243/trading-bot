import os, html
import pandas as pd

JOURNAL = "india_journal.csv"
MIN_RELIABLE = 30
esc = html.escape

FACTORS = [
    ("vol20_pct", "20-day volatility (%)"),
    ("rsi14", "RSI at entry"),
    ("ma_gap_pct", "Trend strength (20 vs 50 avg gap, %)"),
    ("ret20_pct", "20-day return before entry (%)"),
    ("nifty_dist_pct", "Nifty vs its 200-day avg (%)"),
]

def _card(inner):
    return f'<section class="card"><h2>Lessons from the trade journal</h2>{inner}</section>'

def _stats(d):
    if len(d) == 0:
        return "-"
    return f"{len(d)} trades, {(d['net_return_pct'] > 0).mean():.0%} won, avg {d['net_return_pct'].mean():+.2f}%"

def lessons_html():
    empty = _card('<p class="muted">No finished trades in the journal yet. It fills in as the India bot '
                  'exits positions. Trades made before the journal existed are not included.</p>')
    if not os.path.exists(JOURNAL):
        return empty
    j = pd.read_csv(JOURNAL)
    j["net_return_pct"] = pd.to_numeric(j["net_return_pct"], errors="coerce")
    j = j.dropna(subset=["net_return_pct"]).sort_values("exit_date").reset_index(drop=True)
    n = len(j)
    if n == 0:
        return empty
    win = j["net_return_pct"] > 0
    reliable = n >= MIN_RELIABLE

    h = ""
    if not reliable:
        h += (f'<p class="bad"><b>Only {n} finished trade(s).</b> Under {MIN_RELIABLE}, everything below is '
              f'an observation, not a conclusion. Do not change any rules yet.</p>')
    else:
        h += f'<p class="muted">Based on {n} finished trades.</p>'

    total = pd.to_numeric(j["pnl_rs"], errors="coerce").sum()
    avg_w = j.loc[win, "net_return_pct"].mean() if win.any() else 0
    avg_l = j.loc[~win, "net_return_pct"].mean() if (~win).any() else 0
    h += (f'<p>{win.sum()} wins, {(~win).sum()} losses ({win.mean():.0%} win rate). '
          f'Average win {avg_w:+.2f}%, average loss {avg_l:+.2f}%. '
          f'Net P&amp;L after costs: ₹{total:,.0f}.</p>')

    # ---- rule-based observations ----
    obs = []
    stops = j[j["exit_reason"] == "stop-loss"]
    days = pd.to_numeric(stops["days_held"], errors="coerce").dropna()
    if len(days) >= 2 and (days <= 5).mean() >= 0.5:
        obs.append(f"{(days <= 5).sum()} of {len(days)} stop-losses hit within 5 days of entry. "
                   "That can mean entries happen right before pullbacks.")
    run = best = 0
    for w_ in win:
        run = 0 if w_ else run + 1
        best = max(best, run)
    if best >= 4:
        obs.append(f"Longest losing streak: {best} trades in a row.")
    dh = pd.to_numeric(j["days_held"], errors="coerce")
    if dh[win].notna().any() and dh[~win].notna().any():
        obs.append(f"Winners were held {dh[win].mean():.0f} days on average, losers {dh[~win].mean():.0f} days.")
    if obs:
        h += "<h3>Observations</h3><ul>" + "".join(f"<li>{esc(o)}</li>" for o in obs) + "</ul>"

    # ---- by exit reason ----
    h += '<h3>By exit reason</h3><div class="scroll"><table><tr><th>Exit</th><th>Result</th></tr>'
    for r, g in j.groupby("exit_reason"):
        h += f"<tr><td>{esc(r)}</td><td>{_stats(g)}</td></tr>"
    h += "</table></div>"

    # ---- by entry conditions (median split) ----
    rows = ""
    for col, label in FACTORS:
        x = pd.to_numeric(j.get(col), errors="coerce")
        ok = x.notna()
        if ok.sum() < 6:
            continue
        med = x[ok].median()
        lo, hi = j[ok & (x <= med)], j[ok & (x > med)]
        if len(lo) < 3 or len(hi) < 3:
            continue
        gap = abs((lo["net_return_pct"] > 0).mean() - (hi["net_return_pct"] > 0).mean())
        flag = "worth watching" if reliable and gap >= 0.20 else ""
        rows += (f"<tr><td>{esc(label)}</td><td>{_stats(lo)}</td><td>{_stats(hi)}</td>"
                 f"<td>{flag}</td></tr>")
    if rows:
        h += ('<h3>By entry conditions (lower half vs upper half)</h3><div class="scroll"><table>'
              '<tr><th>Condition</th><th>Lower half</th><th>Upper half</th><th>Flag</th></tr>'
              + rows + "</table></div>")
        h += ('<p class="muted">A flag appears only with 30+ trades and a 20-point win-rate gap. '
              'Even then it is a hypothesis to backtest, not a rule to adopt.</p>')
    else:
        h += '<p class="muted">Entry-condition comparisons appear once there are about 6+ trades with recorded context.</p>'

    # ---- last trades ----
    h += '<h3>Last finished trades</h3><div class="scroll"><table><tr><th>Symbol</th><th>In</th><th>Out</th><th>Return</th><th>Days</th><th>Exit</th></tr>'
    for _, r in j.tail(10).iloc[::-1].iterrows():
        c = "good" if r["net_return_pct"] > 0 else "bad"
        h += (f'<tr><td>{esc(r["symbol"])}</td><td>{esc(r["entry_date"])}</td><td>{esc(r["exit_date"])}</td>'
              f'<td class="{c}">{r["net_return_pct"]:+.2f}%</td><td>{esc(r["days_held"])}</td>'
              f'<td>{esc(r["exit_reason"])}</td></tr>')
    h += "</table></div>"
    return _card(h)
