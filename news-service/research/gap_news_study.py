"""Do opening gaps WITH an exchange filing behind them behave differently from
gaps WITHOUT one?

PRE-REGISTERED (written 2026-12-16, before any result was computed)
-------------------------------------------------------------------
Background: NeuradeX's holdout (474 sessions) found that the day's top-10
gap-downs rise open-to-close (+0.56%/day net) and top-10 gap-ups fall. Chan
(2003, JFE, "Stock price reaction to news and no-news") found that moves
WITH news continue while moves WITHOUT news reverse.

H1  Within the top-10 gap-downs, stocks with NO material NSE filing since the
    previous session's close rebound more (higher open-to-close return) than
    stocks WITH one.
H2  Within the top-10 gap-ups, stocks with a filing fade less than those
    without one.
H3  (trading version) A daily equal-weight portfolio of the top-10 gap-downs
    that SKIPS stocks with a filing beats the unfiltered top-10, net of cost.

Fixed rules, not to be tuned after seeing results:
  universe   NSE EQ series, open >= Rs 30, average volume of the previous 5
             sessions >= 300k, |gap| < 19.5% (circuit-locked opens excluded)
  gap        open / previous close - 1
  outcome    close / open - 1 (buy the open, sell the close), gross; the
             portfolio test subtracts 0.225% per trade (0.125% round trip +
             0.10% open-fill penalty, as in the holdout)
  news       >= 1 NSE announcement for the stock disseminated between 15:30
             IST on the previous session and 09:15 IST on the day, whose
             category is NOT routine boilerplate (extract.nse_route != routine)
  results    subset of news: results filings and board-meeting outcomes
  inference  paired per-day difference (news - no-news) on days with both
             groups, t over days; plus early/late halves of the period

Usage: python -m research.gap_news_study 2024-07-01 2026-12-15
"""
from __future__ import annotations

import asyncio
import gzip
import json
import math
import os
import sys
from collections import defaultdict
from datetime import date, datetime, time, timedelta, timezone

import asyncpg

from app.extract import nse_route

IST = timezone(timedelta(hours=5, minutes=30))
BHAV = os.getenv("BHAV_DIR", "/data/bhav")
MIN_PRICE, MIN_AVG_VOL, CIRCUIT, TOP_N, LOOKBACK = 30.0, 300_000, 19.5, 10, 5
COST = 0.225
RESULTS_KEYS = ("financial result", "integrated filing", "outcome of board meeting")


def load_days(a: date, b: date) -> list[tuple[date, dict]]:
    out = []
    for f in sorted(os.listdir(BHAV)):
        if not f.endswith(".json.gz"):
            continue
        d = date.fromisoformat(f[:10])
        if a - timedelta(days=20) <= d <= b:
            with gzip.open(os.path.join(BHAV, f), "rt") as fh:
                out.append((d, json.load(fh)))
    return out


def tstat(xs: list[float]) -> tuple[float, float, int]:
    n = len(xs)
    if n < 2:
        return (xs[0] if xs else float("nan")), float("nan"), n
    m = sum(xs) / n
    sd = math.sqrt(sum((x - m) ** 2 for x in xs) / (n - 1))
    return m, (m / (sd / math.sqrt(n)) if sd > 0 else float("nan")), n


async def load_filings(a: date, b: date) -> dict[str, list[tuple[datetime, str]]]:
    conn = await asyncpg.connect(host="postgres", user="stock_user", password="stock_password",
                                 database="stock_prediction_db")
    rows = await conn.fetch(
        """SELECT symbol_hint, category, published_at FROM news_items
           WHERE source = 'nse_ann' AND published_at >= $1 AND published_at < $2""",
        datetime.combine(a - timedelta(days=10), time(0), IST),
        datetime.combine(b + timedelta(days=1), time(0), IST))
    await conn.close()
    by_sym: dict[str, list] = defaultdict(list)
    for r in rows:
        if r["symbol_hint"] and nse_route(r["category"] or "") != "routine":
            by_sym[r["symbol_hint"]].append((r["published_at"], (r["category"] or "").lower()))
    return by_sym


def board(today: dict, hist: list[dict]) -> list[dict]:
    rows = []
    for sym, b in today.items():
        o, pc, c = b["open"], b["prev_close"], b["close"]
        if o < MIN_PRICE or pc <= 0 or o <= 0:
            continue
        vols = [h[sym]["volume"] for h in hist if sym in h]
        if len(vols) < 3 or sum(vols) / len(vols) < MIN_AVG_VOL:
            continue
        gap = (o / pc - 1) * 100
        if abs(gap) >= CIRCUIT:
            continue
        rows.append({"sym": sym, "gap": gap, "o2c": (c / o - 1) * 100})
    return rows


