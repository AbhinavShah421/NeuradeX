"""Does a stock that moves on an NSE filing keep moving, and does a stock that
moves WITHOUT one reverse? Net of cost and against the Nifty.

PRE-REGISTERED (written 2026-12-19, before any result was computed)
-------------------------------------------------------------------
Why: intraday selection has no edge after cost; five-day picks trailed the
Nifty. Event drift after company news (Chan 2003, JFE, "Stock price reaction
to news and no-news") has a structural reason to exist and works on a
multi-day horizon. The filing texts in news_items carry no direction (one-line
"has informed the Exchange about ..."), so the market's reaction on the event
day supplies the direction.

Data
  filings    news_items, source nse_ann, routes hist_text/hist_pdf/text/pdf
             (non-routine; boilerplate is route 'rule' and excluded)
  prices     NSE CM bhavcopy per session (official open/close, previous close
             adjusted for corporate actions); benchmark NIFTYBEES

Definitions (fixed; not to be tuned after seeing results)
  event day E   the first session whose 15:30 IST close is after the filing
  query filings Spurt in Volume, Price movement, News Verification and any
                Clarification are NSE questions CAUSED by a move: they are not
                news and do not stop a day counting as no-news
  news day      >= 1 non-query filing with E on that session
  no-news day   no non-query filing from 3 sessions before E through E
  reaction      AR = close(E)/prev_close(E) - same for NIFTYBEES
  UP / DOWN     AR >= +3% / AR <= -3%
  entry         official open of E+1 (pre-open auction order)
  exit          close of E+h, h in {1, 5, 10}; 5 is primary
  return        chained from open(E+1): close/open, then close/prev_close
                each later session, minus NIFTYBEES over the same window
  cost          h=1: 0.125% round trip (intraday); h>=5: 0.30% (delivery);
                both plus 0.10% entry-fill penalty, as in the gap holdout
  universe      EQ series, open(E+1) >= Rs 30, average traded value over the
                20 sessions before E >= Rs 2 crore, E+1 not circuit-locked
                (high == low); one event per stock per E
  categories    RESULTS  Financial Result Updates, Integrated Filing-
                         Financial, Outcome of Board Meeting
                ORDERS   Bagging/Receiving of orders/contracts
                DEALS    Acquisition, Amalgamation/Merger, Buyback, Capacity
                         addition, Commencement of commercial production
                OTHER    any other non-query filing

Hypotheses (h=5 primary)
  H1  NEWS_UP stocks beat the Nifty from E+1 open, net of cost
  H2  NEWS_UP minus NONEWS_UP > 0 (news continues, no-news reverses);
      paired per entry day, days with both groups
  H3  ORDERS and DEALS (every reaction) beat the Nifty, net
  H4  NONEWS_DOWN stocks rebound vs the Nifty, net

Inference
  Calendar-time portfolio: each entry day equal-weights its events; t over
  entry days with Newey-West lags h-1 (the holding windows overlap).
  Train: entry before 2026-01-01. Holdout: entry from 2026-01-01.
  ESTABLISHED only if: full net mean > 0 with NW t >= 2.8, AND train and
  holdout net means both > 0, AND holdout NW t >= 2.0. Otherwise not
  established. Every other cell printed is exploratory.

RESULT (run 2026-12-19, 630 sessions, events 2024-07-04 .. 2026-12-17)
  Nothing established; every H1-H4 cell is negative net at every horizon.
  h=5 net / NW t: H1 NEWS_UP -0.78 (-4.12); H2 news-up minus no-news-up -0.03
  (-0.19), so there is no Chan news/no-news split here; H3 ORDERS -0.90
  (-3.08), DEALS -0.28 (-1.62); H4 NONEWS_DOWN -0.45 (-2.41).
  Exploratory control: the average liquid stock vs NIFTYBEES over 5 days is
  +0.01% gross (t 0.08), so the groups' shortfall is real, not a small-cap
  drag. Gross (net + 0.40): news-up -0.38, orders -0.50, news-down -0.54,
  no-news-up -0.36, deals +0.12. Big moves reverse after the news, order-win
  filings underperform, and bad news keeps falling: avoid-signals for a
  long-only book, none of them a reason to buy.

Usage: python filing_drift_study.py FILINGS_CSV BHAV_DIR
  FILINGS_CSV: symbol_hint,published_at (epoch seconds),category,route
"""
from __future__ import annotations

