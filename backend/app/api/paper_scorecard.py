"""Paper-trading scorecard: one row per trading day, judged across days.

Why it exists: on Dec 18 two good days out of three after nine straight losing
days (Nov 24 - Dec 4) read as "it is improving". Individual trades on one day
share that day's tape, so a win rate or a run of good days says little; this
system's own rule (scanner grading.MIN_DAYS_FOR_A_CLAIM) is no verdict before
20 trading days, judged on the day-to-day spread, not the trade count.

Two books are kept apart:
  * session  - the backend paper sessions (trade_records.session_id set). Their
               pnl_pct is net of brokerage, exchange charges, GST and STT.
  * executor - the trade-executor's copies (session_id NULL). Its pnl_pct is
               the price move only, with no charges, and it sizes differently,
               so neither its percentages nor its rupees compare directly.
The exit comparison therefore pairs the same stock's trade in both books and
uses each one's price return (exit/entry - 1), before charges.

Read-only and login-gated. Nothing that trades reads it.
"""
from __future__ import annotations

import math
import statistics
import time
from collections import defaultdict
from datetime import date, datetime, timedelta, timezone
from typing import Any, Iterable

import httpx
from fastapi import APIRouter, Depends, HTTPException, Query

from app.api.auth import get_current_user
from app.utils.elk_logger import get_logger
from app.utils.market_calendar import is_trading_day

logger = get_logger(__name__)
router = APIRouter()

IST = timezone(timedelta(hours=5, minutes=30))
# Same bars as the scanner's grading (stock-scanner/app/workers/grading.py).
MIN_DAYS_FOR_A_CLAIM = 20
T_ESTABLISHED = 2.8
# Paper sessions square off by 15:20; after 15:30 a day's book is final.
DAY_FINAL_AT = (15, 30)

_NIFTY_URL = "https://query1.finance.yahoo.com/v8/finance/chart/%5ENSEI"
_NIFTY_TTL_S = 600
_nifty_cache: dict[str, Any] = {"at": 0.0, "range": "", "data": {}}


def cluster_t(values: Iterable[float | None]) -> dict[str, Any]:
    """t-statistic across DAYS with the sample size first; refuses to overclaim."""
    vals = [float(v) for v in values if v is not None]
    n = len(vals)
    if n == 0:
        return {"n_days": 0, "mean": None, "t": None, "pct_days_positive": None, "verdict": "no data"}
    mean = statistics.fmean(vals)
    t = None
    if n >= 2:
        sd = statistics.stdev(vals)
        if sd > 0:
            t = mean / (sd / math.sqrt(n))
    if n < MIN_DAYS_FOR_A_CLAIM:
        verdict = f"insufficient sample ({n} day{'s' if n != 1 else ''} of {MIN_DAYS_FOR_A_CLAIM})"
    elif t is None:
        verdict = "no variance"
    elif t >= T_ESTABLISHED:
        verdict = "established positive"
    elif t <= -T_ESTABLISHED:
        verdict = "established negative"
    else:
        verdict = "no effect"
    return {"n_days": n, "mean": round(mean, 4), "t": round(t, 2) if t is not None else None,
            "pct_days_positive": round(100.0 * sum(v > 0 for v in vals) / n, 1), "verdict": verdict}


def _price_ret(r: dict) -> float | None:
    e, x = r.get("entry_price"), r.get("exit_price")
    if not e or x is None or e <= 0:
        return None
    return (x / e - 1) * 100


def _book(trades: list[dict]) -> dict[str, Any]:
    closed = [t for t in trades if t["closed"] is not None and t["pnl_pct"] is not None]
    prets = [p for p in (_price_ret(t) for t in closed) if p is not None]
    return {
        "n": len(closed),
        "open": len(trades) - len(closed),
        "wins": sum((t["pnl_abs"] or 0) > 0 for t in closed),
        "pnl_abs": round(sum(t["pnl_abs"] or 0 for t in closed), 2),
        "avg_pct": round(statistics.fmean(t["pnl_pct"] for t in closed), 3) if closed else None,
        "avg_price_ret": round(statistics.fmean(prets), 3) if prets else None,
    }


