"""The News page proxy must not be readable without a login, and a dead
news-service must come back as a clean 503."""
import httpx
import pytest
from fastapi import FastAPI
from fastapi.testclient import TestClient

from app.api import news
from app.api.auth import get_current_user


@pytest.fixture
def app():
    a = FastAPI()
    a.include_router(news.router, prefix="/api/news")
    return a


def _serve(monkeypatch, handler):
    real = httpx.AsyncClient
    monkeypatch.setattr(news.httpx, "AsyncClient",
                        lambda **kw: real(transport=httpx.MockTransport(handler), **kw))


def test_feed_needs_a_login(app):
    assert TestClient(app).get("/api/news/feed").status_code == 401


def test_feed_passes_filters_through(app, monkeypatch):
    app.dependency_overrides[get_current_user] = lambda: {"sub": "t"}
    seen = {}

    def ok(request):
        seen.update(request.url.params)
        return httpx.Response(200, json={"items": []})

    _serve(monkeypatch, ok)
    r = TestClient(app).get("/api/news/feed?view=filings&symbol=INFY&q=a%26b")
    assert r.status_code == 200 and r.json()["data"] == {"items": []}
    assert seen["view"] == "filings" and seen["symbol"] == "INFY" and seen["q"] == "a&b"
    assert "direction" not in seen


def test_dead_news_service_is_a_503(app, monkeypatch):
    app.dependency_overrides[get_current_user] = lambda: {"sub": "t"}

    def down(request):
        raise httpx.ConnectError("refused")

    _serve(monkeypatch, down)
    assert TestClient(app).get("/api/news/feed").status_code == 503
