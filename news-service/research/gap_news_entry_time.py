"""Does the filing / no-filing split in opening gaps survive a realistic entry?

PRE-REGISTERED (written 2026-12-18, before any result was computed)
-------------------------------------------------------------------
gap_news_study.py (608 sessions) found that top-10 gap-downs with NO filing
before the open rebound open-to-close (+0.91%) while those with a filing do
not (+0.02%), paired t -5.1, and that the reverse holds for gap-ups. Every
number there assumes a fill at the official 09:15 open, which no order can
get. An earlier 35-session test found the plain gap-down rebound gone by 09:20.
This tests the news split at 09:20.

Data: research_gap_bars, the 5-minute bars the backend's gap_bar_collector
stores for each day's top-10 gap-ups and gap-downs (2026-10-01 onward).

Fixed rules, not to be tuned after seeing results:
  entry      PRIMARY: open of the 09:20 bar. Sensitivity: 09:25 and 09:30
             bar opens. Reference: the official open (the study's fill), on
             the same stock-days, so the comparison is like for like.
  exit       the day's official close (the table's close column)
  filing     the study's rule exactly: >= 1 NSE announcement for the stock,
             not routine boilerplate (extract.nse_route), disseminated between
             15:30 IST on the previous trading session and 09:15 IST on the day
  previous   trading session: the previous weekday that is not an NSE
             holiday (backend/app/utils/nse_holidays.json, passed as HOLIDAYS)
  inference  per bucket: mean return for no-filing and filing; the paired
             per-day difference (filing - no-filing) on days with both, t over
             days; and the "skip filings" gap-down portfolio net of 0.225% per
             trade, a day with nothing to buy counted as 0% (in cash)
  verdict    the split "survives" at an entry time only if the paired
             difference keeps the study's sign with |t| >= 2 AND the skip-
             filings gap-down portfolio is positive net of cost. Fewer than 20
             days with both groups: "insufficient".

Usage (news-service container):
  HOLIDAYS=/tmp/nse_holidays.json python -m research.gap_news_entry_time
"""
from __future__ import annotations

import asyncio
import json
import math
import os
from collections import defaultdict
from datetime import date, datetime, time, timedelta, timezone

import asyncpg

from app.extract import nse_route

IST = timezone(timedelta(hours=5, minutes=30))
HOLIDAYS = os.getenv("HOLIDAYS", "/tmp/nse_holidays.json")
COST = 0.225
ENTRIES = ("open", "09:20", "09:25", "09:30")       # "open" = official open
PRIMARY = "09:20"
STUDY_SIGN = {"down": -1, "up": +1}                  # sign of filing - no-filing in the study


def tstat(xs: list[float]) -> tuple[float, float, int]:
    n = len(xs)
    if n < 2:
        return (xs[0] if xs else float("nan")), float("nan"), n
    m = sum(xs) / n
    sd = math.sqrt(sum((x - m) ** 2 for x in xs) / (n - 1))
    return m, (m / (sd / math.sqrt(n)) if sd > 0 else float("nan")), n


def entry_price(row: dict, at: str) -> float | None:
    if at == "open":
        return row["open"]
    for b in row["bars"]:
        if b.get("time") == at:
            return b.get("open") or None
    return None


def previous_session(d: date, holidays: set[date]) -> date:
    p = d - timedelta(days=1)
    while p.weekday() >= 5 or p in holidays:
        p -= timedelta(days=1)
    return p


def load_holidays() -> set[date]:
    with open(HOLIDAYS) as fh:
        h = json.load(fh)["holidays"]
    keys = h.keys() if isinstance(h, dict) else [x["date"] if isinstance(x, dict) else x for x in h]
    return {date.fromisoformat(str(k)[:10]) for k in keys}


