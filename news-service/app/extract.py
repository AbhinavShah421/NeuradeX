"""Turn raw news into structured, per-stock facts.

Three paths, cheapest first:
  * rule      boilerplate NSE filings (newspaper copies, trading-window notices,
              share-certificate paperwork) and bulk/block deals. These are
              classified by their category alone and never reach the LLM.
  * llm       headlines and NSE one-line descriptions, ten per call.
  * llm_pdf   material NSE filings (results, board outcomes, orders, deals):
              the filing PDF itself goes to the model, because the numbers that
              matter are inside it, not in the exchange's one-line description.

The output is a fact sheet, not a trading opinion: event type, direction for
the company, how material, whether it is new information or a recap of a
price move. Whether any of that predicts returns is measured elsewhere, on
days the model never saw. Nothing here gates a trade.

Every ticker the model returns is checked against the NSE universe before it
is kept (see symbols.py).
"""
from __future__ import annotations

import base64
import json
import logging
import os
from dataclasses import dataclass
from typing import Literal

from pydantic import BaseModel, ValidationError

logger = logging.getLogger("news-service.extract")

MODEL = os.getenv("NEWS_LLM_MODEL", "claude-haiku-5-5")
# Per million tokens, USD (claude-haiku-5-5, prompts under 100K tokens).
PRICE_IN, PRICE_OUT = 0.10, 0.50
PRICE_CACHE_READ, PRICE_CACHE_WRITE = PRICE_IN * 0.1, PRICE_IN * 1.25

# Local fallback: the host's GPU Ollama (the same one the backend and
# session-runner use). The Docker ollama container is CPU-only and measured
# ~2 minutes per item on 2026-12-16 — far too slow for this volume.
OLLAMA_URL = os.getenv("NEWS_OLLAMA_URL", "http://host.docker.internal:11435").rstrip("/")
OLLAMA_MODEL = os.getenv("NEWS_OLLAMA_MODEL", "llama3.1:8b")
# auto: Claude when it is configured and reachable, otherwise Ollama.
PROVIDER = os.getenv("NEWS_LLM_PROVIDER", "auto").lower()


class LlmUnavailable(Exception):
    """The local model could not be reached or answered with an error. Like an
    Anthropic account failure, it pauses the LLM without spending attempts."""


def model_name(provider: str) -> str:
    return MODEL if provider == "anthropic" else f"ollama:{OLLAMA_MODEL}"

EVENT_TYPES = [
    "earnings", "guidance", "order_win", "m_and_a", "fundraise", "dividend_buyback",
    "rating_change", "analyst_view", "management_change", "regulatory_action", "legal",
    "insider_pledge", "block_bulk_deal", "capacity_expansion", "product_launch",
    "operational_disruption", "sector_macro", "price_recap", "routine", "other",
]
Direction = Literal["positive", "negative", "neutral", "mixed"]
Novelty = Literal["new", "followup", "price_recap"]


class CompanyFact(BaseModel):
    symbol: str
    role: Literal["primary", "secondary"]
    direction: Direction
    materiality: Literal[1, 2, 3, 4, 5]


class ItemFacts(BaseModel):
    id: str
    relevant: bool
    event_type: Literal[tuple(EVENT_TYPES)]  # type: ignore[valid-type]
    novelty: Novelty
    companies: list[CompanyFact]
    summary: str
    confidence: Literal["low", "medium", "high"]


class BatchFacts(BaseModel):
    items: list[ItemFacts]


def _schema() -> dict:
    company = {
        "type": "object",
        "properties": {
            "symbol": {"type": "string"},
            "role": {"type": "string", "enum": ["primary", "secondary"]},
            "direction": {"type": "string", "enum": ["positive", "negative", "neutral", "mixed"]},
            "materiality": {"type": "integer", "enum": [1, 2, 3, 4, 5]},
        },
        "required": ["symbol", "role", "direction", "materiality"],
        "additionalProperties": False,
    }
    item = {
        "type": "object",
        "properties": {
            "id": {"type": "string"},
            "relevant": {"type": "boolean"},
            "event_type": {"type": "string", "enum": EVENT_TYPES},
            "novelty": {"type": "string", "enum": ["new", "followup", "price_recap"]},
            "companies": {"type": "array", "items": company},
            "summary": {"type": "string"},
            "confidence": {"type": "string", "enum": ["low", "medium", "high"]},
        },
        "required": ["id", "relevant", "event_type", "novelty", "companies", "summary", "confidence"],
        "additionalProperties": False,
    }
    return {"type": "object", "properties": {"items": {"type": "array", "items": item}},
            "required": ["items"], "additionalProperties": False}