async def main(a_s: str, b_s: str) -> None:
    a, b = date.fromisoformat(a_s), date.fromisoformat(b_s)
    days = load_days(a, b)
    filings = await load_filings(a, b)
    print(__doc__.split("Usage:")[0])
    print(f"bhavcopy sessions loaded: {len(days)}; stocks with filings: {len(filings)}\n")

    recs = []           # one per (day, bucket, stock)
    for i in range(LOOKBACK, len(days)):
        d, today = days[i]
        if not (a <= d <= b):
            continue
        prev_d = days[i - 1][0]
        lo = datetime.combine(prev_d, time(15, 30), IST)
        hi = datetime.combine(d, time(9, 15), IST)
        rows = board(today, [h for _, h in days[i - LOOKBACK:i]])
        if len(rows) < 50:
            continue
        mkt = sum(r["o2c"] for r in rows) / len(rows)
        downs = sorted([r for r in rows if r["gap"] < 0], key=lambda r: (r["gap"], r["sym"]))[:TOP_N]
        ups = sorted([r for r in rows if r["gap"] > 0], key=lambda r: (-r["gap"], r["sym"]))[:TOP_N]
        for bucket, sel in (("gap_down", downs), ("gap_up", ups)):
            for r in sel:
                f = [c for t, c in filings.get(r["sym"], []) if lo <= t < hi]
                recs.append({"day": d, "bucket": bucket, "sym": r["sym"], "gap": r["gap"],
                             "o2c": r["o2c"], "lift": r["o2c"] - mkt, "news": bool(f),
                             "results": any(any(k in c for k in RESULTS_KEYS) for c in f)})

    all_days = sorted({r["day"] for r in recs})
    if not all_days:
        print("no data")
        return
    mid = all_days[len(all_days) // 2]
    print(f"sessions tested: {len(all_days)} ({all_days[0]} .. {all_days[-1]}), halves split at {mid}\n")

    for bucket in ("gap_down", "gap_up"):
        rs = [r for r in recs if r["bucket"] == bucket]
        print(f"== {bucket}: {len(rs)} stock-days, {sum(r['news'] for r in rs)} with a filing "
              f"({100 * sum(r['news'] for r in rs) / len(rs):.1f}%), "
              f"{sum(r['results'] for r in rs)} results/board outcomes")
        for label, pred in (("no filing", lambda r: not r["news"]), ("filing", lambda r: r["news"]),
                            ("results", lambda r: r["results"])):
            g = [r for r in rs if pred(r)]
            if not g:
                continue
            per_day = defaultdict(list)
            for r in g:
                per_day[r["day"]].append(r["lift"])
            m, t, n = tstat([sum(v) / len(v) for v in per_day.values()])
            o2c = sum(r["o2c"] for r in g) / len(g)
            up = 100 * sum(r["o2c"] > 0 for r in g) / len(g)
            print(f"   {label:10} n={len(g):5}  O2C {o2c:+.3f}%  lift {m:+.3f} (t {t:+.2f}, {n} days)  closed up {up:.0f}%")
        # H1/H2: paired per-day difference, news minus no-news
        for name, half in (("all", lambda d: True), ("early", lambda d: d < mid), ("late", lambda d: d >= mid)):
            diffs = []
            for d in all_days:
                if not half(d):
                    continue
                day_rs = [r for r in rs if r["day"] == d]
                yes = [r["o2c"] for r in day_rs if r["news"]]
                no = [r["o2c"] for r in day_rs if not r["news"]]
                if yes and no:
                    diffs.append(sum(yes) / len(yes) - sum(no) / len(no))
            m, t, n = tstat(diffs)
            print(f"   paired filing - no filing [{name:5}]: {m:+.3f} pp (t {t:+.2f}, {n} days)")
        print()

    # H3: daily portfolio, net of cost
    print("== H3 portfolio: equal-weight top-10 gap-downs, buy open / sell close, net of "
          f"{COST}% per trade")
    for name, keep in (("all top-10", lambda r: True), ("skip filings", lambda r: not r["news"]),
                       ("filings only", lambda r: r["news"])):
        daily = []
        for d in all_days:
            g = [r["o2c"] - COST for r in recs if r["day"] == d and r["bucket"] == "gap_down" and keep(r)]
            # A day with nothing to buy is a day in cash (0%), not a missing day:
            # dropping it would flatter a filter that often leaves nothing.
            daily.append((d, sum(g) / len(g) if g else 0.0))
        m, t, n = tstat([x for _, x in daily])
        e = tstat([x for d, x in daily if d < mid])
        l = tstat([x for d, x in daily if d >= mid])
        win = 100 * sum(x > 0 for _, x in daily) / max(1, len(daily))
        print(f"   {name:13} {m:+.3f}%/day (t {t:+.2f}, {n} days, {win:.0f}% winning)  "
              f"early {e[0]:+.3f} (t {e[1]:+.2f})  late {l[0]:+.3f} (t {l[1]:+.2f})")


if __name__ == "__main__":
    asyncio.run(main(sys.argv[1], sys.argv[2]))