import csv
import gzip
import json
import math
import os
import sys
from collections import defaultdict
from datetime import date, datetime, time, timedelta, timezone

IST = timezone(timedelta(hours=5, minutes=30))
CLOSE = time(15, 30)
BENCH = "NIFTYBEES"
UP, DOWN = 0.03, -0.03
HORIZONS = (1, 5, 10)
COST = {1: 0.125 + 0.10, 5: 0.30 + 0.10, 10: 0.30 + 0.10}       # percent
MIN_PRICE, MIN_VALUE, VALUE_LOOKBACK, NONEWS_LOOKBACK = 30.0, 2e7, 20, 3
HOLDOUT = date(2026, 1, 1)
QUERY_WORDS = ("spurt in volume", "price movement", "news verification", "clarification")
GROUPS = {
    "RESULTS": ("financial result updates", "integrated filing- financial", "outcome of board meeting"),
    "ORDERS": ("bagging/receiving of orders/contracts",),
    "DEALS": ("acquisition", "amalgamation/merger", "buyback", "capacity addition",
              "commencement of commercial production"),
}


def category_group(cat: str) -> str | None:
    c = (cat or "").strip().lower()
    if any(w in c for w in QUERY_WORDS):
        return None                                 # NSE query: not news
    for g, names in GROUPS.items():
        if any(c.startswith(n) for n in names):
            return g
    return "OTHER"


def load_bhav(folder: str) -> tuple[list[date], dict[date, dict]]:
    days, data = [], {}
    for f in sorted(os.listdir(folder)):
        if f.endswith(".json.gz"):
            d = date.fromisoformat(f[:10])
            with gzip.open(os.path.join(folder, f), "rt") as fh:
                data[d] = json.load(fh)
            days.append(d)
    return days, data


def event_session(ts: datetime, days: list[date], idx_of: dict[date, int]) -> int | None:
    """Index of the first session whose 15:30 IST close is after ts."""
    local = ts.astimezone(IST)
    d = local.date()
    if local.time() >= CLOSE:
        d += timedelta(days=1)
    if d < days[0]:
        return None                                  # before the price history starts
    while d <= days[-1]:
        if d in idx_of:
            return idx_of[d]
        d += timedelta(days=1)
    return None


def nw_t(xs: list[float], lags: int) -> float:
    n = len(xs)
    if n < 3:
        return float("nan")
    m = sum(xs) / n
    e = [x - m for x in xs]
    var = sum(v * v for v in e) / n
    for L in range(1, min(lags, n - 1) + 1):
        w = 1 - L / (lags + 1)
        var += 2 * w * sum(e[i] * e[i - L] for i in range(L, n)) / n
    return m / math.sqrt(var / n) if var > 0 else float("nan")


def summarise(by_day: dict[date, list[float]], h: int) -> dict:
    def stats(keys):
        xs = [sum(by_day[k]) / len(by_day[k]) for k in keys]
        if not xs:
            return {"days": 0}
        return {"days": len(xs), "events": sum(len(by_day[k]) for k in keys),
                "mean": sum(xs) / len(xs), "t": nw_t(xs, h - 1),
                "pos": 100 * sum(x > 0 for x in xs) / len(xs)}
    keys = sorted(by_day)
    full = stats(keys)
    train = stats([k for k in keys if k < HOLDOUT])
    hold = stats([k for k in keys if k >= HOLDOUT])
    ok = (full.get("mean", -1) > 0 and full.get("t", 0) >= 2.8 and train.get("mean", -1) > 0
          and hold.get("mean", -1) > 0 and hold.get("t", 0) >= 2.0)
    return {"full": full, "train": train, "holdout": hold, "established": ok}


