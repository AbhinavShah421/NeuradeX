"""Postgres storage for news items, extracted facts and LLM spend.

news_items        one row per story; the same headline from several outlets is
                  one row (dedupe_key) with every outlet listed in `sources`.
                  first_seen_at is the earliest time WE saw it — the timestamp a
                  no-lookahead study must use for live data.
news_facts        one row per (item, company): event, direction, materiality.
news_llm_usage    tokens and estimated USD per IST day; the daily budget cap
                  reads this.
"""
from __future__ import annotations

import hashlib
import re
from datetime import date, datetime

from .sources import IST, RawItem

DDL = [
    """CREATE TABLE IF NOT EXISTS news_items (
        id             BIGSERIAL PRIMARY KEY,
        dedupe_key     TEXT UNIQUE NOT NULL,
        source         TEXT NOT NULL,
        sources        TEXT[] NOT NULL DEFAULT '{}',
        external_id    TEXT,
        url            TEXT,
        title          TEXT NOT NULL,
        summary        TEXT,
        category       TEXT,
        symbol_hint    TEXT,
        attachment_url TEXT,
        extra          JSONB,
        published_at   TIMESTAMPTZ,
        first_seen_at  TIMESTAMPTZ NOT NULL DEFAULT now(),
        route          TEXT,
        status         TEXT NOT NULL DEFAULT 'pending',
        attempts       INT NOT NULL DEFAULT 0,
        relevant       BOOLEAN,
        event_type     TEXT,
        novelty        TEXT,
        fact_summary   TEXT,
        confidence     TEXT,
        method         TEXT,
        model          TEXT,
        extracted_at   TIMESTAMPTZ
    )""",
    "CREATE INDEX IF NOT EXISTS idx_news_items_pending ON news_items (first_seen_at) WHERE status = 'pending'",
    "CREATE INDEX IF NOT EXISTS idx_news_items_published ON news_items (published_at)",
    "CREATE INDEX IF NOT EXISTS idx_news_items_hint ON news_items (symbol_hint, published_at)",
    """CREATE TABLE IF NOT EXISTS news_facts (
        item_id      BIGINT NOT NULL REFERENCES news_items(id) ON DELETE CASCADE,
        symbol       TEXT NOT NULL,
        role         TEXT,
        direction    TEXT,
        materiality  INT,
        known_at     TIMESTAMPTZ NOT NULL,
        PRIMARY KEY (item_id, symbol)
    )""",
    "CREATE INDEX IF NOT EXISTS idx_news_facts_symbol ON news_facts (symbol, known_at)",
    "CREATE INDEX IF NOT EXISTS idx_news_facts_known ON news_facts (known_at)",
    """CREATE TABLE IF NOT EXISTS news_llm_usage (
        day           DATE PRIMARY KEY,
        calls         INT NOT NULL DEFAULT 0,
        input_tokens  BIGINT NOT NULL DEFAULT 0,
        output_tokens BIGINT NOT NULL DEFAULT 0,
        cache_read    BIGINT NOT NULL DEFAULT 0,
        cache_write   BIGINT NOT NULL DEFAULT 0,
        cost_usd      DOUBLE PRECISION NOT NULL DEFAULT 0
    )""",
]

_NORM = re.compile(r"[^a-z0-9]+")


def dedupe_key(it: RawItem) -> str:
    """NSE rows are keyed by their own id. Headlines are keyed by normalized
    text, which merges the same wire story carried by several outlets."""
    if it.source in ("nse_ann", "nse_deals") and it.external_id:
        return f"{it.source}:{it.external_id}"
    norm = _NORM.sub(" ", it.title.lower()).strip()
    return "h:" + hashlib.sha1(norm.encode()).hexdigest()


def known_at(source: str, published_at: datetime | None, first_seen_at: datetime) -> datetime:
    """When the information became usable — the timestamp every study must use.

    NSE filings and deals: the exchange's own dissemination time (deals are
    pinned to 18:00 IST on the deal day), which also makes historical
    backfills usable. Everything else: when WE first saw it. A feed's pubDate
    is not trusted, because outlets update an article in place and keep its
    original date, and that would date the new content before it existed.
    """
    if source in ("nse_ann", "nse_deals") and published_at is not None:
        return published_at
    return first_seen_at


def ist_day(ts: datetime | None = None) -> date:
    return (ts or datetime.now(IST)).astimezone(IST).date()


