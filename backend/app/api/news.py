"""News feed for the News page — a login-gated pass-through to news-service.

news-service has no auth of its own and is bound to localhost, while this API
is reachable over the public URL, so the login check lives here. Read only:
the news-service endpoints that change anything are not exposed.

INFORMATION ONLY: no trading path reads this.
"""
from __future__ import annotations

from typing import Literal

import httpx
from fastapi import APIRouter, Depends, HTTPException, Query

from app.api.auth import get_current_user
from app.config import settings
from app.utils.elk_logger import get_logger

logger = get_logger(__name__)
router = APIRouter()


@router.get("/feed")
async def news_feed(
    view: Literal["important", "news", "filings", "deals", "everything"] = "important",
    hours: float = Query(24, gt=0, le=168),
    symbol: str | None = Query(None, max_length=20),
    direction: Literal["positive", "negative", "neutral", "mixed"] | None = None,
    q: str | None = Query(None, max_length=80),
    limit: int = Query(100, ge=1, le=300),
    _user: dict = Depends(get_current_user),
):
    params = {k: v for k, v in {"view": view, "hours": hours, "symbol": symbol,
                                "direction": direction, "q": q, "limit": limit}.items() if v}
    try:
        async with httpx.AsyncClient(timeout=10.0) as client:
            r = await client.get(f"{settings.NEWS_SERVICE_URL}/feed", params=params)
            r.raise_for_status()
            return {"status": "success", "data": r.json()}
    except (httpx.HTTPError, ValueError) as e:
        logger.warning("news feed unavailable: %s: %s", type(e).__name__, e)
        raise HTTPException(503, "The news service is not responding")
