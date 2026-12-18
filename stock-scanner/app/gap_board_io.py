"""I/O and schedule for the opening gap board (logic lives in workers/gap_board.py).

09:09 IST  preliminary board from the pre-open auction (order entry closes 09:08)
09:15 IST  final board, labels refreshed to the open
18:30+     grade every ungraded board of the last 10 days against the bhavcopy,
           with each stock's 09:20 price from Yahoo's 5-minute bars

Bhavcopies are read from, and written to, the backend's Redis cache
(research:bhavcopy:v2:{day}) so the two services never download a day twice.
SHADOW ONLY: nothing here touches paper trading.
"""
from __future__ import annotations

import asyncio
import csv
import io
import json
import logging
import os
import zipfile
from datetime import date, datetime, time as dtime, timedelta

import httpx

from .scanner import IST, _UA, _YAHOO, _get_redis
from .workers import gap_board as gb

logger = logging.getLogger("stock-scanner.gap_board")

NEWS_URL = os.getenv("NEWS_SERVICE_URL", "http://news-service:8017")
_NSE = "https://www.nseindia.com"
_HEAD = {"User-Agent": ("Mozilla/5.0 (Windows NT 10.0; Win64; x64) AppleWebKit/537.36 "
                        "(KHTML, like Gecko) Chrome/120 Safari/537.36"),
         "Accept": "application/json, */*", "Referer": _NSE + "/"}
_BHAV_URL = "https://nsearchives.nseindia.com/content/cm/BhavCopy_NSE_CM_0_0_0_{ymd}_F_0000.csv.zip"
_BHAV_KEY = "research:bhavcopy:v2:{d}"
_BHAV_TTL, _BHAV_MISS_TTL = 120 * 86400, 6 * 3600
_BOARD_KEY = "ai_engine:gap_board:{d}"
_LATEST_KEY = "ai_engine:gap_board:latest"
_GRADED_KEY = "ai_engine:gap_board:graded"          # hash: day -> graded json

_state: dict = {"built": {}, "graded_at": None, "last_error": None}


async def _preopen() -> tuple[dict | None, str]:
    async with httpx.AsyncClient(timeout=20, follow_redirects=True, headers=_HEAD) as c:
        try:
            await c.get(_NSE + "/")
        except Exception:
            pass
        r = await c.get(_NSE + "/api/market-data-pre-open?key=ALL")
        if r.status_code != 200:
            return None, f"pre-open HTTP {r.status_code}"
        return r.json(), ""


def _parse_bhav_zip(content: bytes) -> dict:
    z = zipfile.ZipFile(io.BytesIO(content))
    out = {}
    for row in csv.DictReader(io.TextIOWrapper(z.open(z.namelist()[0]), encoding="utf-8")):
        if row.get("SctySrs") != "EQ":
            continue
        try:
            out[row["TckrSymb"].upper()] = {
                "open": float(row["OpnPric"]), "prev_close": float(row["PrvsClsgPric"]),
                "high": float(row["HghPric"]), "low": float(row["LwPric"]),
                "close": float(row["ClsPric"]), "volume": float(row["TtlTradgVol"])}
        except (KeyError, TypeError, ValueError):
            continue
    return out


async def bhavcopy(day: date) -> dict | None:
    rc = await _get_redis()
    raw = await rc.get(_BHAV_KEY.format(d=day))
    if raw is not None:
        return json.loads(raw) or None
    data = None
    try:
        async with httpx.AsyncClient(timeout=30, follow_redirects=True,
                                     headers={"User-Agent": "Mozilla/5.0", "Referer": _NSE + "/"}) as c:
            r = await c.get(_BHAV_URL.format(ymd=day.strftime("%Y%m%d")))
        if r.status_code == 200 and r.content.startswith(b"PK"):
            data = _parse_bhav_zip(r.content)
    except Exception as e:
        logger.info("bhavcopy %s download failed: %s", day, e)
        return None                       # network trouble: do not cache a miss
    if data:
        await rc.set(_BHAV_KEY.format(d=day), json.dumps(data), ex=_BHAV_TTL)
    elif day < datetime.now(IST).date() - timedelta(days=1):
        # A missing file for a recent day may just be unpublished yet: only
        # older misses (holidays) are remembered.
        await rc.set(_BHAV_KEY.format(d=day), "{}", ex=_BHAV_MISS_TTL)
    return data


def bar_open_at(chart: dict, day: date, hhmm: str) -> float | None:
    """Open of the 5-minute bar starting at `hhmm` IST on `day`, from a Yahoo
    chart response. None when that bar is missing or unpriced."""
    try:
        res = chart["chart"]["result"][0]
        opens = res["indicators"]["quote"][0]["open"]
        stamps = res["timestamp"]
    except (KeyError, IndexError, TypeError):
        return None
    h, m = (int(x) for x in hhmm.split(":"))
    want = int(datetime.combine(day, dtime(h, m), IST).timestamp())
    for t, o in zip(stamps, opens):
        if t == want:
            return float(o) if o and o > 0 else None
    return None