SYSTEM_PROMPT = """You extract facts about companies listed on India's National Stock Exchange (NSE) from news headlines and exchange filings. Your output is stored and later tested against stock returns, so accuracy matters more than coverage: when a field is unclear, choose the cautious value and lower your confidence instead of guessing.

For each input item return one entry with the same id.

relevant: true only if the item is about one or more specific NSE-listed companies. Market wraps, index moves, macro news, commodity prices and mutual-fund tips are not relevant unless they report something specific to a named company.

companies: each listed company the item is materially about. Use the NSE trading symbol. Prefer the symbols in the item's "candidates" list, which come from an exact match of listed company names. Add a company that is not in candidates only when you are sure of its NSE symbol; never invent one. A company only mentioned in passing is omitted. role is "primary" for the company the item is about and "secondary" for counterparties (the other side of a deal or order).

direction, per company: the likely effect of this information on that company's stock, judged from the facts reported (positive, negative, neutral, or mixed when the item has both).

materiality, per company, the size of the likely price effect of the information itself:
5 = likely to move the stock 5% or more (results far from expectations, large acquisition, fraud or regulatory ban, order worth a large share of annual revenue)
4 = likely 2-5%
3 = noticeable but under 2%
2 = minor
1 = routine, no price effect expected

event_type: the main event. Use "price_recap" when the item only reports that a share price or volume moved, without a new reason; use "routine" for procedural filings; use "analyst_view" for brokerage ratings and target prices.

novelty: "new" if the item is the first report of new information; "followup" if it reports information that was already public (including "shares jump after results"); "price_recap" if it reports only price action or a market wrap.

summary: one sentence of at most 30 words with the key facts and numbers (amounts, percentages, counterparties). No opinion.

confidence: how sure you are of the company mapping and the direction together."""


@dataclass
class LlmItem:
    id: str
    title: str
    summary: str
    source: str
    candidates: list[str]           # symbols
    candidate_names: dict[str, str]
    symbol_hint: str = ""
    category: str = ""
    attachment_url: str = ""


@dataclass
class Usage:
    calls: int = 0
    input_tokens: int = 0
    output_tokens: int = 0
    cache_read: int = 0
    cache_write: int = 0
    provider: str = "anthropic"

    @property
    def cost_usd(self) -> float:
        if self.provider != "anthropic":
            return 0.0                    # local model: no per-token bill
        return (self.input_tokens * PRICE_IN + self.output_tokens * PRICE_OUT
                + self.cache_read * PRICE_CACHE_READ + self.cache_write * PRICE_CACHE_WRITE) / 1e6

    def add(self, u) -> None:
        self.calls += 1
        self.input_tokens += getattr(u, "input_tokens", 0) or 0
        self.output_tokens += getattr(u, "output_tokens", 0) or 0
        self.cache_read += getattr(u, "cache_read_input_tokens", 0) or 0
        self.cache_write += getattr(u, "cache_creation_input_tokens", 0) or 0


# ── rule path ────────────────────────────────────────────────────────────────

_ROUTINE_KEYS = (
    "newspaper", "trading window", "certificate", "loss of share", "duplicate share",
    "transfer of shares", "registrar", "investor meet", "con. call", "analysts/institutional",
    "book closure", "record date", "statement of deviation", "shareholders meeting",
    "postal ballot", "voting results", "esop", "esos", "change in directorate",
    "updates on open offer", "disclosure under sebi takeover", "investor complaints",
)
# Filings whose substance is in the attached PDF.
_PDF_KEYS = (
    "financial result", "integrated filing", "outcome of board meeting", "press release", "acquisition",
    "amalgamation", "merger", "scheme of arrangement", "award of order", "receipt of order",
    "bagging", "contract", "credit rating", "buyback", "fund raising", "preferential",
    "qualified institutional", "rights issue", "clarification", "action(s) taken",
    "action(s) initiated", "resignation", "insolvency", "fraud", "default",
)


def nse_route(category: str) -> str:
    """'routine' | 'pdf' | 'text' for an NSE announcement category."""
    c = (category or "").lower()
    if any(k in c for k in _ROUTINE_KEYS):
        return "routine"
    if any(k in c for k in _PDF_KEYS):
        return "pdf"
    return "text"


def deal_facts(extra: dict, symbol: str) -> dict:
    """Bulk/block deal -> one fact row, by rule. Direction follows the side;
    materiality follows the deal's rupee value."""
    v = float(extra.get("value_cr") or 0)
    mat = 4 if v >= 100 else 3 if v >= 25 else 2 if v >= 5 else 1
    side = extra.get("side")
    return {
        "event_type": "block_bulk_deal", "novelty": "new", "relevant": True,
        "summary": f"{extra.get('kind', 'bulk')} deal: {extra.get('client', '?')} "
                   f"{'bought' if side == 'BUY' else 'sold'} Rs {v:.1f} cr",
        "confidence": "high",
        "companies": [{"symbol": symbol, "role": "primary", "materiality": mat,
                       "direction": "positive" if side == "BUY" else "negative"}],
    }


