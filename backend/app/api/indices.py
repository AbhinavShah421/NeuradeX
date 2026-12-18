"""Index quotes for the header ticker.

The ticker used to be six hard-coded numbers (NIFTY 23,643 on a day it traded
at 25,669). Five indices come from NSE's own /api/allIndices in one request;
SENSEX is a BSE index NSE does not publish, so it comes from Yahoo, about 15
minutes delayed, and is marked as such. When NSE fails, Yahoo stands in for
the other five too. An index no source can price is left out rather than
guessed. Cached for 20 seconds, so any number of open pages make at most
one upstream request each 20 seconds.
"""
from __future__ import annotations

import asyncio
import time
from datetime import datetime, timedelta, timezone

import httpx
from fastapi import APIRouter, Depends

from app.api.auth import get_current_user
from app.utils.elk_logger import get_logger

logger = get_logger(__name__)
router = APIRouter()

IST = timezone(timedelta(hours=5, minutes=30))
_UA = ("Mozilla/5.0 (Windows NT 10.0; Win64; x64) AppleWebKit/537.36 "
       "(KHTML, like Gecko) Chrome/131.0 Safari/537.36")
_NSE = "https://www.nseindia.com"
_YAHOO = "https://query1.finance.yahoo.com/v8/finance/chart/"
_TTL_S = 20.0

# (label shown, NSE allIndices name or None, Yahoo symbol)
INDICES: list[tuple[str, str | None, str]] = [
    ("NIFTY",      "NIFTY 50",                 "^NSEI"),
    ("SENSEX",     None,                       "^BSESN"),
    ("BANKNIFTY",  "NIFTY BANK",               "^NSEBANK"),
    ("MIDCPNIFTY", "NIFTY MIDCAP SELECT",      "NIFTY_MID_SELECT.NS"),
    ("FINNIFTY",   "NIFTY FINANCIAL SERVICES", "NIFTY_FIN_SERVICE.NS"),
    ("INDIAVIX",   "INDIA VIX",                "^INDIAVIX"),
]

_cache: tuple[float, dict] | None = None
_lock = asyncio.Lock()


def _num(v) -> float | None:
    try:
        f = float(str(v).replace(",", ""))
    except (TypeError, ValueError):
        return None
    return f if f == f else None          # NaN is not a price


def quote(last, prev) -> dict | None:
    """{last, change, pct} from a last price and the previous close."""
    last, prev = _num(last), _num(prev)
    if not last or last <= 0:
        return None
    if not prev or prev <= 0:
        return {"last": last, "change": None, "pct": None}
    change = last - prev
    return {"last": last, "change": round(change, 2), "pct": round(change / prev * 100, 2)}


def parse_nse(payload) -> dict[str, dict]:
    """{NSE index name: quote} from /api/allIndices."""
    out: dict[str, dict] = {}
    for row in (payload or {}).get("data") or []:
        q = quote(row.get("last"), row.get("previousClose"))
        if q and row.get("index"):
            out[row["index"]] = q
    return out


def parse_yahoo(payload) -> dict | None:
    """Quote, plus its exchange time, from a Yahoo chart response."""
    try:
        meta = payload["chart"]["result"][0]["meta"]
    except (KeyError, IndexError, TypeError):
        return None
    q = quote(meta.get("regularMarketPrice"),
              meta.get("chartPreviousClose") or meta.get("previousClose"))
    if q and meta.get("regularMarketTime"):
        q["at"] = datetime.fromtimestamp(meta["regularMarketTime"], IST).isoformat(timespec="seconds")
    return q


def assemble(nse: dict[str, dict], yahoo: dict[str, dict]) -> list[dict]:
    rows = []
    for label, nse_name, ysym in INDICES:
        q, source = (nse.get(nse_name), "nse") if nse_name else (None, None)
        if q is None and yahoo.get(ysym):
            q, source = yahoo[ysym], "yahoo"
        if q is None:
            continue
        rows.append({"name": label, "last": q["last"], "change": q["change"], "pct": q["pct"],
                     "source": source, "delayed": source == "yahoo",
                     **({"at": q["at"]} if q.get("at") else {})})
    return rows


async def _fetch_nse(client: httpx.AsyncClient) -> dict[str, dict]:
    try:
        await client.get(_NSE + "/")      # NSE's API wants the cookies its home page sets
        r = await client.get(_NSE + "/api/allIndices",
                             headers={"Accept": "application/json", "Referer": _NSE + "/"})
        r.raise_for_status()
        return parse_nse(r.json())
    except (httpx.HTTPError, ValueError) as e:
        logger.info("index quotes: NSE unavailable (%s), using Yahoo", type(e).__name__)
        return {}


async def _fetch_yahoo(client: httpx.AsyncClient, symbols: list[str]) -> dict[str, dict]:
    async def one(sym: str):
        try:
            r = await client.get(_YAHOO + sym, params={"interval": "1m", "range": "1d"})
            r.raise_for_status()
            return sym, parse_yahoo(r.json())
        except (httpx.HTTPError, ValueError):
            return sym, None
    return {s: q for s, q in await asyncio.gather(*(one(s) for s in symbols)) if q}


async def _load() -> dict:
    async with httpx.AsyncClient(timeout=8.0, follow_redirects=True,
                                 headers={"User-Agent": _UA}) as client:
        nse = await _fetch_nse(client)
        need = [y for _, n, y in INDICES if n is None or n not in nse]
        yahoo = await _fetch_yahoo(client, need) if need else {}
    return {"indices": assemble(nse, yahoo),
            "as_of": datetime.now(IST).isoformat(timespec="seconds")}


@router.get("")
async def indices(_user: dict = Depends(get_current_user)):
    global _cache
    if _cache and time.monotonic() - _cache[0] < _TTL_S:
        return {"status": "success", "data": _cache[1]}
    async with _lock:
        if not (_cache and time.monotonic() - _cache[0] < _TTL_S):
            data = await _load()
            # An empty answer is cached too, so an outage is not retried by
            # every open page at once; it clears on the next 20-second window.
            _cache = (time.monotonic(), data)
    return {"status": "success", "data": _cache[1]}
