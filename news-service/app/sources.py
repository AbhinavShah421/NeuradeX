"""News sources: RSS feeds, NSE corporate announcements, NSE bulk/block deals.

Every fetcher returns RawItem rows. Parsing is split from fetching so the
parsers can be tested on saved payloads without the network.

Timestamps matter more than anything else here. A study that asks "did news
explain this gap?" is only honest if it uses news that was public before the
gap. Each item carries the time the SOURCE says it was published
(published_at) and the store adds the time WE first saw it (first_seen_at).
NSE announcements carry the exchange's own dissemination time to the second,
which is the best timestamp available anywhere.
"""
from __future__ import annotations

import html
import re
import xml.etree.ElementTree as ET
from dataclasses import dataclass, field
from datetime import datetime, timedelta, timezone
from email.utils import parsedate_to_datetime

IST = timezone(timedelta(hours=5, minutes=30))

BROWSER_HEADERS = {
    "User-Agent": ("Mozilla/5.0 (Windows NT 10.0; Win64; x64) AppleWebKit/537.36 "
                   "(KHTML, like Gecko) Chrome/120 Safari/537.36"),
    "Accept": "application/rss+xml, application/xml, text/xml, application/json, */*",
    "Accept-Language": "en-US,en;q=0.9",
}

# Verified reachable from the Docker network on 2026-12-16. BSE's announcement
# API answers 403 and Financial Express serves HTML at its feed URL, so neither
# is listed.
RSS_FEEDS: dict[str, str] = {
    "et_stocks":      "https://economictimes.indiatimes.com/markets/stocks/rssfeeds/2146842.cms",
    "et_markets":     "https://economictimes.indiatimes.com/markets/rssfeeds/1977021501.cms",
    "et_earnings":    "https://economictimes.indiatimes.com/markets/stocks/earnings/rssfeeds/2143429.cms",
    "mc_business":    "https://www.moneycontrol.com/rss/business.xml",
    "mc_markets":     "https://www.moneycontrol.com/rss/marketreports.xml",
    "mc_results":     "https://www.moneycontrol.com/rss/results.xml",
    "mc_buzz":        "https://www.moneycontrol.com/rss/buzzingstocks.xml",
    "mint_markets":   "https://www.livemint.com/rss/markets",
    "mint_companies": "https://www.livemint.com/rss/companies",
    "bs_markets":     "https://www.business-standard.com/rss/markets-106.rss",
    "bs_companies":   "https://www.business-standard.com/rss/companies-101.rss",
    "hbl_stocks":     "https://www.thehindubusinessline.com/markets/stock-markets/feeder/default.rss",
    "hbl_companies":  "https://www.thehindubusinessline.com/companies/feeder/default.rss",
    "ndtv_profit":    "https://feeds.feedburner.com/ndtvprofit-latest",
    "gnews_nse":      "https://news.google.com/rss/search?q=NSE+stock+when:1d&hl=en-IN&gl=IN&ceid=IN:en",
}

NSE_BASE = "https://www.nseindia.com"


@dataclass
class RawItem:
    source: str                      # feed key, "nse_ann" or "nse_deals"
    title: str
    url: str = ""
    summary: str = ""
    published_at: datetime | None = None
    external_id: str = ""            # source's own id (NSE seq_id), if any
    symbol_hint: str = ""            # ticker the source itself names (NSE only)
    category: str = ""               # NSE announcement type, feed section, ...
    attachment_url: str = ""         # NSE filing PDF
    extra: dict = field(default_factory=dict)


# ── text helpers ─────────────────────────────────────────────────────────────

_TAG_RE = re.compile(r"<[^>]+>")
_WS_RE = re.compile(r"\s+")


def clean_text(s: str | None, limit: int = 600) -> str:
    """Strip HTML tags and entities, collapse whitespace, cap length."""
    if not s:
        return ""
    s = html.unescape(_TAG_RE.sub(" ", s))
    s = _WS_RE.sub(" ", s).strip()
    return s[:limit]


def _parse_rfc822(s: str | None) -> datetime | None:
    if not s:
        return None
    try:
        dt = parsedate_to_datetime(s.strip())
    except (TypeError, ValueError, IndexError):
        return None
    if dt is None:
        return None
    if dt.tzinfo is None:            # feeds without a zone are Indian outlets: assume IST
        dt = dt.replace(tzinfo=IST)
    return dt


def _parse_nse_time(s: str | None) -> datetime | None:
    """'16-Dec-2026 12:48:10' (IST) -> aware datetime."""
    if not s:
        return None
    for fmt in ("%d-%b-%Y %H:%M:%S", "%d-%b-%Y %H:%M", "%d-%b-%Y"):
        try:
            return datetime.strptime(s.strip(), fmt).replace(tzinfo=IST)
        except ValueError:
            continue
    return None


# ── parsers ──────────────────────────────────────────────────────────────────

