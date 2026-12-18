"""
Configuration settings for the application
"""

from pydantic_settings import BaseSettings
from pydantic import model_validator


class Settings(BaseSettings):
    """Application settings"""

    # App settings
    APP_NAME: str = "NeuradeX"
    DEBUG: bool = True
    API_HOST: str = "0.0.0.0"
    API_PORT: int = 8000

    # CORS settings
    ALLOWED_ORIGINS: list[str] = [
        "http://localhost:3000",
        "http://localhost:8000",
        "http://127.0.0.1:3000",
        "http://127.0.0.1:8000"
    ]

    # Database - PostgreSQL
    POSTGRES_HOST: str = "postgres"
    POSTGRES_PORT: int = 5432
    POSTGRES_USER: str = "stock_user"
    POSTGRES_PASSWORD: str = "stock_password"
    POSTGRES_DB: str = "stock_prediction_db"
    POSTGRES_URL: str = ""

    # Redis
    REDIS_HOST: str = "redis"
    REDIS_PORT: int = 6379
    REDIS_DB: int = 0
    REDIS_PASSWORD: str = ""
    REDIS_URL: str = ""

    # RabbitMQ
    RABBITMQ_HOST: str = "rabbitmq"
    RABBITMQ_PORT: int = 5672
    RABBITMQ_USER: str = "guest"
    RABBITMQ_PASSWORD: str = "guest"
    RABBITMQ_URL: str = ""

    # LLM Settings
    # Provider selection: "auto" uses Anthropic when ANTHROPIC_API_KEY is set,
    # otherwise falls back to Ollama. Force one with "anthropic" / "ollama", or
    # disable LLM entirely with "off".
    LLM_PROVIDER: str = "auto"          # auto | anthropic | ollama | off

    # Anthropic (Claude) — used when a key is present
    ANTHROPIC_API_KEY: str = ""
    ANTHROPIC_MODEL: str = "claude-haiku-4-5-20251001"
    ANTHROPIC_BASE_URL: str = "https://api.anthropic.com"

    # Angel One (SmartAPI) — real-time NSE LTP for paper trading. Optional; when
    # unset, live data uses the Yahoo feed. Get these at smartapi.angelbroking.com.
    ANGEL_API_KEY: str = ""
    ANGEL_CLIENT_CODE: str = ""
    ANGEL_PIN: str = ""
    ANGEL_TOTP_SECRET: str = ""
    ANGEL_POLL_SECS: int = 3

    # Ollama (local) — runs on the host; host.docker.internal reaches it from Docker
    LLM_MODEL: str = "llama3.2"          # ollama model
    LLM_API_URL: str = "http://host.docker.internal:11434"
    LLM_MAX_TOKENS: int = 512
    LLM_TEMPERATURE: float = 0.7

    # Optional TradingAgents-style analyst debate. Shadow-only: this review is
    # recorded for evaluation and never participates in a trading decision.
    TRADINGAGENTS_SHADOW_REVIEW_ENABLED: bool = False
    TRADINGAGENTS_SHADOW_REVIEW_TIMEOUT: float = 8.0

    # Auth / JWT
    JWT_SECRET: str = "neuradex-jwt-secret-change-in-production"
    JWT_EXPIRE_HOURS: int = 24

    # SMTP (email OTP)
    SMTP_HOST: str = "smtp.gmail.com"
    SMTP_PORT: int = 587
    SMTP_USER: str = ""
    SMTP_PASSWORD: str = ""
    SMTP_FROM: str = "NeuradeX <noreply@neuradex.in>"

    # Twilio (WhatsApp OTP)
    TWILIO_ACCOUNT_SID: str = ""
    TWILIO_AUTH_TOKEN: str = ""
    TWILIO_WHATSAPP_FROM: str = "whatsapp:+14155238886"  # Twilio sandbox number

    # Groww Trading API
    GROWW_API_KEY: str = ""
    GROWW_API_SECRET: str = ""

    # API Keys (for external services)
    ALPHA_VANTAGE_KEY: str = ""
    NEWSAPI_KEY: str = ""
    OPENAI_API_KEY: str = ""

    # ML Model settings
    MODEL_UPDATE_INTERVAL: int = 3600
    PREDICTION_CONFIDENCE_THRESHOLD: float = 0.5

    # Socket.IO settings
    SOCKETIO_ASYNC_MODE: str = "asgi"
    SOCKETIO_CORS_ALLOWED_ORIGINS: list[str] = ["*"]

    # Internal service URLs
    FEEDBACK_SERVICE_URL: str = "http://feedback-service:8012"
    SCANNER_SERVICE_URL: str = "http://stock-scanner:8014"
    AUTOPILOT_SERVICE_URL: str = "http://autopilot-service:8015"
    NEWS_SERVICE_URL: str = "http://news-service:8017"

    # The agents are INTRADAY. The multi-day strategy backtester (SMA/MACD swing
    # trades held for days/months) must NOT train the intraday ensemble weights/
    # RL — that pollutes the learning signal. Intraday training comes from paper +
    # replay sessions. Leave off unless you specifically want swing-trade training.
    TRAIN_FROM_STRATEGY_BACKTEST: bool = False

    # Intraday trade costs (basis points) so simulated P&L is net-of-cost.
    TRADE_SLIPPAGE_BPS: float = 2.0     # per side — spread/slippage on the fill
    # Brokerage is the LOWER of a flat cap and a percentage (Groww: Rs20 / 0.05%),
    # so it is not a basis-point constant — it depends on order value. The old
    # flat TRADE_FEE_BPS=3.0 understated it by ~40% at the Rs5k positions this
    # system trades, and omitted stamp duty entirely.
    TRADE_BROKERAGE_PCT: float = 0.05   # per side, % of turnover
    TRADE_BROKERAGE_CAP: float = 20.0   # per side, rupees — binds above ~Rs40,000
    TRADE_EXCHANGE_BPS: float = 0.297   # per side — NSE transaction charge
    TRADE_GST_PCT: float = 18.0         # on brokerage + exchange, not on taxes
    TRADE_STT_BPS: float = 2.5          # sell side — Securities Transaction Tax
    TRADE_STAMP_BPS: float = 0.3        # buy side — stamp duty (0.003%)
    # Position size used when a caller asks for a cost rate without naming one.
    # Median executed position is ~Rs5,003 — reporting against a larger, cheaper
    # size is how a losing strategy looks viable on paper.
    TRADE_TYPICAL_TURNOVER: float = 5000.0

    # Trade gate — how selective session entries are. Switchable at runtime from
    # the dashboard (stored in Redis); this is the default.
    #   strict → fewest trades, highest conviction (ensemble must vote BUY)
    #   gentle → balanced (timing setup + ensemble not bearish + confidence floor)
    #   loose  → most trades (timing setup + ensemble not bearish)
    TRADE_GATE: str = "gentle"

    # Pattern-memory nightly refresh (replays real backtests to keep the bank fresh)
    MEMORY_SWEEP_ENABLED: bool = True
    MEMORY_SWEEP_HOUR_IST: int = 2        # run at ~02:00 IST (after market close)
    MEMORY_SWEEP_LOOKBACK_DAYS: int = 730 # 2 years of daily candles per symbol

    # Loss learning (post-mortems on losing trades). This only ever existed as a
    # manual POST /ai-engine/loss-learning/run endpoint, so it ran exactly as
    # often as somebody remembered to call it — the last time was 2026-06-18,
    # leaving 60 post-mortems and a stale lessons cache while the losing trades
    # kept accumulating. Runs at 03:00 IST, an hour after the memory sweep, so
    # the two LLM-backed jobs don't contend for ollama.
    LOSS_LEARNING_ENABLED: bool = True
    LOSS_LEARNING_HOUR_IST: int = 3
    LOSS_LEARNING_LIMIT: int = 200        # recent trades scanned per run
    LOSS_LEARNING_MAX_NEW: int = 25       # new post-mortems per run (LLM calls)

    # LLM rejection reviewer — points the model at what the gate THREW AWAY
    # rather than what it accepted. Runs at 04:00 IST, after counterfactual
    # labelling, so every verdict is scoreable against a known outcome the
    # model never saw. Shadow only; see services/llm_rejection_review.py.
    LLM_REJECTION_REVIEW_ENABLED: bool = True
    LLM_REJECTION_REVIEW_HOUR_IST: int = 4
    LLM_REJECTION_REVIEW_CAP: int = 40    # LLM calls per nightly sweep

    # Gradient-Boosted P(up) model nightly auto-retrain (rotates the universe so it
    # strengthens over successive runs, like the pattern model)
    GBM_AUTOTRAIN_ENABLED: bool = True
    GBM_AUTOTRAIN_HOUR_IST: int = 3       # ~03:00 IST, after the memory sweep
    GBM_AUTOTRAIN_MAX_SYMBOLS: int = 250  # universe slice per nightly run

    @model_validator(mode='after')
    def compute_urls(self) -> 'Settings':
        if not self.POSTGRES_URL:
            self.POSTGRES_URL = (
                f"postgresql+asyncpg://{self.POSTGRES_USER}:{self.POSTGRES_PASSWORD}"
                f"@{self.POSTGRES_HOST}:{self.POSTGRES_PORT}/{self.POSTGRES_DB}"
            )
        if not self.REDIS_URL:
            if self.REDIS_PASSWORD:
                self.REDIS_URL = f"redis://:{self.REDIS_PASSWORD}@{self.REDIS_HOST}:{self.REDIS_PORT}/{self.REDIS_DB}"
            else:
                self.REDIS_URL = f"redis://{self.REDIS_HOST}:{self.REDIS_PORT}/{self.REDIS_DB}"
        if not self.RABBITMQ_URL:
            self.RABBITMQ_URL = (
                f"amqp://{self.RABBITMQ_USER}:{self.RABBITMQ_PASSWORD}"
                f"@{self.RABBITMQ_HOST}:{self.RABBITMQ_PORT}/"
            )
        return self

    class Config:
        env_file = ".env"
        case_sensitive = True


# Global settings instance
settings = Settings()
