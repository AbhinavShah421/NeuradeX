"""
Main FastAPI Application
NeuradeX System
"""

import asyncio
import os
from contextlib import asynccontextmanager
from fastapi import FastAPI
from fastapi.middleware.cors import CORSMiddleware
from starlette.middleware.gzip import GZipMiddleware
import socketio
from app.config import settings
from app.database.postgres import init_postgres, close_postgres
from app.utils.redis_client import init_redis, close_redis
from app.api import gap_board, indices, news, paper_scorecard, stocks, predictions, portfolio, risk, orders, agent, backtest, auth, paper_trading, ai_engine, mlflow_proxy, sessions, user_settings, mutual_funds, delivery_paper, live_trading, system, recordings, monitor, supervisor
from app.websocket.socket_manager import sio
from app.ml_core.initializer import initialize_ml_models
from app.utils.groww_client import init_groww_client
from app.utils.elk_logger import setup_logging, get_logger
from app.middleware.logging_middleware import RequestLoggingMiddleware

# Bootstrap structured JSON logging → Elasticsearch + stdout
setup_logging()
logger = get_logger(__name__)


@asynccontextmanager
async def lifespan(app: FastAPI):
    # BACKEND_ROLE controls which background tasks start in this process:
    #   "api"    → HTTP-only; no session runner / ML sweeps (low CPU / memory)
    #   "runner" → session runner + ML sweeps only; no HTTP routes exposed
    #   "full"   → everything (default, single-container mode)
    _role = os.getenv("BACKEND_ROLE", "full").lower()
    logger.info("Starting NeuradeX System (role=%s)", _role,
                extra={"log_type": "app_lifecycle", "event": "startup", "role": _role})

    try:
        await init_postgres()
        await init_redis()

        # Load Groww credentials from DB (set via the UI). Never from .env.
        try:
            from sqlalchemy import text
            from app.database.postgres import AsyncSessionLocal
            async with AsyncSessionLocal() as _db:
                row = await _db.execute(
                    text("SELECT broker_api_key, broker_api_secret, COALESCE(broker_key_type, 'approval') "
                         "FROM users WHERE broker_api_key IS NOT NULL AND broker_api_key != '' LIMIT 1")
                )
                db_creds = row.fetchone()
            if db_creds and db_creds[0] and db_creds[1]:
                init_groww_client(db_creds[0], db_creds[1], db_creds[2])
                logger.info("Groww API client ready (credentials from DB, key_type=%s)", db_creds[2],
                            extra={"log_type": "app_lifecycle", "event": "groww_init", "key_type": db_creds[2]})
            else:
                logger.warning(
                    "No Groww credentials in DB — update them via the UI. Stock data will use simulation.",
                    extra={"log_type": "app_lifecycle", "event": "groww_skipped"},
                )
        except Exception as exc:
            logger.warning("Could not load Groww credentials from DB: %s", exc,
                           extra={"log_type": "app_lifecycle", "event": "groww_skipped"})

        logger.info("Loading ML models", extra={"log_type": "app_lifecycle", "event": "ml_init"})
        await initialize_ml_models()

        # ── Background tasks: only start in the appropriate role ─────────────
        # "api" role skips CPU/memory-heavy background work so the HTTP server
        # stays responsive. "runner" role skips routes but runs the compute tasks.
        # "full" (default) starts everything — single-container mode.

        if _role in ("full", "runner"):
            # Nightly pattern-memory refresh (replays real backtests after market close)
            try:
                from app.agents.memory_sweep import scheduled_sweep_loop
                app.state.memory_sweep_task = asyncio.create_task(scheduled_sweep_loop())
                logger.info("Pattern-memory nightly sweep scheduled",
                            extra={"log_type": "app_lifecycle", "event": "memory_sweep_scheduled"})
            except Exception as exc:
                logger.warning("Could not schedule memory sweep: %s", exc)

            # Gradient-Boosted P(up) model nightly auto-retrain
            try:
                from app.agents.pattern_model import gbm_autotrain_loop
                app.state.gbm_autotrain_task = asyncio.create_task(gbm_autotrain_loop())
                logger.info("GBM nightly auto-retrain scheduled",
                            extra={"log_type": "app_lifecycle", "event": "gbm_autotrain_scheduled"})
            except Exception as exc:
                logger.warning("Could not schedule GBM auto-retrain: %s", exc)

            # Nightly Elasticsearch log pruning. Both log indices are daily, so
            # this drops whole indices past the retention window — 67 indices
            # had accumulated with no ageing-out at all.
            try:
                from app.data.log_retention import log_retention_loop
                app.state.log_retention_task = asyncio.create_task(log_retention_loop())
                logger.info("ES log retention scheduled",
                            extra={"log_type": "app_lifecycle", "event": "log_retention_scheduled"})
            except Exception as exc:
                logger.warning("Could not schedule log retention: %s", exc)

            # Online pattern-model nightly auto-retrain. Until 2026-08-17 this
            # was only ever kicked by the backtest autopilot on a completed
            # day, so disabling that autopilot froze the model (last trained
            # 2026-07-09) with nothing reporting it.
            try:
                from app.agents.pattern_model import pattern_autotrain_loop
                app.state.pattern_autotrain_task = asyncio.create_task(pattern_autotrain_loop())
                logger.info("Pattern-model nightly auto-retrain scheduled",
                            extra={"log_type": "app_lifecycle", "event": "pattern_autotrain_scheduled"})
            except Exception as exc:
                logger.warning("Could not schedule pattern-model auto-retrain: %s", exc)

            # Nightly loss post-mortems. Previously reachable only through its
            # manual endpoint, so it last ran 2026-06-18 while losing trades kept
            # accumulating and the active-lessons cache the entry prompts read
            # went stale.
            try:
                from app.services.ai_engine_service import loss_learning_loop
                app.state.loss_learning_task = asyncio.create_task(loss_learning_loop())
                logger.info("Loss-learning nightly post-mortems scheduled",
                            extra={"log_type": "app_lifecycle", "event": "loss_learning_scheduled"})
            except Exception as exc:
                logger.warning("Could not schedule loss learning: %s", exc)

            # LLM rejection reviewer — the model aimed at the ~250k decisions
            # the gate declined rather than the ~600 it took. Runs after
            # counterfactual labelling so every verdict is immediately
            # scoreable against an outcome the model never saw.
            try:
                from app.services.llm_rejection_review import rejection_review_loop
                app.state.llm_rejection_task = asyncio.create_task(rejection_review_loop())
                logger.info("LLM rejection review scheduled",
                            extra={"log_type": "app_lifecycle",
                                   "event": "llm_rejection_review_scheduled"})
            except Exception as exc:
                logger.warning("Could not schedule LLM rejection review: %s", exc)

            # Keep the agent-culpability baseline warm. It is a full-corpus
            # scan (~1M decisions x ~12 agent votes) that two UI post-mortem
            # paths read; computing it inline took 107s on 2026-09-08 and blew
            # nginx's 90s timeout, so the first click after the 12h cache
            # expired returned 504. Those paths now serve it warm or not at
            # all, which only works if something keeps it warm.
            try:
                from app.services.session_postmortem import culpability_baseline_loop
                app.state.culpability_baseline_task = asyncio.create_task(
                    culpability_baseline_loop())
                logger.info("Agent culpability baseline warm-up scheduled",
                            extra={"log_type": "app_lifecycle",
                                   "event": "culpability_baseline_scheduled"})
            except Exception as exc:
                logger.warning("Could not schedule culpability baseline: %s", exc)

            # Background runner that advances live trading sessions server-side
            try:
                from app.api.sessions import session_runner_loop
                app.state.session_runner_task = asyncio.create_task(session_runner_loop())
                logger.info("Live session runner scheduled",
                            extra={"log_type": "app_lifecycle", "event": "session_runner_scheduled"})
            except Exception as exc:
                logger.warning("Could not start session runner: %s", exc)

            # Continuous 1-second tick capture → our own real-data dataset (Parquet).
            # Single writer (runner/full role only) so there are no cross-container
            # Parquet races.
            try:
                from app.data.candle_capture import candle_capture_loop
                app.state.candle_capture_task = asyncio.create_task(candle_capture_loop())
                logger.info("1s candle capture scheduled",
                            extra={"log_type": "app_lifecycle", "event": "candle_capture_scheduled"})
            except Exception as exc:
                logger.warning("Could not start candle capture: %s", exc)

            # Recordings maintenance — keeps the capture allowlist in sync with the
            # scheduled/active recordings across day rollovers.
            try:
                from app.api.recordings import recordings_maintenance_loop
                app.state.recordings_maint_task = asyncio.create_task(recordings_maintenance_loop())
                logger.info("recordings maintenance scheduled",
                            extra={"log_type": "app_lifecycle", "event": "recordings_maint_scheduled"})
            except Exception as exc:
                logger.warning("Could not start recordings maintenance: %s", exc)

            # Counterfactual learning — off-hours, labels the decisions sessions
            # declined against the recorded tick data and feeds RL / action-rates /
            # pattern-memory with full-information updates.
            try:
                from app.agents.counterfactual import counterfactual_loop
                app.state.counterfactual_task = asyncio.create_task(counterfactual_loop())
                logger.info("counterfactual learning scheduled",
                            extra={"log_type": "app_lifecycle", "event": "cf_loop_scheduled"})
            except Exception as exc:
                logger.warning("Could not start counterfactual learning: %s", exc)

        if _role in ("full", "api"):
            # Delivery (multi-day) paper-trading autopilot — ticks once a day
            try:
                from app.api.delivery_paper import delivery_autopilot_loop
                app.state.delivery_paper_task = asyncio.create_task(delivery_autopilot_loop())
                logger.info("Delivery paper autopilot scheduled",
                            extra={"log_type": "app_lifecycle", "event": "delivery_paper_scheduled"})
            except Exception as exc:
                logger.warning("Could not schedule delivery paper autopilot: %s", exc)

            # session_decisions is append-only and unbounded — a single backtest
            # sweep can add a quarter-million rows. Prune after the close.
            try:
                from app.data.retention import retention_loop
                app.state.retention_task = asyncio.create_task(retention_loop())
                logger.info("session_decisions retention scheduled",
                            extra={"log_type": "app_lifecycle", "event": "retention_scheduled"})
            except Exception as exc:
                logger.warning("Could not schedule retention: %s", exc)

            # Hold a valid Groww token across the trading window instead of
            # minting on the first candle fetch. Sits in the "api" gate so
            # exactly one process keeps it in both split and single-container
            # mode; the runner picks the result up from Redis.
            try:
                from app.utils.groww_client import token_keeper_loop
                app.state.groww_keeper_task = asyncio.create_task(token_keeper_loop())
                logger.info("Groww token keeper scheduled",
                            extra={"log_type": "app_lifecycle", "event": "groww_keeper_scheduled"})
            except Exception as exc:
                logger.warning("Could not schedule Groww token keeper: %s", exc)

        # Auto-squareoff loop — closes all MIS positions at 3:10 PM IST every trading day
        try:
            from app.api.live_trading import _auto_squareoff_loop
            app.state.live_squareoff_task = asyncio.create_task(_auto_squareoff_loop())
            logger.info("Live trading auto-squareoff scheduled",
                        extra={"log_type": "app_lifecycle", "event": "live_squareoff_scheduled"})
        except Exception as exc:
            logger.warning("Could not start live squareoff loop: %s", exc)

        # Auto-manage loop — reconciles the live book against Groww every minute
        # (so a trade placed by hand in the Groww app becomes visible and managed)
        # and lets the AI exit what is open when auto-execute is armed.
        try:
            from app.api.live_trading import _auto_manage_loop
            app.state.live_manage_task = asyncio.create_task(_auto_manage_loop())
            logger.info("Live trading auto-manage scheduled",
                        extra={"log_type": "app_lifecycle", "event": "live_manage_scheduled"})
        except Exception as exc:
            logger.warning("Could not start live auto-manage loop: %s", exc)

        # Autopilot now runs as its own microservice (autopilot-service:8015) — it
        # owns the paper + backtest training loops and starts sessions via the API.
        # The backend only reads/writes the enable flags and serves status.

        # Angel One (SmartAPI) real-time LTP feed for paper trading (optional —
        # only starts if ANGEL_* credentials are configured; else Yahoo is used).
        try:
            from app.utils.angel_client import init_angel_client, angel_poll_loop
            if init_angel_client():
                app.state.angel_task = asyncio.create_task(angel_poll_loop())
                logger.info("Angel One live feed scheduled",
                            extra={"log_type": "app_lifecycle", "event": "angel_scheduled"})
        except Exception as exc:
            logger.warning("Could not start Angel One feed: %s", exc)

        logger.info(
            "Application startup complete",
            extra={"log_type": "app_lifecycle", "event": "startup_complete"},
        )
    except Exception as e:
        logger.error(
            "Startup error",
            extra={"log_type": "app_lifecycle", "event": "startup_error", "error": str(e)},
            exc_info=True,
        )
        raise

    yield

    logger.info("Shutting down application", extra={"log_type": "app_lifecycle", "event": "shutdown"})
    try:
        for _attr in ("memory_sweep_task", "gbm_autotrain_task", "delivery_paper_task",
                      "session_runner_task", "candle_capture_task", "scanner_task",
                      "autopilot_task", "angel_task", "live_squareoff_task",
                      "recordings_maint_task", "counterfactual_task"):
            task = getattr(app.state, _attr, None)
            if task:
                task.cancel()
        await close_postgres()
        await close_redis()
        logger.info("Cleanup complete", extra={"log_type": "app_lifecycle", "event": "shutdown_complete"})
    except Exception as e:
        logger.error(
            "Shutdown error",
            extra={"log_type": "app_lifecycle", "event": "shutdown_error", "error": str(e)},
            exc_info=True,
        )


