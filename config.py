"""PROJECT ALPHA — Central Configuration."""

import os
from pathlib import Path
from dotenv import load_dotenv

load_dotenv()

# --- Paths ---
BASE_DIR = Path(__file__).parent
DB_PATH = BASE_DIR / "alpha.db"
PROMPTS_DIR = BASE_DIR / "prompts"

# --- LLM ---
LLM_PROVIDER: str = os.getenv("LLM_PROVIDER", "claude")  # "claude" | "deepseek"

ANTHROPIC_API_KEY: str = os.getenv("ANTHROPIC_API_KEY", "")
DEEPSEEK_API_KEY: str = os.getenv("DEEPSEEK_API_KEY", "")

# Claude models
CLAUDE_MODEL = "claude-sonnet-4-6"
CLAUDE_QUICK_BUDGET = 1024      # low thinking for quick scan
CLAUDE_DEEP_BUDGET = 10000      # high thinking for deep analysis
CLAUDE_REFLECT_BUDGET = 8000    # high thinking for reflection

# DeepSeek models
DEEPSEEK_CHAT_MODEL = "deepseek-chat"
DEEPSEEK_REASONER_MODEL = "deepseek-reasoner"

# --- Bybit ---
BYBIT_API_KEY: str = os.getenv("BYBIT_API_KEY", "")
BYBIT_API_SECRET: str = os.getenv("BYBIT_API_SECRET", "")
BYBIT_TESTNET: bool = os.getenv("BYBIT_TESTNET", "true").lower() == "true"
BYBIT_DEMO: bool = os.getenv("BYBIT_DEMO", "false").lower() == "true"

# --- Telegram ---
TELEGRAM_BOT_TOKEN: str = os.getenv("TELEGRAM_BOT_TOKEN", "")
TELEGRAM_CHAT_ID: str = os.getenv("TELEGRAM_CHAT_ID", "")

# --- Data Sources ---
CRYPTOPANIC_API_KEY: str = os.getenv("CRYPTOPANIC_API_KEY", "")

# --- Trading Parameters ---
TRADING_PAIRS: list[str] = [
    p.strip() for p in os.getenv("TRADING_PAIRS", "BTC/USDT,ETH/USDT").split(",")
]
SCAN_INTERVAL_SEC: int = int(os.getenv("SCAN_INTERVAL_SEC", "120"))
MAX_POSITIONS: int = int(os.getenv("MAX_POSITIONS", "2"))
MAX_RISK_PER_TRADE_PCT: float = float(os.getenv("MAX_RISK_PER_TRADE_PCT", "7.0"))
DAILY_LOSS_LIMIT_PCT: float = float(os.getenv("DAILY_LOSS_LIMIT_PCT", "15.0"))
TOTAL_DRAWDOWN_LIMIT_PCT: float = float(os.getenv("TOTAL_DRAWDOWN_LIMIT_PCT", "30.0"))
MAX_EXPOSURE_PCT: float = float(os.getenv("MAX_EXPOSURE_PCT", "60.0"))

# Adaptive leverage brackets: confidence → max leverage
LEVERAGE_BRACKETS: list[tuple[float, int]] = [
    (0.90, 10),
    (0.85, 7),
    (0.80, 5),
    (0.75, 3),
]
MIN_CONFIDENCE: float = 0.75

# Pre-filter: minimum signals to fire before calling LLM
PRE_FILTER_MIN_SIGNALS: int = int(os.getenv("PRE_FILTER_MIN_SIGNALS", "2"))

# Risk
STOP_LOSS_ATR_MULTIPLIER: float = 1.75  # SL = ATR * multiplier
LIQUIDATION_BUFFER: float = 2.0          # SL must be 2x away from liquidation

# --- Backup ---
BACKUP_DIR: Path = BASE_DIR / "backups"
BACKUP_KEEP_DAYS: int = int(os.getenv("BACKUP_KEEP_DAYS", "30"))

# --- Web UI ---
WEB_HOST: str = os.getenv("WEB_HOST", "0.0.0.0")
WEB_PORT: int = int(os.getenv("WEB_PORT", "8080"))