def _exit_gap(trades: list[dict]) -> tuple[float | None, int]:
    """One day's session-minus-executor price return over the SAME trades.

    Pairs each executor trade with the session trade on the same symbol (in
    opening order), since the executor copies only some of a day's entries;
    comparing whole-book averages would compare different stocks."""
    sess = defaultdict(list)
    for t in trades:
        if t["book"] == "session" and t["closed"] is not None and _price_ret(t) is not None:
            sess[t["symbol"]].append(t)
    gaps = []
    for t in trades:
        if t["book"] == "executor" and t["closed"] is not None and _price_ret(t) is not None and sess[t["symbol"]]:
            gaps.append(_price_ret(sess[t["symbol"]].pop(0)) - _price_ret(t))
    return (statistics.fmean(gaps) if gaps else None), len(gaps)


def build_scorecard(rows: list[dict], nifty: dict[str, float], today: str, day_final: bool) -> dict:
    """Pure: trade rows -> per-day books and the across-days summary.

    rows: day (IST yyyy-mm-dd), book ('session'|'executor'), symbol, opened
    (HH:MM), closed (HH:MM or None), pnl_pct (percent), pnl_abs, entry_price,
    exit_price, exit_reason. nifty: day -> Nifty 50 open-to-close %.
    """
    by_day: dict[str, list[dict]] = defaultdict(list)
    skipped: set[str] = set()
    for r in rows:
        if is_trading_day(r["day"]):
            by_day[r["day"]].append(r)
        else:
            skipped.add(r["day"])   # e.g. Nov 24: a holiday session replaying the prior tape

    days = []
    for d in sorted(by_day):
        trades = sorted(by_day[d], key=lambda t: (t["opened"], t["symbol"], t["book"]))
        sess = _book([t for t in trades if t["book"] == "session"])
        exe = _book([t for t in trades if t["book"] == "executor"])
        gap, pairs = _exit_gap(trades)
        days.append({
            "day": d,
            "final": d < today or (d == today and day_final),
            "nifty_o2c": nifty.get(d),
            "session": sess,
            "executor": exe,
            "exit_gap": round(gap, 3) if gap is not None else None,
            "exit_pairs": pairs,
            "trades": [{k: t[k] for k in ("book", "symbol", "opened", "closed", "pnl_pct", "pnl_abs",
                                          "entry_price", "exit_price", "exit_reason")} for t in trades],
        })

    final = [d for d in days if d["final"] and d["session"]["n"] > 0]
    closed_sess = [t for d in final for t in d["trades"]
                   if t["book"] == "session" and t["closed"] is not None and t["pnl_pct"] is not None]

    reasons: dict[str, list[dict]] = defaultdict(list)
    for t in closed_sess:
        reasons[t["exit_reason"] or "unknown"].append(t)
    by_reason = sorted(({
        "reason": k, "n": len(v), "wins": sum((t["pnl_abs"] or 0) > 0 for t in v),
        "avg_pct": round(statistics.fmean(t["pnl_pct"] for t in v), 3),
        "pnl_abs": round(sum(t["pnl_abs"] or 0 for t in v), 2),
    } for k, v in reasons.items()), key=lambda r: -r["n"])

    n_tr = len(closed_sess)
    summary = {
        "n_days": len(final),
        "trades": n_tr,
        "wins": sum((t["pnl_abs"] or 0) > 0 for t in closed_sess),
        "pnl_abs": round(sum(t["pnl_abs"] or 0 for t in closed_sess), 2),
        "days_positive": sum(d["session"]["pnl_abs"] > 0 for d in final),
        # The verdicts. Each day is one observation.
        "per_trade_net": cluster_t(d["session"]["avg_pct"] for d in final),
        "rupees_per_day": cluster_t(d["session"]["pnl_abs"] for d in final),
        "session_minus_executor_exits": cluster_t(d["exit_gap"] for d in final),
        "exit_pairs": sum(d["exit_pairs"] for d in final),
        "by_exit_reason": by_reason,
        "skipped_non_trading_days": sorted(skipped),
        "min_days": MIN_DAYS_FOR_A_CLAIM,
        "t_established": T_ESTABLISHED,
    }
    return {"as_of": today, "summary": summary, "days": days}