def parse_rss(source: str, xml_text: str) -> list[RawItem]:
    """RSS 2.0 <item> elements -> RawItem. Malformed XML yields []."""
    try:
        root = ET.fromstring(xml_text)
    except ET.ParseError:
        return []
    out: list[RawItem] = []
    for it in root.iter("item"):
        title = clean_text(it.findtext("title"), 300)
        if not title:
            continue
        if source.startswith("gnews"):
            # Google News appends " - Publisher" to every headline.
            title = re.sub(r"\s+-\s+[^-]{2,60}$", "", title)
        out.append(RawItem(
            source=source,
            title=title,
            url=(it.findtext("link") or "").strip(),
            summary=clean_text(it.findtext("description")),
            published_at=_parse_rfc822(it.findtext("pubDate")),
            external_id=(it.findtext("guid") or "").strip()[:300],
            category=clean_text(it.findtext("category"), 80),
        ))
    return out


def parse_nse_announcements(payload) -> list[RawItem]:
    """NSE /api/corporate-announcements rows -> RawItem.

    attchmntText is NSE's one-line description of the filing; voiceSummary,
    when NSE provides it, is a longer plain-English summary of the PDF.
    exchdisstime is when the exchange disseminated it — our timestamp.
    """
    if not isinstance(payload, list):
        return []
    out: list[RawItem] = []
    for r in payload:
        if not isinstance(r, dict):
            continue
        sym = (r.get("symbol") or "").strip().upper()
        desc = (r.get("desc") or "").strip()
        if not sym or not desc:
            continue
        text = clean_text(r.get("attchmntText"), 800)
        voice = clean_text(r.get("voiceSummary"), 1200)
        name = (r.get("sm_name") or sym).strip()
        out.append(RawItem(
            source="nse_ann",
            title=f"{name}: {desc}",
            url=r.get("attchmntFile") or "",
            summary=(voice or text),
            published_at=_parse_nse_time(r.get("exchdisstime") or r.get("an_dt")),
            external_id=str(r.get("seq_id") or ""),
            symbol_hint=sym,
            category=desc,
            attachment_url=r.get("attchmntFile") or "",
            extra={"industry": r.get("smIndustry"), "nse_text": text},
        ))
    return out


def parse_nse_deals(payload) -> list[RawItem]:
    """NSE large-deal snapshot -> one RawItem per bulk/block deal.

    NSE publishes the day's deals after the close, so a deal dated D is
    treated as public at 18:00 IST on D — never earlier.
    """
    if not isinstance(payload, dict):
        return []
    out: list[RawItem] = []
    for key, kind in (("BULK_DEALS_DATA", "bulk"), ("BLOCK_DEALS_DATA", "block")):
        for r in payload.get(key) or []:
            sym = (r.get("symbol") or "").strip().upper()
            side = (r.get("buySell") or "").strip().upper()
            day = _parse_nse_time(r.get("date"))
            if not sym or side not in ("BUY", "SELL") or day is None:
                continue
            try:
                qty = float(r.get("qty") or 0)
                price = float(r.get("watp") or 0)
            except (TypeError, ValueError):
                continue
            client = clean_text(r.get("clientName"), 120)
            value_cr = qty * price / 1e7
            out.append(RawItem(
                source="nse_deals",
                title=f"{kind.title()} deal: {client} {side.lower()}s {int(qty):,} {sym} @ {price:g}",
                summary=f"{kind} deal worth Rs {value_cr:.1f} cr",
                published_at=day.replace(hour=18, minute=0, second=0),
                external_id=f"{kind}:{day.date()}:{sym}:{client}:{side}:{int(qty)}",
                symbol_hint=sym,
                category=f"{kind}_deal",
                extra={"side": side, "qty": qty, "price": price, "value_cr": round(value_cr, 2),
                       "client": client, "kind": kind},
            ))
    return out


# ── fetchers ─────────────────────────────────────────────────────────────────

async def fetch_rss(client, source: str, url: str) -> list[RawItem]:
    r = await client.get(url, headers=BROWSER_HEADERS)
    r.raise_for_status()
    return parse_rss(source, r.text)


class NseClient:
    """NSE's JSON API needs the cookies its home page sets. One warmed client,
    re-warmed when NSE starts refusing (it expires sessions after a while)."""

    def __init__(self, httpx_module):
        self._httpx = httpx_module
        self._client = None

    async def _warm(self):
        if self._client is not None:
            await self._client.aclose()
        self._client = self._httpx.AsyncClient(
            timeout=20, follow_redirects=True,
            headers={**BROWSER_HEADERS, "Accept": "application/json", "Referer": NSE_BASE + "/"})
        try:
            await self._client.get(NSE_BASE + "/")
        except Exception:
            pass

    async def get_json(self, path: str):
        if self._client is None:
            await self._warm()
        for attempt in (1, 2):
            r = await self._client.get(NSE_BASE + path)
            if r.status_code == 200:
                return r.json()
            if attempt == 1 and r.status_code in (401, 403):
                await self._warm()
                continue
            r.raise_for_status()
        return None

    async def announcements(self, day: datetime) -> list[RawItem]:
        q = day.strftime("%d-%m-%Y")
        return parse_nse_announcements(await self.get_json(
            f"/api/corporate-announcements?index=equities&from_date={q}&to_date={q}"))

    async def deals(self) -> list[RawItem]:
        return parse_nse_deals(await self.get_json("/api/snapshot-capital-market-largedeal"))

    async def aclose(self):
        if self._client is not None:
            await self._client.aclose()
