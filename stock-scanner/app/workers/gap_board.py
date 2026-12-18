"""Opening gap board: the day's largest gap-downs and gap-ups, built from the
NSE pre-open auction before the market opens, labelled with the filings and
news known by then, and graded against the official open and close.

Why this board. Opening gaps are the one selection effect in this system that
survived a holdout: over 474 sessions the top-10 gap-downs rose +0.56%/day
open-to-close net of cost (t 3.5, every half-year positive) and the top-10
gap-ups fell -1.40%/day. The news label tests a published refinement (Chan
2003): moves with news continue, moves without news reverse.

SHADOW ONLY. The board is recorded and graded next to what paper trading
does; it changes nothing that trades. A rule earns influence only after its
graded record clears the same bar as promotions (grading.MIN_DAYS_FOR_A_CLAIM
days, |t| >= grading.T_ESTABLISHED, day-clustered).

Filters are the study's, unchanged: EQ series, open >= Rs 30, average volume
of the previous 5 sessions >= 300k, |gap| < 19.5% (a circuit-locked open is
untradeable). One addition for the live board only: the pre-open auction must
have matched at least MIN_AUCTION_VALUE rupees, because an auction that
matched one share produces a meaningless "gap".
"""
from __future__ import annotations

import statistics
from typing import Any

from .grading import cluster_t

MIN_PRICE = 30.0
MIN_AVG_VOLUME = 300_000
CIRCUIT_GAP_PCT = 19.5
TOP_N = 10
MIN_AUCTION_VALUE = 100_000.0      # rupees matched in the pre-open auction
COST_PCT = 0.225                   # per trade: 0.125 round trip + 0.10 open-fill penalty
# The first entry an order can realistically get: the open of the 09:20
# 5-minute bar. The official open is an auction print nobody fills at, and on
# research_gap_bars (52 days to Dec 17) the gap-up filing split measured at
# the open (+1.13 pp, t 2.45) was gone by 09:20 (-0.07). Every grade carries
# both, and the 09:20 one is what a tradeable rule must clear. Same cost,
# conservatively, though a 09:20 fill pays no auction penalty.
ENTRY_TIME = "09:20"
RESULTS_KEYS = ("financial result", "integrated filing", "outcome of board meeting")


def parse_preopen(payload: Any) -> list[dict]:
    """NSE /api/market-data-pre-open?key=ALL -> EQ rows with an auction price."""
    out = []
    rows = payload.get("data") if isinstance(payload, dict) else None
    for row in rows if isinstance(rows, list) else []:
        m = row.get("metadata") if isinstance(row, dict) else None
        if not isinstance(m, dict):
            continue
        if m.get("series") != "EQ":
            continue
        try:
            iep, pc = float(m.get("iep") or 0), float(m.get("previousClose") or 0)
            qty = float(m.get("finalQuantity") or 0)
        except (TypeError, ValueError):
            continue
        if iep > 0 and pc > 0 and m.get("symbol"):
            out.append({"symbol": str(m["symbol"]).upper(), "iep": iep, "prev_close": pc,
                        "auction_qty": qty})
    return out


def avg_volumes(history: list[dict]) -> dict[str, float]:
    """{symbol: mean volume} over the given bhavcopy sessions (needs >= 3)."""
    vols: dict[str, list[float]] = {}
    for day in history:
        for sym, b in day.items():
            vols.setdefault(sym, []).append(float(b.get("volume") or 0))
    return {s: sum(v) / len(v) for s, v in vols.items() if len(v) >= 3}


def build_board(preopen: list[dict], avg_vol: dict[str, float], n: int = TOP_N) -> dict:
    """Rank the eligible stocks by auction gap. Pure."""
    eligible = []
    for r in preopen:
        o, pc = r["iep"], r["prev_close"]
        if o < MIN_PRICE or avg_vol.get(r["symbol"], 0.0) < MIN_AVG_VOLUME:
            continue
        if r.get("auction_qty", 0) * o < MIN_AUCTION_VALUE:
            continue
        gap = (o / pc - 1) * 100
        if abs(gap) >= CIRCUIT_GAP_PCT:
            continue
        eligible.append({"symbol": r["symbol"], "gap_pct": round(gap, 2), "iep": o,
                         "prev_close": pc, "avg_volume": int(avg_vol[r["symbol"]])})
    downs = sorted((e for e in eligible if e["gap_pct"] < 0), key=lambda e: (e["gap_pct"], e["symbol"]))
    ups = sorted((e for e in eligible if e["gap_pct"] > 0), key=lambda e: (-e["gap_pct"], e["symbol"]))
    return {"gap_down": downs[:n], "gap_up": ups[:n], "eligible": len(eligible),
            "eligible_symbols": sorted(e["symbol"] for e in eligible)}


def label(board: dict, filings: dict[str, list], facts: dict[str, list],
          unread: dict[str, int] | None = None) -> dict:
    """Attach what was known before the open. `filings` is the study's label
    (non-routine NSE announcements); `facts` are the LLM's extractions;
    `unread` counts filings the LLM has still to read, per stock."""
    for bucket in ("gap_down", "gap_up"):
        for e in board[bucket]:
            f = filings.get(e["symbol"], [])
            e["has_filing"] = bool(f)
            e["has_results"] = any(x.get("results") for x in f)
            e["filings"] = [{k: x.get(k) for k in ("category", "at", "url", "summary", "event_type",
                                                   "direction", "materiality")} for x in f][:5]
            e["news"] = [{k: x.get(k) for k in ("event_type", "direction", "materiality", "summary",
                                                "known_at", "source", "method", "title", "url")}
                         for x in sorted(facts.get(e["symbol"], []),      # deals last, so they
                                         key=lambda x: x.get("event_type") == "block_bulk_deal")][:5]  # cannot crowd out news
            e["unread"] = int((unread or {}).get(e["symbol"], 0))
    board["unread"] = sum(e["unread"] for b in ("gap_down", "gap_up") for e in board[b])
    return board


