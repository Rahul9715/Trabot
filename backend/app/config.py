import os
from dotenv import load_dotenv
load_dotenv()

APP_MODE = os.getenv("APP_MODE", "paper").lower()
STARTING_CAPITAL = float(os.getenv("STARTING_CAPITAL", "20000"))
MAX_RISK_PER_TRADE = float(os.getenv("MAX_RISK_PER_TRADE", "50"))
MAX_TRADES_PER_DAY = int(os.getenv("MAX_TRADES_PER_DAY", "2"))
MAX_DAILY_LOSS = float(os.getenv("MAX_DAILY_LOSS", "100"))

# Hard ceilings for limits edited from the dashboard. The server rejects any
# value above these. Raise them only deliberately in your local .env.
MAX_RISK_PER_TRADE_CEILING = float(os.getenv("MAX_RISK_PER_TRADE_CEILING", "100"))
MAX_TRADES_PER_DAY_CEILING = int(os.getenv("MAX_TRADES_PER_DAY_CEILING", "20"))
MAX_DAILY_LOSS_CEILING = float(os.getenv("MAX_DAILY_LOSS_CEILING", "500"))
MAX_OPEN_POSITIONS = int(os.getenv("MAX_OPEN_POSITIONS", "1"))

OPENAI_API_KEY = os.getenv("OPENAI_API_KEY", "")
OPENAI_MODEL = os.getenv("OPENAI_MODEL", "gpt-5")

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
if not (0 < MAX_RISK_PER_TRADE <= MAX_RISK_PER_TRADE_CEILING):
    raise RuntimeError("MAX_RISK_PER_TRADE must be > 0 and <= MAX_RISK_PER_TRADE_CEILING.")
if not (1 <= MAX_TRADES_PER_DAY <= MAX_TRADES_PER_DAY_CEILING):
    raise RuntimeError("MAX_TRADES_PER_DAY must be >= 1 and <= MAX_TRADES_PER_DAY_CEILING.")
if not (0 < MAX_DAILY_LOSS <= MAX_DAILY_LOSS_CEILING):
    raise RuntimeError("MAX_DAILY_LOSS must be > 0 and <= MAX_DAILY_LOSS_CEILING.")
if MAX_DAILY_LOSS < MAX_RISK_PER_TRADE:
    raise RuntimeError("MAX_DAILY_LOSS must be >= MAX_RISK_PER_TRADE.")
if MAX_DAILY_LOSS_CEILING > STARTING_CAPITAL:
    raise RuntimeError("MAX_DAILY_LOSS_CEILING must not exceed STARTING_CAPITAL.")
if UPSTOX_MODE not in {"sandbox", "live"}:
    raise RuntimeError("UPSTOX_MODE must be sandbox or live.")

AI_WEB_SEARCH_ENABLED = os.getenv("AI_WEB_SEARCH_ENABLED", "true").lower() == "true"

INTELLIGENCE_MAX_AGE_MINUTES = int(os.getenv("INTELLIGENCE_MAX_AGE_MINUTES", "60"))