# Create FastAPI app
app = FastAPI(
    title="NeuradeX",
    description="AI-powered real-time market intelligence platform",
    version="1.0.0",
    lifespan=lifespan,
)

# Request/response logging (must be added before CORS so request_id is set early)
app.add_middleware(RequestLoggingMiddleware)

# CORS middleware
app.add_middleware(
    CORSMiddleware,
    allow_origins=settings.ALLOWED_ORIGINS,
    allow_credentials=True,
    allow_methods=["*"],
    allow_headers=["*"],
)

# GZIP compression
app.add_middleware(GZipMiddleware, minimum_size=1000)


@app.get("/")
async def root():
    return {"message": "NeuradeX System", "status": "running", "docs": "/docs"}


@app.get("/health")
async def health_check():
    return {"status": "healthy", "service": "stock-prediction-api"}


# Include routers
app.include_router(auth.router, prefix="/api/auth", tags=["auth"])
app.include_router(stocks.router, prefix="/api/stocks", tags=["stocks"])
app.include_router(predictions.router, prefix="/api/predictions", tags=["predictions"])
app.include_router(portfolio.router, prefix="/api/portfolio", tags=["portfolio"])
app.include_router(risk.router, prefix="/api/risk", tags=["risk"])
app.include_router(orders.router, prefix="/api/orders", tags=["orders"])
app.include_router(agent.router, prefix="/api/agent", tags=["agent"])
app.include_router(backtest.router, prefix="/api/backtest", tags=["backtest"])
app.include_router(paper_trading.router, prefix="/api/paper-trading", tags=["paper-trading"])
app.include_router(ai_engine.router, prefix="/api/ai-engine", tags=["ai-engine"])
app.include_router(mlflow_proxy.router, prefix="/api/mlflow", tags=["mlflow"])
app.include_router(sessions.router, prefix="/api/sessions", tags=["sessions"])
app.include_router(recordings.router, prefix="/api/recordings", tags=["recordings"])
app.include_router(user_settings.router, prefix="/api/settings", tags=["settings"])
app.include_router(mutual_funds.router, prefix="/api/mutual-funds", tags=["mutual-funds"])
app.include_router(delivery_paper.router, prefix="/api/delivery-paper", tags=["delivery-paper"])
app.include_router(live_trading.router, prefix="/api/live-trading", tags=["live-trading"])
app.include_router(system.router, prefix="/api/system", tags=["system"])
app.include_router(monitor.router, prefix="/api/monitor", tags=["monitor"])
app.include_router(supervisor.router, prefix="/api/supervisor", tags=["supervisor"])
app.include_router(news.router, prefix="/api/news", tags=["news"])
app.include_router(gap_board.router, prefix="/api/gap-board", tags=["gap-board"])
app.include_router(indices.router, prefix="/api/indices", tags=["indices"])
app.include_router(paper_scorecard.router, prefix="/api/paper-scorecard", tags=["paper-scorecard"])

# Socket.IO ASGI app
app_sio = socketio.ASGIApp(sio, app)

if __name__ == "__main__":
    import uvicorn
    uvicorn.run(
        "main:app_sio",
        host=settings.API_HOST,
        port=settings.API_PORT,
        reload=settings.DEBUG,
        log_level="info",
    )