def grade_day(board: dict, bhav: dict[str, dict],
              entry: dict[str, float] | None = None) -> dict | None:
    """Score one board against the official bhavcopy. None if the bhavcopy
    is missing. The field (control) is every eligible stock's open-to-close.

    `entry` maps symbols to their ENTRY_TIME price (the 09:20 bar's open);
    rows with one also get `o2c_920`, the return from 09:20 to the close."""
    entry = entry or {}
    def o2c(sym):
        b = bhav.get(sym)
        if not b or b.get("open", 0) <= 0:
            return None
        return (b["close"] / b["open"] - 1) * 100

    field = [x for x in (o2c(s) for s in board.get("eligible_symbols", [])) if x is not None]
    if not bhav or len(field) < 50:
        return None
    mkt = statistics.fmean(field)
    graded: dict[str, list] = {}
    for bucket in ("gap_down", "gap_up"):
        rows = []
        for e in board.get(bucket, []):
            r = o2c(e["symbol"])
            if r is None:
                continue
            b = bhav[e["symbol"]]
            rows.append({"symbol": e["symbol"], "gap_pct": e["gap_pct"],
                         "official_gap_pct": round((b["open"] / b["prev_close"] - 1) * 100, 2),
                         "open": b["open"], "close": b["close"],
                         "o2c": round(r, 3), "lift": round(r - mkt, 3),
                         "has_filing": e.get("has_filing", False),
                         "has_results": e.get("has_results", False)})
            p = entry.get(e["symbol"])
            if p and p > 0:
                rows[-1].update(entry_920=round(p, 2),
                                o2c_920=round((b["close"] / p - 1) * 100, 3))
        graded[bucket] = rows
    off_down, off_up = official_top(board.get("eligible_symbols", []), bhav)
    pre_down = {e["symbol"] for e in board.get("gap_down", [])}
    pre_up = {e["symbol"] for e in board.get("gap_up", [])}
    return {"mkt_o2c": round(mkt, 3), "field_n": len(field), **graded,
            "entry_920_n": sum("o2c_920" in r for rows in graded.values() for r in rows),
            "fidelity": {"gap_down": len(pre_down & off_down), "gap_up": len(pre_up & off_up),
                         "of": TOP_N}}


def official_top(symbols: list[str], bhav: dict[str, dict], n: int = TOP_N) -> tuple[set, set]:
    """Top-n gap-downs and gap-ups by the OFFICIAL open — what the pre-open
    board was trying to predict. Same circuit filter as the board."""
    gaps = []
    for s in symbols:
        b = bhav.get(s)
        if b and b.get("prev_close", 0) > 0 and b.get("open", 0) > 0:
            g = (b["open"] / b["prev_close"] - 1) * 100
            if abs(g) < CIRCUIT_GAP_PCT:
                gaps.append((g, s))
    gaps.sort()
    return ({s for g, s in gaps if g < 0}.intersection(s for g, s in gaps[:n]),
            {s for g, s in gaps if g > 0}.intersection(s for g, s in gaps[::-1][:n]))


def _portfolio(day: dict, bucket: str, keep, key: str = "o2c") -> float:
    picks = [r[key] - COST_PCT for r in day.get(bucket, []) if keep(r) and key in r]
    return statistics.fmean(picks) if picks else 0.0      # nothing to buy = cash


def _paired(rows: list[dict], bucket: str, key: str) -> list[float]:
    out = []
    for d in rows:
        yes = [r[key] for r in d[bucket] if r["has_filing"] and key in r]
        no = [r[key] for r in d[bucket] if not r["has_filing"] and key in r]
        if yes and no:
            out.append(statistics.fmean(yes) - statistics.fmean(no))
    return out


def aggregate(days: list[dict]) -> dict:
    """Day-clustered verdicts over graded boards."""
    out: dict[str, Any] = {"n_days": len(days)}
    for bucket in ("gap_down", "gap_up"):
        rows = [d for d in days if d.get(bucket)]
        paired = _paired(rows, bucket, "o2c")
        # 09:20 figures only over days whose 09:20 prices were fetched, so a
        # day Yahoo could not price is left out rather than counted as cash.
        rows920 = [d for d in rows if any("o2c_920" in r for r in d[bucket])]
        out[bucket] = {
            "portfolio_net_all": cluster_t(_portfolio(d, bucket, lambda r: True) for d in rows),
            "portfolio_net_no_filing": cluster_t(_portfolio(d, bucket, lambda r: not r["has_filing"]) for d in rows),
            "lift_vs_field": cluster_t(statistics.fmean(r["lift"] for r in d[bucket]) for d in rows),
            "filing_minus_no_filing": cluster_t(paired),
            "mean_fidelity": round(statistics.fmean(d["fidelity"][bucket] for d in rows), 2) if rows else None,
            "portfolio_net_all_920": cluster_t(
                _portfolio(d, bucket, lambda r: True, "o2c_920") for d in rows920),
            "portfolio_net_no_filing_920": cluster_t(
                _portfolio(d, bucket, lambda r: not r["has_filing"], "o2c_920") for d in rows920),
            "filing_minus_no_filing_920": cluster_t(_paired(rows920, bucket, "o2c_920")),
        }
    return out
