"""news-service — collects Indian market news and exchange filings, extracts
per-stock facts with Claude Haiku or local Ollama, and serves them to the scanner.

INFORMATION ONLY: nothing here places, gates or sizes a trade. The scanner's
shadow board labels candidates with these facts and grades them, and a fact
type earns influence only after it is measured on held-out days.
"""
from __future__ import annotations

import asyncio
import os
import time
from contextlib import asynccontextmanager
from datetime import date, datetime, time as dtime, timedelta

import asyncpg
import redis.asyncio as aioredis
from fastapi import Body, FastAPI, HTTPException, Query

from app.elk_logger import get_logger, setup_logging

setup_logging()
logger = get_logger("news-service")

from app.cors import configure_cors  # noqa: E402
from . import extract  # noqa: E402
from .pipeline import DAILY_BUDGET_USD, Pipeline  # noqa: E402
from .sources import IST  # noqa: E402
from .store import VIEWS, Store  # noqa: E402

RSS_INTERVAL = int(os.getenv("NEWS_RSS_INTERVAL", "180"))
NSE_INTERVAL = int(os.getenv("NEWS_NSE_INTERVAL", "60"))
NSE_PREV_DAY_INTERVAL = 300   # yesterday barely changes; no need to re-read it every minute
DEALS_INTERVAL = int(os.getenv("NEWS_DEALS_INTERVAL", "1800"))
QUIET_MULTIPLIER = 5          # 22:00-07:00 IST: poll five times less often
RESULTS_KEYS = ("financial result", "integrated filing", "outcome of board meeting")

_tasks: list[asyncio.Task] = []
_pipe: Pipeline | None = None
_prev_day_read = 0.0


def _quiet_hours() -> bool:
    h = datetime.now(IST).hour
    return h >= 22 or h < 7


async def _loop(name: str, interval: int, fn):
    while True:
        try:
            await fn()
        except asyncio.CancelledError:
            raise
        except Exception:
            logger.exception("%s loop iteration failed", name)
        await asyncio.sleep(interval * (QUIET_MULTIPLIER if _quiet_hours() else 1))


async def _collect_nse():
    global _prev_day_read
    await _pipe.collect_nse()
    # Filings made after the close are dated the previous day; re-read it
    # through the early morning so nothing from last evening is missed.
    if datetime.now(IST).hour < 10 and time.time() - _prev_day_read >= NSE_PREV_DAY_INTERVAL:
        _prev_day_read = time.time()
        await _pipe.collect_nse(datetime.now(IST) - timedelta(days=1))


async def _work():
    await _pipe.run_rules()
    await _pipe.run_pdfs()
    await _pipe.run_text()


@asynccontextmanager
async def lifespan(app: FastAPI):
    global _pipe
    pool = await asyncpg.create_pool(
        host=os.getenv("POSTGRES_HOST", "postgres"), port=int(os.getenv("POSTGRES_PORT", "5432")),
        user=os.getenv("POSTGRES_USER", "stock_user"),
        password=os.getenv("POSTGRES_PASSWORD", "stock_password"),
        database=os.getenv("POSTGRES_DB", "stock_prediction_db"), min_size=1, max_size=4)
    store = Store(pool)
    await store.init()
    rc = aioredis.Redis(host=os.getenv("REDIS_HOST", "redis"), port=int(os.getenv("REDIS_PORT", "6379")),
                        decode_responses=True)
    _pipe = Pipeline(store, rc)
    logger.info("news-service starting: provider=%s claude=%s ollama=%s budget=$%.2f/day pdfs=%s",
                extract.PROVIDER, extract.anthropic_enabled() and extract.MODEL,
                extract.ollama_enabled() and f"{extract.OLLAMA_MODEL}@{extract.OLLAMA_URL}",
                DAILY_BUDGET_USD, os.getenv("NEWS_READ_PDFS", "1"))
    _tasks.extend([
        asyncio.create_task(_loop("rss", RSS_INTERVAL, _pipe.collect_rss)),
        asyncio.create_task(_loop("nse", NSE_INTERVAL, _collect_nse)),
        asyncio.create_task(_loop("deals", DEALS_INTERVAL, _pipe.collect_deals)),
        asyncio.create_task(_loop("extract", 15, _work)),
    ])
    yield
    for t in _tasks:
        t.cancel()
    await asyncio.gather(*_tasks, return_exceptions=True)
    await _pipe.aclose()
    await rc.aclose()
    await pool.close()