def parse_nifty(chart: dict) -> dict[str, float]:
    """Yahoo daily chart -> {IST day: open-to-close %}."""
    try:
        res = chart["chart"]["result"][0]
        q = res["indicators"]["quote"][0]
        out = {}
        for ts, o, c in zip(res["timestamp"], q["open"], q["close"]):
            if o and c:
                out[datetime.fromtimestamp(ts, IST).date().isoformat()] = round((c / o - 1) * 100, 3)
        return out
    except (KeyError, IndexError, TypeError, ValueError):
        return {}


async def _nifty(since: date) -> dict[str, float]:
    span = (date.today() - since).days
    rng = "3mo" if span <= 85 else "6mo" if span <= 175 else "1y"
    now = time.monotonic()
    if _nifty_cache["data"] and _nifty_cache["range"] == rng and now - _nifty_cache["at"] < _NIFTY_TTL_S:
        return _nifty_cache["data"]
    try:
        async with httpx.AsyncClient(timeout=8.0, headers={"User-Agent": "Mozilla/5.0"}) as c:
            r = await c.get(_NIFTY_URL, params={"range": rng, "interval": "1d"})
            r.raise_for_status()
            data = parse_nifty(r.json())
    except (httpx.HTTPError, ValueError) as e:
        logger.warning("paper scorecard: Nifty history unavailable: %s", e)
        return _nifty_cache["data"]     # stale beats none; empty on first failure
    if data:
        _nifty_cache.update(at=now, range=rng, data=data)
    return data


_SQL = """
SELECT to_char(timestamp_open AT TIME ZONE 'Asia/Kolkata', 'YYYY-MM-DD') AS day,
       CASE WHEN session_id IS NOT NULL THEN 'session' ELSE 'executor' END AS book,
       symbol,
       to_char(timestamp_open AT TIME ZONE 'Asia/Kolkata', 'HH24:MI') AS opened,
       to_char(timestamp_close AT TIME ZONE 'Asia/Kolkata', 'HH24:MI') AS closed,
       pnl_pct * 100 AS pnl_pct, pnl_abs, entry_price, exit_price,
       market_context->>'exit_reason' AS exit_reason
FROM trade_records
WHERE trade_source = 'PAPER' AND timestamp_open >= :since
ORDER BY timestamp_open
"""


@router.get("")
async def paper_scorecard(days: int = Query(90, ge=5, le=365), _user: dict = Depends(get_current_user)):
    """Per-day paper results for the last `days` calendar days, plus the across-days verdicts."""
    from sqlalchemy import text
    from app.database.postgres import engine

    now = datetime.now(IST)
    since = (now - timedelta(days=days)).date()
    if engine is None:
        raise HTTPException(503, "The database is not connected")
    try:
        async with engine.connect() as conn:
            res = await conn.execute(text(_SQL), {"since": datetime(since.year, since.month, since.day, tzinfo=IST)})
            rows = [dict(r._mapping) for r in res]
    except Exception as e:
        logger.warning("paper scorecard query failed: %s: %s", type(e).__name__, e)
        raise HTTPException(503, "Could not read paper trades")
    for r in rows:
        for k in ("pnl_pct", "pnl_abs", "entry_price", "exit_price"):
            if r[k] is not None:
                r[k] = round(float(r[k]), 4)
    nifty = await _nifty(since)
    today = now.date().isoformat()
    data = build_scorecard(rows, nifty, today, (now.hour, now.minute) >= DAY_FINAL_AT)
    data["since"] = since.isoformat()
    data["nifty_available"] = bool(nifty)
    return {"status": "success", "data": data}
