"""Provider failures must pause that provider without spending the items'
retry attempts; otherwise one billing lapse fails the whole backlog. In auto
mode a paused Claude hands over to the local model, which is throttled while
the market is open because it shares the GPU with the trading system."""
import asyncio
from datetime import datetime

import anthropic
import httpx2

from app import extract, pipeline
from app.sources import IST
from app.symbols import Universe


class FakeStore:
    def __init__(self, rows):
        self.rows, self.attempts, self.saved, self.usage = rows, [], [], []

    async def spent_today(self):
        return 0.0

    async def pending(self, route, limit, max_attempts=3, first=None):
        self.first = first
        return self.rows[:limit] if route == "text" else []

    async def mark_attempt(self, ids):
        self.attempts.extend(ids)

    async def save_facts(self, row, facts, method, model):
        self.saved.append((row["id"], model))

    async def add_usage(self, usage):
        self.usage.append(usage)


def _rows(n, named=True):
    title = "Infosys wins order" if named else "Markets close flat"
    return [{"id": i, "title": f"{title} {i}", "summary": "", "source": "et_stocks",
             "symbol_hint": None, "category": None, "attachment_url": None,
             "published_at": None, "first_seen_at": datetime.now(IST)} for i in range(n)]


def _pipe(store, monkeypatch, provider="auto"):
    monkeypatch.setenv("ANTHROPIC_API_KEY", "test")
    monkeypatch.setattr(extract, "PROVIDER", provider)
    p = pipeline.Pipeline.__new__(pipeline.Pipeline)
    p.store, p.universe, p.universe_loaded = store, Universe({"INFY": "Infosys Limited"}), 1e18
    p.state = {"sources": {}, "workers": {}, "budget_hit": None, "pdfs_today": 0, "pdf_day": None}
    return p


def _billing_error():
    req = httpx2.Request("POST", "https://api.anthropic.com/v1/messages")
    return anthropic.BadRequestError(
        "Your credit balance is too low to access the Anthropic API.",
        response=httpx2.Response(400, request=req), body=None)


def _ok(items, uni, usage):
    return {i.id: {"relevant": True, "event_type": "other", "novelty": "new",
                   "companies": [], "summary": "s", "confidence": "low"} for i in items}


def test_billing_error_pauses_without_spending_attempts(monkeypatch):
    store = FakeStore(_rows(12))

    async def boom(items, uni, usage):
        raise _billing_error()

    monkeypatch.setattr(extract, "extract_text_batch", boom)
    p = _pipe(store, monkeypatch, provider="anthropic")
    assert asyncio.run(p.run_text()) == 0
    assert store.attempts == []
    blocked = p.state["llm_blocked"]["anthropic"]
    assert blocked["type"] == "BadRequestError" and blocked["retry_in_s"] == 1800
    # Claude-only mode: while paused, nothing calls a model at all.
    called = []
    monkeypatch.setattr(extract, "extract_text_batch", lambda *a: called.append(1))
    assert asyncio.run(p.run_text()) == 0 and called == []


def test_auto_mode_hands_over_to_ollama_after_a_billing_pause(monkeypatch):
    store = FakeStore(_rows(3))
    seen = []

    async def by_provider(items, uni, usage):
        seen.append(usage.provider)
        if usage.provider == "anthropic":
            raise _billing_error()
        return await _async(_ok(items, uni, usage))

    monkeypatch.setattr(extract, "extract_text_batch", by_provider)
    monkeypatch.setattr(pipeline.Pipeline, "_ollama_slot", lambda self: (20, False))
    p = _pipe(store, monkeypatch)
    asyncio.run(p.run_text())                 # Claude fails and pauses
    assert asyncio.run(p.run_text()) == 3     # next cycle: local model
    assert seen == ["anthropic", "ollama"]
    assert {m for _, m in store.saved} == {"ollama:llama3.1:8b"}
    assert store.usage[-1].cost_usd == 0.0


def test_ollama_outage_pauses_ollama_too(monkeypatch):
    store = FakeStore(_rows(3))

    async def down(items, uni, usage):
        raise extract.LlmUnavailable("ollama unreachable")

    monkeypatch.setattr(extract, "extract_text_batch", down)
    monkeypatch.setattr(pipeline.Pipeline, "_ollama_slot", lambda self: (20, False))
    p = _pipe(store, monkeypatch, provider="ollama")
    assert asyncio.run(p.run_text()) == 0
    assert store.attempts == [] and "ollama" in p.state["llm_blocked"]
    assert asyncio.run(p.provider()) is None


def test_market_hours_ollama_only_takes_stories_naming_a_company(monkeypatch):
    store = FakeStore(_rows(4, named=False) + _rows(4))
    batches = []

    async def record(items, uni, usage):
        batches.append([i.title for i in items])
        return _ok(items, uni, usage)

    monkeypatch.setattr(extract, "extract_text_batch", record)
    monkeypatch.setattr(pipeline.Pipeline, "_ollama_slot", lambda self: (2, True))
    p = _pipe(store, monkeypatch, provider="ollama")
    assert asyncio.run(p.run_text()) == 2
    assert all(t.startswith("Infosys") for t in batches[0])


def test_item_level_failure_spends_attempts_only_for_missing_items(monkeypatch):
    store = FakeStore(_rows(3))

    async def partial(items, uni, usage):
        return {"0": {"relevant": True, "event_type": "other", "novelty": "new",
                      "companies": [], "summary": "s", "confidence": "low"}}

    monkeypatch.setattr(extract, "extract_text_batch", partial)
    p = _pipe(store, monkeypatch, provider="anthropic")
    assert asyncio.run(p.run_text()) == 1
    assert [i for i, _ in store.saved] == [0] and sorted(store.attempts) == [1, 2]


async def _async(v):
    return v


def test_priority_symbols_reach_the_queue_and_expire_with_the_day(monkeypatch):
    store = FakeStore(_rows(2))

    async def read(items, uni, usage):
        return _ok(items, uni, usage)

    monkeypatch.setattr(extract, "extract_text_batch", read)
    p = _pipe(store, monkeypatch, provider="anthropic")
    p.prioritise(["cesc", "CESC ", "", "CREDITACC"])
    assert asyncio.run(p.run_text()) == 2
    assert store.first == ["CESC", "CREDITACC"]
    p.state["priority"] = ("2000-01-01", ["CESC"])
    assert p.priority() == []