def main(csv_path: str, bhav_dir: str) -> None:
    days, px = load_bhav(bhav_dir)
    idx_of = {d: i for i, d in enumerate(days)}
    print(f"sessions {len(days)}: {days[0]} .. {days[-1]}")

    # filings -> (symbol, E index) -> set of groups; query-only days ignored
    news: dict[tuple[str, int], set[str]] = defaultdict(set)
    n_rows = n_query = 0
    with open(csv_path, newline="", encoding="utf-8") as fh:
        for row in csv.reader(fh):
            sym, ts, cat = row[0].upper(), row[1], row[2]
            n_rows += 1
            g = category_group(cat)
            if g is None:
                n_query += 1
                continue
            try:
                when = datetime.fromtimestamp(float(ts), timezone.utc)
            except ValueError:
                continue
            e = event_session(when, days, idx_of)
            if e is not None:
                news[(sym, e)].add(g)
    # an event day needs filings coverage for itself and its no-news lookback
    first_e = min(e for (_, e) in news) + NONEWS_LOOKBACK
    news_days_by_sym: dict[str, set[int]] = defaultdict(set)
    for (sym, e) in news:
        news_days_by_sym[sym].add(e)
    print(f"filings {n_rows}, query filings ignored {n_query}, news stock-days {len(news)}, "
          f"events from {days[first_e]}")

    def bench_ret(i0: int, i1: int) -> float | None:
        b = px[days[i0]].get(BENCH)
        if not b or b["open"] <= 0:
            return None
        r = b["close"] / b["open"]
        for j in range(i0 + 1, i1 + 1):
            bj = px[days[j]].get(BENCH)
            if not bj or bj["prev_close"] <= 0:
                return None
            r *= bj["close"] / bj["prev_close"]
        return r - 1

    def stock_ret(sym: str, i0: int, i1: int) -> float | None:
        s = px[days[i0]].get(sym)
        if not s or s["open"] <= 0:
            return None
        r = s["close"] / s["open"]
        for j in range(i0 + 1, i1 + 1):
            sj = px[days[j]].get(sym)
            if not sj or sj["prev_close"] <= 0 or sj.get("series") != "EQ":
                return None
            r *= sj["close"] / sj["prev_close"]
        return r - 1

    # cells[(label, h)][entry_date] -> list of net excess returns (percent)
    cells: dict[tuple[str, int], dict[date, list[float]]] = defaultdict(lambda: defaultdict(list))
    maxh = max(HORIZONS)
    counted = 0
    for e in range(max(VALUE_LOOKBACK, first_e), len(days) - 1):
        dE = days[e]
        bE = px[dE].get(BENCH)
        if not bE or bE["prev_close"] <= 0:
            continue
        bench_day = bE["close"] / bE["prev_close"] - 1
        entry_i = e + 1
        for sym, s in px[dE].items():
            if s.get("series") != "EQ" or s["prev_close"] <= 0 or sym == BENCH:
                continue
            ar = s["close"] / s["prev_close"] - 1 - bench_day
            has_news = (sym, e) in news
            if not has_news and abs(ar) < abs(DOWN):
                continue                              # nothing to test
            nxt = px[days[entry_i]].get(sym)
            if not nxt or nxt.get("series") != "EQ" or nxt["open"] < MIN_PRICE or nxt["high"] == nxt["low"]:
                continue
            vals = [px[days[j]][sym]["close"] * px[days[j]][sym]["volume"]
                    for j in range(e - VALUE_LOOKBACK, e) if sym in px[days[j]]]
            if len(vals) < VALUE_LOOKBACK // 2 or sum(vals) / len(vals) < MIN_VALUE:
                continue
            nd = news_days_by_sym.get(sym, set())
            no_news = not any((e - k) in nd for k in range(0, NONEWS_LOOKBACK + 1))
            labels = []
            if has_news:
                gs = news[(sym, e)]
                if ar >= UP:
                    labels.append("NEWS_UP")
                elif ar <= DOWN:
                    labels.append("NEWS_DOWN")
                for g in gs:
                    labels.append(f"CAT_{g}")
                    if ar >= UP:
                        labels.append(f"CAT_{g}_UP")
                    elif ar <= DOWN:
                        labels.append(f"CAT_{g}_DOWN")
            elif no_news:
                if ar >= UP:
                    labels.append("NONEWS_UP")
                elif ar <= DOWN:
                    labels.append("NONEWS_DOWN")
            if not labels:
                continue
            counted += 1
            for h in HORIZONS:
                exit_i = e + h
                if exit_i >= len(days):
                    continue
                sr, br = stock_ret(sym, entry_i, exit_i), bench_ret(entry_i, exit_i)
                if sr is None or br is None:
                    continue
                net = 100 * (sr - br) - COST[h]
                for lab in labels:
                    cells[(lab, h)][days[entry_i]].append(net)
    print(f"stock-days tested {counted}\n")

    # H2 paired: NEWS_UP - NONEWS_UP per entry day
    for h in HORIZONS:
        a, b = cells[("NEWS_UP", h)], cells[("NONEWS_UP", h)]
        for d in set(a) & set(b):
            # both sides are already net of the same cost, so this is the gross gap
            cells[("H2_NEWSUP_MINUS_NONEWSUP", h)][d].append(
                sum(a[d]) / len(a[d]) - sum(b[d]) / len(b[d]))

    order = ["NEWS_UP", "H2_NEWSUP_MINUS_NONEWSUP", "CAT_ORDERS", "CAT_DEALS", "NONEWS_DOWN",
             "NEWS_DOWN", "NONEWS_UP", "CAT_RESULTS", "CAT_RESULTS_UP", "CAT_RESULTS_DOWN",
             "CAT_ORDERS_UP", "CAT_DEALS_UP", "CAT_OTHER", "CAT_OTHER_UP"]
    primary = {"NEWS_UP": "H1", "H2_NEWSUP_MINUS_NONEWSUP": "H2", "CAT_ORDERS": "H3",
               "CAT_DEALS": "H3", "NONEWS_DOWN": "H4"}
    out = {}
    print(f"{'cell':28} {'h':>2} {'days':>5} {'events':>7} {'net%':>7} {'t':>6} {'pos%':>5} | "
          f"{'train':>7} {'t':>6} | {'hold':>7} {'t':>6}  verdict")
    for lab in order:
        for h in HORIZONS:
            by_day = cells.get((lab, h))
            if not by_day:
                continue
            s = summarise(by_day, h)
            f, tr, ho = s["full"], s["train"], s["holdout"]
            tag = primary.get(lab, "") if h == 5 else ""
            verdict = "ESTABLISHED" if s["established"] else "not established"
            print(f"{(tag + ' ' if tag else '') + lab:28} {h:>2} {f['days']:>5} {f['events']:>7} "
                  f"{f['mean']:>7.3f} {f['t']:>6.2f} {f['pos']:>5.1f} | "
                  f"{tr.get('mean', float('nan')):>7.3f} {tr.get('t', float('nan')):>6.2f} | "
                  f"{ho.get('mean', float('nan')):>7.3f} {ho.get('t', float('nan')):>6.2f}  {verdict}")
            out[f"{lab}_h{h}"] = s
        print()
    with open(os.path.join(os.path.dirname(os.path.abspath(csv_path)), "filing_drift_results.json"), "w") as fh:
        json.dump(out, fh, default=str, indent=1)


if __name__ == "__main__":
    main(sys.argv[1], sys.argv[2])