app = FastAPI(title="news-service", lifespan=lifespan)
configure_cors(app)


@app.get("/health")
async def health():
    spent = await _pipe.store.spent_today()
    failing = [k for k, v in _pipe.state["sources"].items()
               if v.get("fail", 0) and v.get("last_error_at", "") > v.get("last_ok", "")]
    provider = await _pipe.provider()
    return {"status": "ok", "service": "news-service", "llm": extract.llm_enabled(),
            "provider_now": provider,
            "model_now": extract.model_name(provider) if provider else None,
            "provider_setting": extract.PROVIDER, "spent_today_usd": round(spent, 4),
            "budget_usd": DAILY_BUDGET_USD, "budget_hit": _pipe.state["budget_hit"],
            "llm_blocked": _pipe.state.get("llm_blocked"),
            "pdfs_today": _pipe.state["pdfs_today"], "failing_sources": failing,
            "universe": len(_pipe.universe) if _pipe.universe else 0}


@app.get("/stats")
async def stats():
    return {**await _pipe.store.stats(), "sources": _pipe.state["sources"]}


@app.get("/feed")
async def feed(view: str = "important", hours: float = Query(24, gt=0, le=168),
               symbol: str | None = Query(None, max_length=20),
               direction: str | None = Query(None, pattern="^(positive|negative|neutral|mixed)$"),
               q: str | None = Query(None, max_length=80), limit: int = Query(100, ge=1, le=300)):
    """What the News page shows. Includes items the LLM has not read yet, so a
    reading backlog delays the labels but never hides the news."""
    if view not in VIEWS:
        raise HTTPException(400, f"view must be one of {', '.join(VIEWS)}")
    since = datetime.now(IST) - timedelta(hours=hours)
    items = await _pipe.store.feed(since, view, symbol.strip().upper() if symbol else None,
                                   direction, q.strip() if q else None, limit)
    provider = await _pipe.provider()
    src = _pipe.state["sources"]
    rss_ok = [v["last_ok"] for k, v in src.items() if not k.startswith("nse_") and v.get("last_ok")]
    return {"now": datetime.now(IST).isoformat(timespec="seconds"), "view": view, "items": items,
            "counts": await _pipe.store.feed_counts(since),
            "reader": extract.model_name(provider) if provider else None,
            "nse_checked_at": src.get("nse_ann", {}).get("last_ok"),
            "rss_checked_at": max(rss_ok, default=None),
            "nse_interval_s": NSE_INTERVAL * (QUIET_MULTIPLIER if _quiet_hours() else 1)}


@app.get("/facts")
async def facts(symbol: str | None = None, hours: float = Query(24, gt=0, le=24 * 400),
                min_materiality: int = Query(1, ge=1, le=5), limit: int = Query(200, le=2000)):
    since = datetime.now(IST) - timedelta(hours=hours)
    rows = await _pipe.store.facts_for(symbol.upper() if symbol else None, since, None,
                                       min_materiality, limit)
    return {"count": len(rows), "facts": rows}


def _prev_session_close(d: date) -> datetime:
    """15:30 IST on the previous weekday (holidays are not skipped; the window
    is only wider than needed on the day after one)."""
    p = d - timedelta(days=1)
    while p.weekday() >= 5:
        p -= timedelta(days=1)
    return datetime.combine(p, dtime(15, 30), IST)


