"""NSE ticker universe: validation and company-name matching.

Two jobs:
  1. Every ticker the LLM returns is checked here before it is stored. A
     language model will happily invent a plausible ticker; an invented one
     silently attaches news to the wrong stock, which is worse than no label.
  2. Deterministic candidates: company names found in a headline by string
     match are handed to the LLM, so it picks among real listed companies
     instead of recalling tickers for small caps it may never have seen.
"""
from __future__ import annotations

import csv
import io
import re

# Words that are uppercase in headlines but are not the ticker they spell.
_SYMBOL_STOP = {
    "NSE", "BSE", "IPO", "CEO", "CFO", "MD", "GDP", "RBI", "SEBI", "FII", "FIIS", "DII", "DIIS",
    "USA", "US", "UK", "EU", "IT", "AI", "EV", "Q1", "Q2", "Q3", "Q4", "FY", "YOY", "QOQ", "PAT",
    "EBITDA", "NIFTY", "SENSEX", "INR", "USD", "ETF", "NAV", "MF", "PSU", "PSB", "LIC", "GST",
    "OFS", "QIP", "NCD", "NCLT", "CCI", "MOU", "LTD", "THE", "AND", "FOR", "NEW", "TOP", "BUY",
    "SELL", "HOLD", "ADD", "UP", "ALL", "ONE", "BIG", "LOW", "HIGH", "IN", "ON", "OF", "AT",
}
_SUFFIX_RE = re.compile(r"\b(limited|ltd|the|company|co|corporation|corp|inc|plc)\b\.?")
_NON_ALNUM = re.compile(r"[^a-z0-9& ]+")
_WS = re.compile(r"\s+")
# First words too generic to stand for one company on their own.
_GENERIC_FIRST = {
    "india", "indian", "bharat", "national", "hindustan", "state", "new", "united", "global",
    "international", "first", "great", "general", "southern", "northern", "eastern", "western",
    "central", "asian", "jain", "shree", "shri", "sri", "super", "royal", "premier", "prime",
    "standard", "modern", "orient", "oriental", "power", "capital", "finance", "steel", "gold",
}


def normalize(text: str) -> str:
    t = _NON_ALNUM.sub(" ", (text or "").lower())
    return _WS.sub(" ", t).strip()


def company_key(name: str) -> str:
    """'Kesoram Industries Limited' -> 'kesoram industries'."""
    return _WS.sub(" ", _SUFFIX_RE.sub(" ", normalize(name))).strip()


def parse_equity_list(csv_text: str) -> dict[str, str]:
    """NSE EQUITY_L.csv -> {SYMBOL: company name}."""
    rows = csv.reader(io.StringIO(csv_text))
    head = [h.strip().upper() for h in next(rows, [])]
    if "SYMBOL" not in head or "NAME OF COMPANY" not in head:
        return {}
    i_sym, i_name = head.index("SYMBOL"), head.index("NAME OF COMPANY")
    out = {}
    for r in rows:
        if len(r) > max(i_sym, i_name) and r[i_sym].strip():
            out[r[i_sym].strip().upper()] = r[i_name].strip()
    return out


class Universe:
    def __init__(self, symbols: dict[str, str]):
        self.names = {s.upper(): n for s, n in symbols.items()}
        self._phrases: dict[str, set[str]] = {}
        first_word_owners: dict[str, set[str]] = {}
        for sym, name in self.names.items():
            key = company_key(name)
            if len(key) >= 4:
                self._phrases.setdefault(key, set()).add(sym)
            # "Data Patterns (India) Limited" is written "Data Patterns" in
            # headlines: also index the name without its bracketed part.
            bare = company_key(re.sub(r"\([^)]*\)", " ", name))
            if len(bare) >= 4 and bare != key and " " in bare:
                self._phrases.setdefault(bare, set()).add(sym)
            first = key.split(" ")[0] if key else ""
            if first:
                first_word_owners.setdefault(first, set()).add(sym)
        # A single distinctive first word ("infosys", "kesoram") also names the
        # company, but only when no other listed company starts with it.
        for word, owners in first_word_owners.items():
            if (len(owners) == 1 and len(word) >= 5 and word not in _GENERIC_FIRST
                    and not word.isdigit()):
                self._phrases.setdefault(word, set()).update(owners)
        # Longest phrases first, so "tata steel" wins over a shorter overlap.
        self._ordered = sorted(self._phrases, key=len, reverse=True)

    def __len__(self) -> int:
        return len(self.names)

    def is_valid(self, sym: str) -> bool:
        return (sym or "").upper() in self.names

    def name(self, sym: str) -> str:
        return self.names.get((sym or "").upper(), "")

    def _match(self, text: str, found: list[str], limit: int) -> None:
        norm = f" {normalize(text)} "
        for phrase in self._ordered:
            if len(found) >= limit:
                return
            if f" {phrase} " in norm:
                for s in sorted(self._phrases[phrase]):
                    if s not in found:
                        found.append(s)
                norm = norm.replace(f" {phrase} ", " | ")   # don't re-match inside it
        for tok in re.findall(r"\b[A-Z][A-Z0-9&]{2,14}\b", text or ""):
            if tok in self.names and tok not in _SYMBOL_STOP and tok not in found:
                found.append(tok)

    def candidates(self, title: str, summary: str = "", limit: int = 12) -> list[str]:
        """Listed companies named in the text: by company name or by an
        uppercase ticker written as a word. Headline matches come first, so
        a summary that lists other companies cannot crowd out the subject."""
        found: list[str] = []
        self._match(title, found, limit)
        if summary:
            self._match(summary, found, limit)
        return found[:limit]
