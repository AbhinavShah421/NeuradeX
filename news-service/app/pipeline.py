"""Collect -> route -> extract -> store.

Routes:
  rule   boilerplate NSE filings and bulk/block deals (no LLM)
  text   headlines and NSE one-liners, batched to the LLM
  pdf    material NSE filings, the PDF read by the LLM (falls back to text)

LLM spend is capped per IST day (NEWS_DAILY_BUDGET_USD). When the cap is hit,
items stay pending and are picked up after midnight; collection never stops.
"""
from __future__ import annotations

import asyncio
import json
import logging
import os
import time
from datetime import datetime, time as dtime, timedelta

import httpx

from . import extract
from .sources import IST, RSS_FEEDS, NseClient, RawItem, fetch_rss
from .store import Store
from .symbols import Universe, parse_equity_list

logger = logging.getLogger("news-service.pipeline")

DAILY_BUDGET_USD = float(os.getenv("NEWS_DAILY_BUDGET_USD", "1.0"))
READ_PDFS = os.getenv("NEWS_READ_PDFS", "1") not in ("0", "false")
PDF_DAILY_CAP = int(os.getenv("NEWS_PDF_DAILY_CAP", "150"))
PDF_MAX_BYTES = int(float(os.getenv("NEWS_PDF_MAX_MB", "8")) * 1024 * 1024)
TEXT_BATCH = int(os.getenv("NEWS_TEXT_BATCH", "10"))
OLLAMA_BATCH = int(os.getenv("NEWS_OLLAMA_BATCH", "5"))
EQUITY_L_URL = "https://nsearchives.nseindia.com/content/equities/EQUITY_L.csv"


def route_for(it: RawItem) -> str:
    if it.source == "nse_deals":
        return "rule"
    if it.source == "nse_ann":
        r = extract.nse_route(it.category)
        if r == "routine":
            return "rule"
        if r == "pdf" and READ_PDFS and it.attachment_url.lower().endswith(".pdf"):
            return "pdf"
    return "text"


def park_route(route: str) -> str:
    """Backfilled history is parked away from the LLM: years of filings would
    otherwise consume the daily budget for months. Rules are free and still
    run; a study promotes only the parked items it needs (hist_text ->
    text, hist_pdf -> pdf)."""
    return route if route == "rule" else f"hist_{route}"


