"""The gap board proxy: login required, long list dropped, clean 503."""
import httpx
import pytest
from fastapi import FastAPI
from fastapi.testclient import TestClient

from app.api import gap_board
from app.api.auth import get_current_user


@pytest.fixture
def app():
    a = FastAPI()
    a.include_router(gap_board.router, prefix="/api/gap-board")
    return a


def _serve(monkeypatch, handler):
    real = httpx.AsyncClient
    monkeypatch.setattr(gap_board.httpx, "AsyncClient",
                        lambda **kw: real(transport=httpx.MockTransport(handler), **kw))


def test_needs_a_login(app):
    assert TestClient(app).get("/api/gap-board").status_code == 401


def test_joins_board_and_grades(app, monkeypatch):
    app.dependency_overrides[get_current_user] = lambda: {"sub": "t"}
    days = []

    def ok(request):
        if request.url.path == "/gap-board/grades":
            return httpx.Response(200, json={"summary": {"n_days": 0}, "days": []})
        days.append(request.url.params.get("day"))
        return httpx.Response(200, json={"board": {"day": "2026-12-17", "eligible_symbols": ["A"]},
                                         "last_error": None})

    _serve(monkeypatch, ok)
    d = TestClient(app).get("/api/gap-board?day=2026-12-17").json()["data"]
    assert d["board"] == {"day": "2026-12-17"} and d["grades"]["summary"]["n_days"] == 0
    assert days == ["2026-12-17"]
    assert TestClient(app).get("/api/gap-board?day=x").status_code == 422


def test_scanner_without_the_board_is_a_503(app, monkeypatch):
    app.dependency_overrides[get_current_user] = lambda: {"sub": "t"}
    _serve(monkeypatch, lambda r: httpx.Response(404, json={"detail": "Not Found"}))
    assert TestClient(app).get("/api/gap-board").status_code == 503