async def main() -> None:
    conn = await asyncpg.connect(host="postgres", user="stock_user", password="stock_password",
                                 database="stock_prediction_db")
    rows = [dict(r) for r in await conn.fetch(
        "SELECT day, symbol, side, gap_pct, open, close, bars FROM research_gap_bars")]
    for r in rows:
        r["bars"] = json.loads(r["bars"]) if isinstance(r["bars"], str) else r["bars"]
        r["day"] = date.fromisoformat(r["day"]) if isinstance(r["day"], str) else r["day"]
    first = min(r["day"] for r in rows)
    ann = await conn.fetch(
        """SELECT symbol_hint, category, published_at FROM news_items
           WHERE source = 'nse_ann' AND published_at >= $1""",
        datetime.combine(first - timedelta(days=10), time(0), IST))
    await conn.close()

    filings: dict[str, list[datetime]] = defaultdict(list)
    for a in ann:
        if a["symbol_hint"] and nse_route(a["category"] or "") != "routine":
            filings[a["symbol_hint"]].append(a["published_at"])

    holidays = load_holidays()
    print(__doc__.split("Usage")[0])
    recs, skipped = [], 0
    for r in rows:
        prev = previous_session(r["day"], holidays)
        if not r["open"] or not r["close"]:
            skipped += 1
            continue
        lo = datetime.combine(prev, time(15, 30), IST)
        hi = datetime.combine(r["day"], time(9, 15), IST)
        news = any(lo <= t < hi for t in filings.get(r["symbol"], []))
        rets = {}
        for at in ENTRIES:
            p = entry_price(r, at)
            if p and p > 0:
                rets[at] = (r["close"] / p - 1) * 100
        recs.append({"day": r["day"], "side": r["side"], "news": news, "rets": rets})

    days = sorted({x["day"] for x in recs})
    print(f"stock-days: {len(recs)} over {len(days)} sessions ({days[0]} .. {days[-1]}); "
          f"skipped {skipped} (no price)\n")

    verdicts = {}
    for side in ("down", "up"):
        rs = [x for x in recs if x["side"] == side]
        print(f"== gap-{side}s: {len(rs)} stock-days, {sum(x['news'] for x in rs)} with a filing")
        for at in ENTRIES:
            def mean(sel):
                v = [x["rets"][at] for x in sel if at in x["rets"]]
                return (sum(v) / len(v), len(v)) if v else (float("nan"), 0)
            nf, nn = mean([x for x in rs if not x["news"]])
            f, fn = mean([x for x in rs if x["news"]])
            diffs = []
            for d in days:
                yes = [x["rets"][at] for x in rs if x["day"] == d and x["news"] and at in x["rets"]]
                no = [x["rets"][at] for x in rs if x["day"] == d and not x["news"] and at in x["rets"]]
                if yes and no:
                    diffs.append(sum(yes) / len(yes) - sum(no) / len(no))
            m, t, n = tstat(diffs)
            line = (f"   entry {at:5}  no filing {nf:+.3f}% (n {nn:4})  filing {f:+.3f}% (n {fn:3})  "
                    f"paired filing - no filing {m:+.3f} pp (t {t:+.2f}, {n} days)")
            port = ""
            if side == "down":
                daily = []
                for d in days:
                    g = [x["rets"][at] - COST for x in rs
                         if x["day"] == d and not x["news"] and at in x["rets"]]
                    daily.append(sum(g) / len(g) if g else 0.0)
                pm, pt, pn = tstat(daily)
                port = f"\n{'':16}skip-filings portfolio net {pm:+.3f}%/day (t {pt:+.2f}, {pn} days)"
            print(line + port)
            if at == PRIMARY:
                ok_sign = (m * STUDY_SIGN[side] > 0) and abs(t) >= 2
                if n < 20:
                    verdicts[side] = f"insufficient ({n} days with both groups)"
                else:
                    verdicts[side] = "split holds" if ok_sign else "split does not hold"
                if side == "down":
                    verdicts["portfolio"] = ("positive net of cost" if pm > 0 else
                                             "not positive net of cost") + f" ({pm:+.3f}%/day, t {pt:+.2f})"
        print()

    print("== verdict at the primary 09:20 entry")
    for k, v in verdicts.items():
        print(f"   {k:9} {v}")


if __name__ == "__main__":
    asyncio.run(main())