class Store:
    def __init__(self, pool):
        self.pool = pool

    async def init(self) -> None:
        async with self.pool.acquire() as c:
            for stmt in DDL:
                await c.execute(stmt)

    async def upsert_items(self, items: list[tuple[RawItem, str]]) -> int:
        """Insert new stories; for a known story just record the extra outlet.
        `items` pairs each RawItem with its extraction route. Returns the
        number of NEW stories."""
        import json
        new = 0
        async with self.pool.acquire() as c:
            for it, route in items:
                status = await c.fetchval(
                    """INSERT INTO news_items (dedupe_key, source, sources, external_id, url, title,
                           summary, category, symbol_hint, attachment_url, extra, published_at, route)
                       VALUES ($1,$2,ARRAY[$2]::text[],$3,$4,$5,$6,$7,$8,$9,$10::jsonb,$11,$12)
                       ON CONFLICT (dedupe_key) DO UPDATE SET sources =
                           CASE WHEN $2 = ANY(news_items.sources) THEN news_items.sources
                                ELSE array_append(news_items.sources, $2) END
                       RETURNING (xmax = 0)""",
                    dedupe_key(it), it.source, it.external_id or None, it.url or None, it.title,
                    it.summary or None, it.category or None, it.symbol_hint or None,
                    it.attachment_url or None, json.dumps(it.extra or {}), it.published_at, route)
                new += 1 if status else 0
        return new

    async def pending(self, route: str, limit: int, max_attempts: int = 3) -> list:
        async with self.pool.acquire() as c:
            return await c.fetch(
                """SELECT * FROM news_items WHERE status = 'pending' AND route = $1
                   AND attempts < $3
                   ORDER BY COALESCE(published_at, first_seen_at) DESC LIMIT $2""",
                route, limit, max_attempts)

    async def mark_attempt(self, ids: list[int]) -> None:
        async with self.pool.acquire() as c:
            await c.execute(
                """UPDATE news_items SET attempts = attempts + 1,
                       status = CASE WHEN attempts + 1 >= 3 THEN 'failed' ELSE status END
                   WHERE id = ANY($1::bigint[])""", ids)

    async def save_facts(self, row, facts: dict, method: str, model: str | None) -> None:
        """Write item-level facts and the per-company rows in one transaction."""
        known = known_at(row["source"], row["published_at"], row["first_seen_at"])
        async with self.pool.acquire() as c:
            async with c.transaction():
                await c.execute(
                    """UPDATE news_items SET status = $2, relevant = $3, event_type = $4, novelty = $5,
                           fact_summary = $6, confidence = $7, method = $8, model = $9,
                           extracted_at = now() WHERE id = $1""",
                    row["id"], "done" if facts.get("relevant") else "irrelevant",
                    bool(facts.get("relevant")), facts.get("event_type"), facts.get("novelty"),
                    (facts.get("summary") or "")[:500], facts.get("confidence"), method, model)
                await c.execute("DELETE FROM news_facts WHERE item_id = $1", row["id"])
                for co in facts.get("companies") or []:
                    await c.execute(
                        """INSERT INTO news_facts (item_id, symbol, role, direction, materiality, known_at)
                           VALUES ($1,$2,$3,$4,$5,$6) ON CONFLICT DO NOTHING""",
                        row["id"], co["symbol"], co.get("role"), co.get("direction"),
                        co.get("materiality"), known)

    async def add_usage(self, usage) -> None:
        async with self.pool.acquire() as c:
            await c.execute(
                """INSERT INTO news_llm_usage AS u (day, calls, input_tokens, output_tokens,
                       cache_read, cache_write, cost_usd) VALUES ($1,$2,$3,$4,$5,$6,$7)
                   ON CONFLICT (day) DO UPDATE SET calls = u.calls + $2,
                       input_tokens = u.input_tokens + $3, output_tokens = u.output_tokens + $4,
                       cache_read = u.cache_read + $5, cache_write = u.cache_write + $6,
                       cost_usd = u.cost_usd + $7""",
                ist_day(), usage.calls, usage.input_tokens, usage.output_tokens,
                usage.cache_read, usage.cache_write, usage.cost_usd)

    async def spent_today(self) -> float:
        async with self.pool.acquire() as c:
            v = await c.fetchval("SELECT cost_usd FROM news_llm_usage WHERE day = $1", ist_day())
        return float(v or 0.0)

    async def facts_for(self, symbol: str | None, since: datetime, until: datetime | None,
                        min_materiality: int = 1, limit: int = 200) -> list[dict]:
        q = """SELECT f.symbol, f.direction, f.materiality, f.role, f.known_at, i.event_type,
                      i.novelty, i.fact_summary, i.confidence, i.title, i.url, i.source, i.sources,
                      i.method, i.id AS item_id
               FROM news_facts f JOIN news_items i ON i.id = f.item_id
               WHERE f.known_at >= $1 AND ($2::timestamptz IS NULL OR f.known_at < $2)
                 AND f.materiality >= $3 AND ($4::text IS NULL OR f.symbol = $4)
               ORDER BY f.known_at DESC LIMIT $5"""
        async with self.pool.acquire() as c:
            rows = await c.fetch(q, since, until, min_materiality, symbol, limit)
        return [dict(r) for r in rows]

    async def nse_filings_between(self, since: datetime, until: datetime) -> list[dict]:
        """Raw NSE announcements disseminated in [since, until). Read straight
        from news_items, so the label exists whether or not the LLM ran."""
        async with self.pool.acquire() as c:
            rows = await c.fetch(
                """SELECT symbol_hint AS symbol, category, title, published_at, attachment_url
                   FROM news_items WHERE source = 'nse_ann' AND symbol_hint IS NOT NULL
                     AND published_at >= $1 AND published_at < $2
                   ORDER BY published_at""", since, until)
        return [dict(r) for r in rows]

    async def stats(self) -> dict:
        async with self.pool.acquire() as c:
            by_status = await c.fetch(
                """SELECT route, status, count(*) n FROM news_items
                   WHERE first_seen_at > now() - interval '24 hours' GROUP BY 1, 2 ORDER BY 1, 2""")
            by_source = await c.fetch(
                """SELECT s AS source, count(*) n FROM news_items, unnest(sources) s
                   WHERE first_seen_at > now() - interval '24 hours' GROUP BY 1 ORDER BY 2 DESC""")
            usage = await c.fetchrow("SELECT * FROM news_llm_usage WHERE day = $1", ist_day())
        return {
            "last_24h": [dict(r) for r in by_status],
            "by_source_24h": {r["source"]: r["n"] for r in by_source},
            "llm_today": dict(usage) if usage else None,
        }