async def entry_prices(day: date, symbols: list[str], hhmm: str = gb.ENTRY_TIME) -> dict[str, float]:
    """{symbol: open of its `hhmm` 5-minute bar}. Yahoo keeps 5-minute bars for
    about 60 days, which covers the 10-day grading window. A symbol Yahoo cannot
    price is left out; the grade then simply lacks its 09:20 figure."""
    p1 = int(datetime.combine(day, dtime(9, 15), IST).timestamp())
    p2 = int(datetime.combine(day, dtime(15, 35), IST).timestamp())
    sem = asyncio.Semaphore(4)
    out: dict[str, float] = {}

    async def one(c: httpx.AsyncClient, sym: str) -> None:
        async with sem:
            try:
                r = await c.get(_YAHOO + f"{sym}.NS", headers=_UA, params={
                    "period1": p1, "period2": p2, "interval": "5m", "includePrePost": "false"})
                if r.status_code == 200:
                    p = bar_open_at(r.json(), day, hhmm)
                    if p:
                        out[sym] = p
            except (httpx.HTTPError, ValueError) as e:
                logger.info("09:20 price for %s on %s unavailable: %s", sym, day, e)

    async with httpx.AsyncClient(timeout=12, follow_redirects=True) as c:
        await asyncio.gather(*(one(c, s) for s in symbols))
    return out


async def _previous_sessions(day: date, k: int = 5) -> list[tuple[date, dict]]:
    out, d = [], day
    for _ in range(k * 3 + 6):
        d -= timedelta(days=1)
        if d.weekday() >= 5:
            continue
        b = await bhavcopy(d)
        if b:
            out.append((d, b))
            if len(out) == k:
                break
    return out


async def _labels(day: date, prev_session: date, cutoff: str) -> tuple[dict, dict, dict, bool]:
    """(filings, facts, unread, ok). ok is False when the news service could not answer:
    "we do not know" must never be recorded as "no filing"."""
    try:
        async with httpx.AsyncClient(timeout=20) as c:
            r = await c.get(f"{NEWS_URL}/catalysts", params={
                "day": str(day), "cutoff": cutoff, "min_materiality": 1,
                "prev_close": str(prev_session)})
            r.raise_for_status()
            j = r.json()
        return j.get("filings") or {}, j.get("catalysts") or {}, j.get("unread") or {}, "filings" in j
    except Exception as e:
        logger.warning("gap board: news-service labels unavailable: %s", e)
        return {}, {}, {}, False


async def _save(board: dict) -> None:
    """Store the board under its day, and as latest unless a newer one exists."""
    rc = await _get_redis()
    blob = json.dumps(board)
    await rc.set(_BOARD_KEY.format(d=board["day"]), blob, ex=30 * 86400)
    newest = await latest()
    if not newest or newest["day"] <= board["day"]:
        await rc.set(_LATEST_KEY, blob, ex=30 * 86400)


async def _read_first(boards: list[dict]) -> None:
    """Ask the news service to read these boards' filings before its backlog."""
    syms = sorted({e["symbol"] for d in boards for b in ("gap_down", "gap_up")
                   for e in d[b] if e.get("unread")})[:50]
    if not syms:
        return
    try:
        async with httpx.AsyncClient(timeout=10) as c:
            (await c.post(f"{NEWS_URL}/prioritise", json={"symbols": syms})).raise_for_status()
    except Exception as e:
        logger.warning("gap board: could not prioritise filings: %s", e)


async def relabel(board: dict) -> bool:
    """Re-read the labels for the board's own pre-open window. Filings carry
    exchange timestamps, so reading the window later adds no lookahead; what
    changes is that the LLM has had time to read them."""
    filings, facts, unread, ok = await _labels(date.fromisoformat(board["day"]),
                                               date.fromisoformat(board["prev_session"]),
                                               board.get("labels_to") or "09:15")
    if not ok:
        return False
    was_waiting = bool(board.get("unread")) or not board.get("labelled")
    gb.label(board, filings, facts, unread)
    board["labelled"] = True
    if was_waiting and not board["unread"]:
        board["read_at"] = datetime.now(IST).isoformat(timespec="seconds")
    await _save(board)
    return True


