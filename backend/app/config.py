import os
from dotenv import load_dotenv
load_dotenv()

APP_MODE = os.getenv("APP_MODE", "paper").lower()
STARTING_CAPITAL = float(os.getenv("STARTING_CAPITAL", "100000"))   # ₹1 lakh default
MAX_RISK_PER_TRADE = float(os.getenv("MAX_RISK_PER_TRADE", "500"))  # 0.5% of ₹1L
MAX_TRADES_PER_DAY = int(os.getenv("MAX_TRADES_PER_DAY", "5"))
MAX_OPEN_POSITIONS = int(os.getenv("MAX_OPEN_POSITIONS", "2"))

OPENAI_API_KEY = os.getenv("OPENAI_API_KEY", "")
OPENAI_MODEL = os.getenv("OPENAI_MODEL", "gpt-4o")

UPSTOX_CLIENT_ID = os.getenv("UPSTOX_CLIENT_ID", "")
UPSTOX_CLIENT_SECRET = os.getenv("UPSTOX_CLIENT_SECRET", "")
UPSTOX_REDIRECT_URI = os.getenv("UPSTOX_REDIRECT_URI", "http://127.0.0.1:8000/api/broker/upstox/callback")
UPSTOX_ACCESS_TOKEN = os.getenv("UPSTOX_ACCESS_TOKEN", "")
UPSTOX_MODE = os.getenv("UPSTOX_MODE", "sandbox").lower()
UPSTOX_SANDBOX_TOKEN = os.getenv("UPSTOX_SANDBOX_TOKEN", "")

LIVE_TRADING_ENABLED = os.getenv("LIVE_TRADING_ENABLED", "false").lower() == "true"
LIVE_TRADING_ACK = os.getenv("LIVE_TRADING_ACK", "")

if APP_MODE not in {"paper", "sandbox"}:
    raise RuntimeError("APP_MODE must be paper or sandbox in this build.")
if UPSTOX_MODE not in {"sandbox", "live"}:
    raise RuntimeError("UPSTOX_MODE must be sandbox or live.")

AI_WEB_SEARCH_ENABLED = os.getenv("AI_WEB_SEARCH_ENABLED", "true").lower() == "true"

INTELLIGENCE_MAX_AGE_MINUTES = int(os.getenv("INTELLIGENCE_MAX_AGE_MINUTES", "60"))

# ── Research stack (SearXNG for evidence, NVIDIA NIM / OpenAI for synthesis) ──
SEARXNG_URL = os.getenv("SEARXNG_URL", "http://127.0.0.1:8080").rstrip("/")
SEARXNG_CACHE_SECONDS = int(os.getenv("SEARXNG_CACHE_SECONDS", "300"))
NVIDIA_API_KEY = os.getenv("NVIDIA_API_KEY", "")
NVIDIA_BASE_URL = os.getenv("NVIDIA_BASE_URL", "https://integrate.api.nvidia.com/v1").rstrip("/")
NVIDIA_MODEL = os.getenv("NVIDIA_MODEL", "meta/llama-3.3-70b-instruct")

# ── Stock desk (app/stocks): Indian and US stocks ──
# Read-only market data credentials. Orders use the daily Upstox login instead (see app/stocks/broker.py).
UPSTOX_ANALYTICS_TOKEN = os.getenv("UPSTOX_ANALYTICS_TOKEN", "") or UPSTOX_ACCESS_TOKEN
ALPACA_API_KEY_ID = os.getenv("ALPACA_API_KEY_ID", "")
ALPACA_API_SECRET_KEY = os.getenv("ALPACA_API_SECRET_KEY", "")
STOCKS_DB_PATH = os.getenv("STOCKS_DB_PATH", "./data/stocks.db")
STOCKS_ENGINE_ENABLED = os.getenv("STOCKS_ENGINE_ENABLED", "true").lower() == "true"

# Real orders. The database and the login file sit next to the paper database unless set.
STOCKS_LIVE_DB_PATH = os.getenv("STOCKS_LIVE_DB_PATH", "") or os.path.join(os.path.dirname(STOCKS_DB_PATH), "stocks-live.db")
UPSTOX_SESSION_PATH = os.getenv("UPSTOX_SESSION_PATH", "") or os.path.join(os.path.dirname(STOCKS_DB_PATH), "upstox-session.json")
LIVE_MAX_ORDER_INR = float(os.getenv("LIVE_MAX_ORDER_INR", "30000"))
LIVE_MAX_BUYS_PER_DAY = int(os.getenv("LIVE_MAX_BUYS_PER_DAY", "5"))
if not (0 < LIVE_MAX_ORDER_INR < float("inf")) or LIVE_MAX_BUYS_PER_DAY < 0:
    raise RuntimeError("LIVE_MAX_ORDER_INR must be a positive amount and LIVE_MAX_BUYS_PER_DAY can't be negative.")

# ── Scanner (app/scanner): every liquid stock and option underlying, paper trades only ──
# Uses the same read-only data credentials as the stock desk.
SCANNER_DB_PATH = os.getenv("SCANNER_DB_PATH", "") or os.path.join(os.path.dirname(STOCKS_DB_PATH), "scanner.db")
SCANNER_ENABLED = os.getenv("SCANNER_ENABLED", "true").lower() == "true"