@app.get("/catalysts")
async def catalysts(day: str | None = None, cutoff: str = "09:15",
                    min_materiality: int = Query(2, ge=1, le=5), prev_close: str | None = None):
    """Per-stock facts known between the previous session's close and
    `cutoff` on `day` — what a trader could have read before the open.
    Price recaps and routine filings are excluded: they are not catalysts.

    prev_close (YYYY-MM-DD) pins the previous session exactly; without it the
    previous weekday is assumed, which over-widens the window after a holiday."""
    try:
        d = date.fromisoformat(day) if day else datetime.now(IST).date()
        hh, mm = map(int, cutoff.split(":"))
    except ValueError:
        raise HTTPException(400, "day must be YYYY-MM-DD and cutoff HH:MM")
    until = datetime.combine(d, dtime(hh, mm), IST)
    since = _prev_session_close(d)
    if prev_close:
        try:
            since = datetime.combine(date.fromisoformat(prev_close), dtime(15, 30), IST)
        except ValueError:
            raise HTTPException(400, "prev_close must be YYYY-MM-DD")
    rows = await _pipe.store.facts_for(None, since, until, min_materiality, 5000)
    out: dict[str, list] = {}
    for r in rows:
        if r["event_type"] in ("price_recap", "routine") or r["novelty"] == "price_recap":
            continue
        out.setdefault(r["symbol"], []).append({
            "event_type": r["event_type"], "direction": r["direction"],
            "materiality": r["materiality"], "summary": r["fact_summary"],
            "known_at": r["known_at"].isoformat(), "source": r["source"], "method": r["method"],
            "confidence": r["confidence"], "title": r["title"], "url": r["url"]})
    # Non-routine NSE filings, by category alone — the same definition the
    # gap/news study used, and available even when the LLM is not.
    filings: dict[str, list] = {}
    unread: dict[str, int] = {}        # filings the LLM has still to read, per stock
    for f in await _pipe.store.nse_filings_between(since, until):
        if extract.nse_route(f["category"] or "") == "routine":
            continue
        if f["status"] == "pending":
            unread[f["symbol"]] = unread.get(f["symbol"], 0) + 1
        filings.setdefault(f["symbol"], []).append({
            "category": f["category"], "at": f["published_at"].isoformat(),
            "results": any(k in (f["category"] or "").lower() for k in RESULTS_KEYS),
            "url": f["attachment_url"],
            # What the LLM made of it, whatever event type it chose.
            **({k: f[v] for k, v in (("summary", "fact_summary"), ("event_type", "event_type"),
                                     ("direction", "direction"), ("materiality", "materiality"))}
               if (f["method"] or "").startswith("llm") else {})})
    return {"day": str(d), "window_from": since.isoformat(), "window_to": until.isoformat(),
            "symbols": len(out), "catalysts": out, "filings": filings, "unread": unread}


@app.post("/prioritise")
async def prioritise(symbols: list[str] = Body(..., embed=True, max_length=50)):
    """Read these stocks' filings before the rest of the queue, for the rest
    of the day. The scanner sends its gap board here at the open, when the
    local model is limited to one small batch a minute. Recent filings that a
    backfill parked as history are brought back so they get read too."""
    _pipe.prioritise(symbols)
    syms = _pipe.priority()
    moved = await _pipe.store.unpark(syms, datetime.now(IST) - timedelta(days=7))
    return {"priority": len(syms), "unparked": moved}


@app.post("/backfill/nse")
async def backfill_nse(start: str, end: str):
    """Ingest NSE announcements for past days (exchange timestamps make them
    usable for history). Boilerplate is classified by rule; everything else is
    parked (route hist_*) so history never drains the daily LLM budget."""
    try:
        a, b = date.fromisoformat(start), date.fromisoformat(end)
    except ValueError:
        raise HTTPException(400, "dates must be YYYY-MM-DD")
    if b < a or (b - a).days > 60:
        raise HTTPException(400, "range must be 0-60 days")
    total, d = 0, a
    while d <= b:
        if d.weekday() < 5:
            total += await _pipe.collect_nse(datetime.combine(d, dtime(12), IST), historical=True)
            await asyncio.sleep(1.0)       # be gentle with NSE
        d += timedelta(days=1)
    return {"new_items": total, "from": start, "to": end}
