"""The scanner's shadow opening gap board, for checking its work by hand.

A login-gated, read-only pass-through to stock-scanner. SHADOW ONLY: no
trading path reads the board.
"""
from __future__ import annotations

import asyncio
from datetime import date

import httpx
from fastapi import APIRouter, Depends, HTTPException

from app.api.auth import get_current_user
from app.config import settings
from app.utils.elk_logger import get_logger

logger = get_logger(__name__)
router = APIRouter()


@router.get("")
async def gap_board(day: date | None = None, _user: dict = Depends(get_current_user)):
    """One board (the latest, or a past `day`) plus the graded track record."""
    base = settings.SCANNER_SERVICE_URL
    try:
        async with httpx.AsyncClient(timeout=10.0) as client:
            b, g = await asyncio.gather(
                client.get(f"{base}/gap-board", params={"day": str(day)} if day else None),
                client.get(f"{base}/gap-board/grades"))
            b.raise_for_status()
            g.raise_for_status()
            body, grades = b.json(), g.json()
    except (httpx.HTTPError, ValueError) as e:
        logger.warning("gap board unavailable: %s: %s", type(e).__name__, e)
        raise HTTPException(503, "The stock scanner is not responding")
    board = body.get("board")
    if board:
        board.pop("eligible_symbols", None)      # ~650 tickers the page never shows
    return {"status": "success", "data": {"board": board, "last_error": body.get("last_error"),
                                          "grades": grades}}