def routine_facts(symbol: str, category: str) -> dict:
    return {"event_type": "routine", "novelty": "new", "relevant": True,
            "summary": category[:200], "confidence": "high",
            "companies": [{"symbol": symbol, "role": "primary", "materiality": 1,
                           "direction": "neutral"}]}


# ── LLM path ─────────────────────────────────────────────────────────────────

_client = None


def _get_client():
    global _client
    if _client is None:
        import anthropic
        _client = anthropic.AsyncAnthropic(timeout=90.0, max_retries=2)
    return _client


def llm_enabled() -> bool:
    return os.getenv("NEWS_LLM", "1") not in ("0", "false") and (anthropic_enabled() or ollama_enabled())


def anthropic_enabled() -> bool:
    return PROVIDER in ("auto", "anthropic") and bool(os.getenv("ANTHROPIC_API_KEY"))


def ollama_enabled() -> bool:
    return PROVIDER in ("auto", "ollama")


def _item_block(it: LlmItem) -> dict:
    cands = [{"symbol": s, "name": it.candidate_names.get(s, "")} for s in it.candidates]
    d = {"id": it.id, "source": it.source, "title": it.title}
    if it.summary:
        d["text"] = it.summary
    if it.symbol_hint:
        d["exchange_filing_for"] = it.symbol_hint
    if it.category:
        d["category"] = it.category
    d["candidates"] = cands
    return d


def validate_facts(raw: dict, ids: set[str], universe) -> tuple[list[dict], int]:
    """Parse the model's JSON, keep only known ids, drop tickers outside the
    universe. Returns (items as dicts, number of rejected tickers)."""
    parsed = BatchFacts.model_validate(raw)
    out, rejected = [], 0
    for it in parsed.items:
        if it.id not in ids:
            continue
        d = it.model_dump()
        keep = []
        for c in d["companies"]:
            sym = c["symbol"].strip().upper()
            if universe.is_valid(sym):
                c["symbol"] = sym
                keep.append(c)
            else:
                rejected += 1
        d["companies"] = keep
        out.append(d)
    return out, rejected


# NSE files every announcement under a category the company chose. Where the
# model's event type says nothing ("routine", "other"), that category is the
# better label: the 8B model called a Rs 965 crore buyback routine.
_CATEGORY_EVENTS = (
    ("buyback", "dividend_buyback"), ("dividend", "dividend_buyback"),
    ("receiving of orders", "order_win"), ("awarding of order", "order_win"),
    ("acquisition", "m_and_a"), ("amalgamation", "m_and_a"), ("merger", "m_and_a"),
    ("scheme of arrangement", "m_and_a"), ("credit rating", "rating_change"),
    ("financial result", "earnings"), ("integrated filing- financial", "earnings"),
    ("insolvency", "legal"), ("litigation", "legal"),
    ("capacity addition", "capacity_expansion"), ("raising of funds", "fundraise"),
    ("preferential issue", "fundraise"), ("qualified institution", "fundraise"),
)


def settle_filing(source: str, category: str | None, facts: dict) -> dict:
    """Correct labels on an exchange filing that would hide it from the News
    page and /catalysts, which drop recaps and routine items. A filing is
    primary news, never a recap of a price move."""
    if source != "nse_ann":
        return facts
    out = dict(facts)
    if out.get("novelty") == "price_recap":
        out["novelty"] = "new"
    if out.get("event_type") in ("price_recap", "routine", "other"):
        c = (category or "").lower()
        named = next((e for k, e in _CATEGORY_EVENTS if k in c), None)
        top = max((x.get("materiality") or 0 for x in out.get("companies") or []), default=0)
        if named:
            out["event_type"] = named
        elif out["event_type"] == "price_recap" or top >= 3:
            out["event_type"] = "other"      # rated as price-moving, so not routine
    return out


async def _call_ollama(content: list[dict], max_tokens: int, usage: Usage) -> dict | None:
    """Same prompt and JSON schema through Ollama's /api/chat. Text only: a
    PDF must be turned into text by the caller first."""
    import httpx
    text = "\n\n".join(c["text"] for c in content if c.get("type") == "text")
    body = {"model": OLLAMA_MODEL, "stream": False, "format": _schema(),
            "options": {"temperature": 0, "num_ctx": 8192, "num_predict": max_tokens},
            "messages": [{"role": "system", "content": SYSTEM_PROMPT},
                         {"role": "user", "content": text}]}
    try:
        async with httpx.AsyncClient(timeout=300) as c:
            r = await c.post(f"{OLLAMA_URL}/api/chat", json=body)
    except httpx.HTTPError as e:
        raise LlmUnavailable(f"ollama unreachable: {type(e).__name__}: {e}") from e
    if r.status_code != 200:
        raise LlmUnavailable(f"ollama HTTP {r.status_code}: {r.text[:200]}")
    j = r.json()
    usage.calls += 1
    usage.input_tokens += j.get("prompt_eval_count") or 0
    usage.output_tokens += j.get("eval_count") or 0
    if j.get("done_reason") == "length":
        logger.warning("ollama extraction truncated at num_predict=%d", max_tokens)
        return None
    try:
        return json.loads(j["message"]["content"])
    except (KeyError, json.JSONDecodeError):
        return None