class Pipeline:
    def __init__(self, store: Store, redis_client):
        self.store = store
        self.redis = redis_client
        self.http = httpx.AsyncClient(timeout=20, follow_redirects=True)
        self.nse = NseClient(httpx)
        self.universe: Universe | None = None
        self.universe_loaded = 0.0
        self.state: dict = {"sources": {}, "workers": {}, "budget_hit": None, "pdfs_today": 0,
                            "pdf_day": None}

    # ── universe ─────────────────────────────────────────────────────────────
    async def ensure_universe(self) -> Universe:
        if self.universe is not None and time.time() - self.universe_loaded < 6 * 3600:
            return self.universe
        syms: dict[str, str] = {}
        try:   # the scanner's dated cache: no second NSE download
            day = datetime.now(IST)
            for back in range(0, 5):
                raw = await self.redis.get(f"ai_engine:scan_universe:{(day - timedelta(days=back)).date()}")
                if raw:
                    syms = json.loads(raw)
                    break
        except Exception:
            logger.debug("universe: redis read failed", exc_info=True)
        if len(syms) < 1000:
            try:
                r = await self.http.get(EQUITY_L_URL, headers={"User-Agent": "Mozilla/5.0"})
                r.raise_for_status()
                syms = parse_equity_list(r.text) or syms
            except Exception:
                logger.warning("universe: EQUITY_L download failed", exc_info=True)
        if syms:
            self.universe = Universe(syms)
            self.universe_loaded = time.time()
            logger.info("universe loaded: %d symbols", len(self.universe))
        if self.universe is None:
            raise RuntimeError("no NSE universe available")
        return self.universe

    # ── collection ───────────────────────────────────────────────────────────
    def _mark(self, name: str, ok: bool, n_new: int = 0, err: str = "") -> None:
        s = self.state["sources"].setdefault(name, {"ok": 0, "fail": 0})
        now = datetime.now(IST).isoformat(timespec="seconds")
        if ok:
            s.update(ok=s["ok"] + 1, last_ok=now, last_new=n_new)
        else:
            s.update(fail=s["fail"] + 1, last_error=err[:200], last_error_at=now)

    async def _ingest(self, name: str, items: list[RawItem], historical: bool = False) -> int:
        n = await self.store.upsert_items(
            [(it, park_route(route_for(it)) if historical else route_for(it)) for it in items])
        self._mark(name, True, n)
        return n

    async def collect_rss(self) -> int:
        async def one(name, url):
            try:
                return await self._ingest(name, await fetch_rss(self.http, name, url))
            except Exception as e:
                self._mark(name, False, err=f"{type(e).__name__}: {e}")
                return 0
        return sum(await asyncio.gather(*(one(k, u) for k, u in RSS_FEEDS.items())))

    async def collect_nse(self, day: datetime | None = None, historical: bool = False) -> int:
        day = day or datetime.now(IST)
        try:
            return await self._ingest("nse_ann", await self.nse.announcements(day), historical)
        except Exception as e:
            self._mark("nse_ann", False, err=f"{type(e).__name__}: {e}")
            return 0

    async def collect_deals(self) -> int:
        try:
            return await self._ingest("nse_deals", await self.nse.deals())
        except Exception as e:
            self._mark("nse_deals", False, err=f"{type(e).__name__}: {e}")
            return 0

    # ── extraction workers ───────────────────────────────────────────────────
    async def run_rules(self, limit: int = 500) -> int:
        rows = await self.store.pending("rule", limit)
        uni = await self.ensure_universe()
        done = 0
        for row in rows:
            sym = (row["symbol_hint"] or "").upper()
            if not uni.is_valid(sym):          # e.g. an SME or debt symbol outside EQ
                await self.store.save_facts(row, {"relevant": False, "event_type": "other",
                                                  "summary": "symbol outside NSE EQ universe"},
                                            "rule", None)
                continue
            extra = row["extra"] if isinstance(row["extra"], dict) else json.loads(row["extra"] or "{}")
            facts = (extract.deal_facts(extra, sym) if row["source"] == "nse_deals"
                     else extract.routine_facts(sym, row["category"] or ""))
            await self.store.save_facts(row, facts, "rule", None)
            done += 1
        return done

    # ── provider choice, pauses and budget ───────────────────────────────────
    def _paused(self, provider: str) -> bool:
        until = self.state.setdefault("paused_until", {}).get(provider)
        return bool(until and time.time() < until)

    def _pause_llm(self, provider: str, exc: Exception) -> None:
        """Account, network or local-model trouble is not the items' fault:
        pause that provider instead of spending the items' retry attempts.
        Billing/auth problems need a human, so they pause longer; both show
        under llm_blocked on /health."""
        import anthropic
        msg = str(getattr(exc, "message", "") or exc)[:200]
        account = isinstance(exc, (anthropic.AuthenticationError, anthropic.PermissionDeniedError)) or (
            isinstance(exc, anthropic.BadRequestError) and "credit balance" in msg.lower())
        secs = 1800 if account else 300
        self.state.setdefault("paused_until", {})[provider] = time.time() + secs
        self.state.setdefault("llm_blocked", {})[provider] = {
            "reason": msg, "type": type(exc).__name__,
            "at": datetime.now(IST).isoformat(timespec="seconds"), "retry_in_s": secs}
        logger.warning("%s paused %ds: %s: %s", provider, secs, type(exc).__name__, msg)

    def _llm_ok(self, provider: str) -> None:
        self.state.setdefault("llm_blocked", {}).pop(provider, None)
        self.state.setdefault("paused_until", {}).pop(provider, None)

    @staticmethod
    def _is_api_failure(exc: Exception) -> bool:
        import anthropic
        return isinstance(exc, (anthropic.APIStatusError, anthropic.APIConnectionError,
                                extract.LlmUnavailable))

    async def _anthropic_budget_ok(self) -> bool:
        spent = await self.store.spent_today()
        if spent >= DAILY_BUDGET_USD:
            if self.state["budget_hit"] != str(datetime.now(IST).date()):
                logger.warning("LLM daily budget reached: $%.3f of $%.2f", spent, DAILY_BUDGET_USD)
            self.state["budget_hit"] = str(datetime.now(IST).date())
            return False
        return True

    async def provider(self) -> str | None:
        """Claude when configured, reachable and within budget; otherwise the
        local model; None when neither may run right now."""
        if os.getenv("NEWS_LLM", "1") in ("0", "false"):
            return None
        if extract.anthropic_enabled() and not self._paused("anthropic") \
                and await self._anthropic_budget_ok():
            return "anthropic"
        if extract.ollama_enabled() and not self._paused("ollama"):
            return "ollama"
        return None

    def _ollama_slot(self) -> tuple[int, bool]:
        """(items allowed now, only items that name a listed company).

        The GPU Ollama is shared with the backend and session-runner. During
        market hours news takes one small batch a minute, and only stories
        that name a listed company; everything else waits for the evening."""
        now = datetime.now(IST)
        market = now.weekday() < 5 and dtime(9, 0) <= now.time() < dtime(15, 30)
        if not market:
            return OLLAMA_BATCH * 4, False
        if time.time() - self.state.get("ollama_last", 0.0) < 60:
            return 0, True
        return OLLAMA_BATCH, True

    def _llm_item(self, row, uni: Universe) -> extract.LlmItem:
        cands = uni.candidates(row["title"], row["summary"] or "")
        hint = (row["symbol_hint"] or "").upper()
        if hint and uni.is_valid(hint) and hint not in cands:
            cands.insert(0, hint)
        return extract.LlmItem(
            id=str(row["id"]), title=row["title"], summary=row["summary"] or "",
            source=row["source"], candidates=cands,
            candidate_names={s: uni.name(s) for s in cands},
            symbol_hint=hint, category=row["category"] or "",
            attachment_url=row["attachment_url"] or "")

    def prioritise(self, symbols: list[str]) -> None:
        self.state["priority"] = (str(datetime.now(IST).date()),
                                  sorted({s.strip().upper() for s in symbols if s.strip()}))

    def priority(self) -> list[str]:
        day, syms = self.state.get("priority") or ("", [])
        return syms if day == str(datetime.now(IST).date()) else []

    # ── workers ──────────────────────────────────────────────────────────────
    async def run_text(self, limit: int = 40) -> int:
        provider = await self.provider()
        if provider is None:
            return 0
        batch, need_company = TEXT_BATCH, False
        if provider == "ollama":
            limit, need_company = self._ollama_slot()
            batch = OLLAMA_BATCH
            if limit == 0:
                return 0
        rows = await self.store.pending("text", limit if not need_company else 200,
                                        first=self.priority())
        if not rows:
            return 0
        uni = await self.ensure_universe()
        items = [(r, self._llm_item(r, uni)) for r in rows]
        if need_company:
            items = [(r, it) for r, it in items if it.candidates][:limit]
        done = 0
        for i in range(0, len(items), batch):
            chunk = items[i:i + batch]
            usage = extract.Usage(provider=provider)
            if provider == "ollama":
                self.state["ollama_last"] = time.time()
            try:
                facts = await extract.extract_text_batch([it for _, it in chunk], uni, usage)
            except Exception as e:
                await self.store.add_usage(usage)
                if self._is_api_failure(e):
                    self._pause_llm(provider, e)        # items keep their attempts
                    break
                logger.warning("text extraction failed: %s: %s", type(e).__name__, e)
                facts = None
            else:
                self._llm_ok(provider)
                await self.store.add_usage(usage)
            got = facts or {}
            for r, _ in chunk:
                f = got.get(str(r["id"]))
                if f is not None:
                    await self.store.save_facts(r, extract.settle_filing(r["source"], r["category"], f), "llm",
                                                extract.model_name(provider))
                    done += 1
            missed = [r["id"] for r, _ in chunk if str(r["id"]) not in got]
            if missed:
                await self.store.mark_attempt(missed)
            if provider == "anthropic" and not await self._anthropic_budget_ok():
                break
        return done

    async def run_pdfs(self, limit: int = 3) -> int:
        today = str(datetime.now(IST).date())
        if self.state["pdf_day"] != today:
            self.state.update(pdf_day=today, pdfs_today=0)
        provider = await self.provider()
        if provider is None:
            return 0
        if provider == "ollama":
            allowed, _ = self._ollama_slot()
            limit = min(limit, allowed)
            if limit == 0:
                return 0
        rows = await self.store.pending("pdf", limit, first=self.priority())
        uni = await self.ensure_universe() if rows else None
        done = 0
        for r in rows:
            if self.state["pdfs_today"] >= PDF_DAILY_CAP:
                await self._fallback_to_text(r["id"])
                continue
            pdf = await self._download_pdf(r["attachment_url"])
            if pdf is None:
                await self._fallback_to_text(r["id"])
                continue
            usage = extract.Usage(provider=provider)
            if provider == "ollama":
                self.state["ollama_last"] = time.time()
            try:
                f = await extract.extract_pdf(self._llm_item(r, uni), pdf, uni, usage)
            except Exception as e:
                await self.store.add_usage(usage)
                if self._is_api_failure(e):
                    self._pause_llm(provider, e)
                    break
                logger.warning("pdf extraction failed for %s: %s: %s", r["id"], type(e).__name__, e)
                f = None
            else:
                self._llm_ok(provider)
                await self.store.add_usage(usage)
            self.state["pdfs_today"] += 1
            if f is not None:
                await self.store.save_facts(r, extract.settle_filing(r["source"], r["category"], f), "llm_pdf",
                                            extract.model_name(provider))
                done += 1
            else:
                await self._fallback_to_text(r["id"])   # scanned filing or failed read
        return done

    async def _download_pdf(self, url: str) -> bytes | None:
        try:
            async with self.http.stream("GET", url, headers={"User-Agent": "Mozilla/5.0"}) as resp:
                if resp.status_code != 200:
                    return None
                buf = bytearray()
                async for chunk in resp.aiter_bytes():
                    buf.extend(chunk)
                    if len(buf) > PDF_MAX_BYTES:
                        return None
            return bytes(buf) if buf[:4] == b"%PDF" else None
        except Exception:
            return None

    async def _fallback_to_text(self, item_id: int) -> None:
        async with self.store.pool.acquire() as c:
            await c.execute("UPDATE news_items SET route = 'text' WHERE id = $1", item_id)

    async def aclose(self) -> None:
        await self.http.aclose()
        await self.nse.aclose()