async def build(final: bool = False) -> dict:
    """Build today's board from the pre-open auction and store it."""
    now = datetime.now(IST)
    payload, err = await _preopen()
    if payload is None:
        return {"status": "error", "error": err}
    try:
        ts = datetime.strptime(str(payload.get("timestamp")), "%d-%b-%Y %H:%M:%S")
    except ValueError:
        return {"status": "error", "error": f"unreadable pre-open timestamp {payload.get('timestamp')!r}"}
    if ts.date() != now.date():
        return {"status": "stale", "preopen_date": str(ts.date())}   # holiday or not yet run
    prev = await _previous_sessions(now.date())
    if len(prev) < 3:
        return {"status": "error", "error": f"only {len(prev)} previous bhavcopies available"}
    board = gb.build_board(gb.parse_preopen(payload), gb.avg_volumes([b for _, b in prev]))
    cutoff = min(now.strftime("%H:%M"), "09:15")
    filings, facts, unread, labelled = await _labels(now.date(), prev[0][0], cutoff)
    gb.label(board, filings, facts, unread)
    board.update({"day": str(now.date()), "built_at": now.isoformat(timespec="seconds"),
                  "preopen_at": ts.strftime("%H:%M:%S"), "final": final,
                  "prev_session": str(prev[0][0]), "labels_to": cutoff,
                  "labelled": labelled})
    await _save(board)
    await _read_first([board])
    logger.info("gap board %s: %d eligible, downs=%s ups=%s",
                "final" if final else "prelim", board["eligible"],
                [e["symbol"] for e in board["gap_down"]], [e["symbol"] for e in board["gap_up"]])
    return {"status": "ok", "board": board}


async def grade_pending(days_back: int = 10) -> dict:
    rc = await _get_redis()
    done = []
    today = datetime.now(IST).date()
    for i in range(days_back + 1):
        d = today - timedelta(days=i)
        if await rc.hexists(_GRADED_KEY, str(d)):
            # Graded before 09:20 prices existed, or Yahoo failed that evening:
            # grade again to add them. Everything else in a grade is unchanged
            # by a regrade (same board, same bhavcopy).
            old = json.loads(await rc.hget(_GRADED_KEY, str(d)) or "{}")
            if old.get("entry_920_n"):
                continue
        raw = await rc.get(_BOARD_KEY.format(d=d))
        if not raw:
            continue
        if d == today and datetime.now(IST).time() < dtime(18, 0):
            continue                      # bhavcopy is published in the evening
        bhav = await bhavcopy(d)
        if not bhav:
            continue
        board = json.loads(raw)
        if not board.get("labelled"):
            # Built while the news service was down; ungraded until it answers.
            if not await relabel(board):
                _state["last_error"] = f"{d}: not graded, filing labels unavailable"
                continue
        syms = [e["symbol"] for b in ("gap_down", "gap_up") for e in board.get(b, [])]
        g = gb.grade_day(board, bhav, await entry_prices(d, syms))
        if g is None:
            continue
        g["day"] = str(d)
        await rc.hset(_GRADED_KEY, str(d), json.dumps(g))
        done.append(str(d))
    _state["graded_at"] = datetime.now(IST).isoformat(timespec="seconds")
    return {"graded": done}


async def board_for(day: str) -> dict | None:
    raw = await (await _get_redis()).get(_BOARD_KEY.format(d=day))
    return json.loads(raw) if raw else None


async def latest() -> dict | None:
    raw = await (await _get_redis()).get(_LATEST_KEY)
    return json.loads(raw) if raw else None


async def grades() -> dict:
    rows = await (await _get_redis()).hgetall(_GRADED_KEY)
    days = sorted((json.loads(v) for v in rows.values()), key=lambda d: d["day"])
    return {"summary": gb.aggregate(days), "days": days[-30:]}


async def gap_board_loop() -> None:
    """Prelim board at 09:09, final at 09:15, grading in the evening."""
    while True:
        try:
            now = datetime.now(IST)
            today = str(now.date())
            built = _state["built"].setdefault(today, set())
            if now.weekday() < 5:
                t = now.time()
                if dtime(9, 9) <= t < dtime(9, 30) and "prelim" not in built:
                    res = await build(final=False)
                    if res["status"] in ("ok", "stale"):
                        built.add("prelim")
                    _state["last_error"] = res.get("error")
                if dtime(9, 15) <= t < dtime(9, 45) and "final" not in built:
                    res = await build(final=True)
                    if res["status"] in ("ok", "stale"):
                        built.add("final")
                    _state["last_error"] = res.get("error")
            # Keep recent boards' labels current until the LLM has read every
            # filing on them.
            waiting = []
            for i in range(4):
                board = await board_for(str(now.date() - timedelta(days=i)))
                if board and (board.get("unread") or not board.get("labelled")):
                    await relabel(board)
                    waiting.append(board)
            await _read_first(waiting)
            if now.hour >= 18 and (_state["graded_at"] or "")[:13] != now.isoformat()[:13]:
                await grade_pending()
            for k in list(_state["built"]):
                if k != today:
                    del _state["built"][k]
        except asyncio.CancelledError:
            raise
        except Exception as e:
            _state["last_error"] = f"{type(e).__name__}: {e}"
            logger.exception("gap board loop iteration failed")
        await asyncio.sleep(60)


def state() -> dict:
    return {"built_today": sorted(next(iter(_state["built"].values()), set())),
            "graded_at": _state["graded_at"], "last_error": _state["last_error"]}
