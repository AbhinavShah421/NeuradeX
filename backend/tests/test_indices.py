"""Header index quotes: real numbers or none, never a placeholder."""
import asyncio

import httpx
import pytest
from fastapi import FastAPI
from fastapi.testclient import TestClient

from app.api import indices as ix
from app.api.auth import get_current_user

NSE = {"data": [
    {"index": "NIFTY 50", "last": 25668.7, "previousClose": 25660.25},
    {"index": "NIFTY BANK", "last": "63,485.15", "previousClose": "63,579.75"},
    {"index": "NIFTY MIDCAP SELECT", "last": 14458.85, "previousClose": 14487.85},
    {"index": "NIFTY FINANCIAL SERVICES", "last": 28606.4, "previousClose": 28552.8},
    {"index": "INDIA VIX", "last": 13.97, "previousClose": 14.16},
    {"index": "NIFTY IT", "last": 0, "previousClose": 100},
]}


def yahoo(price, prev, t=1797571649):
    return {"chart": {"result": [{"meta": {"regularMarketPrice": price,
                                           "chartPreviousClose": prev,
                                           "regularMarketTime": t}}]}}


def test_quote_change_and_percent():
    assert ix.quote(25668.7, 25660.25) == {"last": 25668.7, "change": 8.45, "pct": 0.03}


@pytest.mark.parametrize("last", [None, 0, -1, "n/a", float("nan")])
def test_no_price_means_no_quote(last):
    assert ix.quote(last, 100) is None


def test_missing_previous_close_keeps_the_price_without_a_change():
    assert ix.quote(100, None) == {"last": 100.0, "change": None, "pct": None}


def test_nse_parse_reads_comma_numbers_and_drops_unpriced_rows():
    q = ix.parse_nse(NSE)
    assert q["NIFTY BANK"]["last"] == 63485.15
    assert "NIFTY IT" not in q


def test_sensex_comes_from_yahoo_and_is_marked_delayed():
    rows = ix.assemble(ix.parse_nse(NSE), {"^BSESN": ix.parse_yahoo(yahoo(83477.89, 83586.55))})
    names = [r["name"] for r in rows]
    assert names == ["NIFTY", "SENSEX", "BANKNIFTY", "MIDCPNIFTY", "FINNIFTY", "INDIAVIX"]
    sensex = rows[1]
    assert sensex["source"] == "yahoo" and sensex["delayed"] is True and "at" in sensex
    assert rows[0]["source"] == "nse" and rows[0]["delayed"] is False


def test_yahoo_stands_in_when_nse_fails_and_unpriced_indices_are_left_out():
    rows = ix.assemble({}, {"^NSEI": ix.parse_yahoo(yahoo(25669.4, 25660.25))})
    assert [(r["name"], r["source"]) for r in rows] == [("NIFTY", "yahoo")]


def test_bad_yahoo_payload_is_no_quote():
    assert ix.parse_yahoo({"chart": {"result": []}}) is None
    assert ix.parse_yahoo(None) is None


def _app():
    app = FastAPI()
    app.include_router(ix.router, prefix="/api/indices")
    return app


def test_route_requires_login():
    assert TestClient(_app()).get("/api/indices").status_code in (401, 403)


def test_route_serves_and_caches(monkeypatch):
    calls = []

    async def fake_load():
        calls.append(1)
        return {"indices": [{"name": "NIFTY", "last": 1.0}], "as_of": "x"}

    monkeypatch.setattr(ix, "_load", fake_load)
    monkeypatch.setattr(ix, "_cache", None)
    app = _app()
    app.dependency_overrides[get_current_user] = lambda: {"id": 1}
    c = TestClient(app)
    assert c.get("/api/indices").json()["data"]["indices"][0]["name"] == "NIFTY"
    c.get("/api/indices")
    assert len(calls) == 1, "second request within 20 s is served from cache"


def test_nse_failure_falls_back_to_yahoo(monkeypatch):
    def handler(request: httpx.Request):
        if "nseindia" in request.url.host:
            return httpx.Response(403)
        return httpx.Response(200, json=yahoo(100.0, 99.0))

    real = httpx.AsyncClient

    def client(**kw):
        kw.pop("follow_redirects", None)
        return real(transport=httpx.MockTransport(handler), **kw)

    monkeypatch.setattr(ix.httpx, "AsyncClient", client)
    data = asyncio.run(ix._load())
    assert len(data["indices"]) == 6
    assert all(r["source"] == "yahoo" for r in data["indices"])