async def _call(content: list[dict], max_tokens: int, usage: Usage) -> dict | None:
    """One structured-output request. None on refusal or truncation."""
    if usage.provider == "ollama":
        return await _call_ollama(content, max_tokens, usage)
    resp = await _get_client().messages.create(
        model=MODEL,
        max_tokens=max_tokens,
        system=SYSTEM_PROMPT,
        cache_control={"type": "ephemeral"},
        output_config={"effort": "low", "format": {"type": "json_schema", "schema": _schema()}},
        messages=[{"role": "user", "content": content}],
    )
    usage.add(resp.usage)
    if resp.stop_reason == "refusal":
        logger.warning("extraction refused: %s", getattr(resp, "stop_details", None))
        return None
    if resp.stop_reason == "max_tokens":
        logger.warning("extraction truncated at max_tokens=%d", max_tokens)
        return None
    text = next((b.text for b in resp.content if b.type == "text"), "")
    return json.loads(text)


async def extract_text_batch(items: list[LlmItem], universe, usage: Usage) -> dict[str, dict] | None:
    """Headlines/one-liners, many per call. Returns {item id: facts}, or None
    if the call failed as a whole (the caller retries later). A truncated
    batch is split in half and retried once at each level."""
    if not items:
        return {}
    payload = json.dumps([_item_block(i) for i in items], ensure_ascii=False)
    raw = await _call([{"type": "text", "text": f"Items:\n{payload}"}],
                      max_tokens=600 + 400 * len(items), usage=usage)
    if raw is None:
        if len(items) == 1:
            return None
        half = len(items) // 2
        a = await extract_text_batch(items[:half], universe, usage)
        b = await extract_text_batch(items[half:], universe, usage)
        if a is None and b is None:
            return None
        return {**(a or {}), **(b or {})}
    try:
        facts, rejected = validate_facts(raw, {i.id for i in items}, universe)
    except ValidationError as e:
        logger.warning("extraction output failed validation: %s", str(e)[:300])
        return None
    if rejected:
        logger.info("dropped %d ticker(s) not in the NSE universe", rejected)
    return {f["id"]: f for f in facts}


PDF_TEXT_PAGES = 8
PDF_TEXT_CHARS = 20_000      # ~5k tokens: fits the 8K Ollama context with the prompt


def pdf_to_text(pdf_bytes: bytes) -> str:
    """Text layer of the first pages; '' for a scanned (image-only) filing."""
    try:
        import io
        from pypdf import PdfReader
        reader = PdfReader(io.BytesIO(pdf_bytes))
        parts = []
        for page in reader.pages[:PDF_TEXT_PAGES]:
            parts.append(page.extract_text() or "")
            if sum(map(len, parts)) > PDF_TEXT_CHARS:
                break
        text = " ".join(" ".join(parts).split())
        return text[:PDF_TEXT_CHARS]
    except Exception:
        return ""


async def extract_pdf(item: LlmItem, pdf_bytes: bytes, universe, usage: Usage) -> dict | None:
    """One material filing, read from its PDF. Claude reads the PDF itself;
    the local model gets its text layer (None for scanned filings, which the
    caller then sends down the headline route)."""
    instruction = ("This is the exchange filing for the item below. Extract the facts from the "
                   "filing itself; put the key figures in the summary.\n"
                   f"Items:\n{json.dumps([_item_block(item)], ensure_ascii=False)}")
    if usage.provider == "ollama":
        text = pdf_to_text(pdf_bytes)
        if len(text) < 200:
            return None
        content = [{"type": "text", "text": f"Filing text:\n{text}\n\n{instruction}"}]
    else:
        content = [
            {"type": "document", "source": {"type": "base64", "media_type": "application/pdf",
                                            "data": base64.standard_b64encode(pdf_bytes).decode()}},
            {"type": "text", "text": instruction},
        ]
    raw = await _call(content, max_tokens=1500, usage=usage)
    if raw is None:
        return None
    try:
        facts, _ = validate_facts(raw, {item.id}, universe)
    except ValidationError as e:
        logger.warning("pdf extraction failed validation: %s", str(e)[:300])
        return None
    return facts[0] if facts else None
