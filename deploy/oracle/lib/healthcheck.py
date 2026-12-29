"""Check Trabot and tell the downtime monitor whether it is healthy.

HEALTHCHECK_URL (in /etc/trabot/ops.env) is a healthchecks.io ping address. The monitor
emails when pings stop, which also covers the whole server being gone.
HEALTHCHECK_TRADES_URL is an optional second check. It fails while a trade needs the owner's attention.
After three failed backend checks in a row, the backend is restarted.
"""
import json
import os
import shutil
import subprocess
import sys
import time
import urllib.error
import urllib.request
from datetime import datetime, timezone
from pathlib import Path

BASE = os.getenv("TRABOT_LOCAL_URL", "http://127.0.0.1:8088")
BACKUPS = Path(os.getenv("TRABOT_BACKUP_DIR", "/var/backups/trabot"))
FAILURES = Path(os.getenv("TRABOT_FAILURE_FILE", "/run/trabot-health-failures"))
HEARTBEAT_LIMIT = 300
BACKUP_LIMIT = 30 * 3600


def get(path: str) -> bytes:
    with urllib.request.urlopen(BASE + path, timeout=10) as response:
        return response.read()


def engine_ages(status: dict) -> list[float]:
    """Seconds since each market's engine last ran. Empty when there is no engine or no run yet."""
    if "stock_engine_age_seconds" in status:
        return [age for age in status["stock_engine_age_seconds"].values() if age is not None]
    try:  # versions without the login show this on the overview instead
        markets = json.loads(get("/api/stocks/overview")).get("markets", [])
    except urllib.error.HTTPError as exc:
        if exc.code in (401, 404):  # needs a login, or has no stock engine
            return []
        raise
    now = datetime.now(timezone.utc)
    return [(now - datetime.fromisoformat(m["heartbeat"])).total_seconds() for m in markets if m.get("heartbeat")]


def check_backend() -> tuple[list[str], str]:
    """Return (problems that a restart may fix, short description of the bot's state)."""
    try:
        try:
            status = json.loads(get("/api/health"))
        except urllib.error.HTTPError as exc:
            if exc.code != 404:  # 404: this version has no login and no health route
                raise
            status = json.loads(get("/api/status"))
    except Exception as exc:
        return [f"backend not answering ({type(exc).__name__})"], "unknown"
    try:
        ages = engine_ages(status)
    except Exception as exc:
        return [f"stock engine status unreadable ({type(exc).__name__})"], "unknown"
    problems = [f"stock engine stalled for {int(age // 60)} min" for age in ages if age > HEARTBEAT_LIMIT]
    bot = str(status.get("bot_status", "unknown"))
    if os.getenv("LIVE_TRADING_ENABLED", "").lower() == "true":
        bot += ", real orders allowed on this server"
    return problems, bot


def check_server() -> list[str]:
    problems = []
    try:
        if b"<html" not in get("/").lower():
            problems.append("dashboard page is wrong")
    except Exception as exc:
        problems.append(f"dashboard not served ({type(exc).__name__})")
    usage = shutil.disk_usage("/")
    if usage.used / usage.total > 0.9:
        problems.append("disk is over 90% full")
    marker = BACKUPS / "last-success"
    if not marker.exists() or time.time() - marker.stat().st_mtime > BACKUP_LIMIT:
        problems.append("no successful backup in the last 30 hours")
    if shutil.which("tailscale"):
        out = subprocess.run(["tailscale", "status", "--json"], capture_output=True, text=True, timeout=20)
        try:
            online = json.loads(out.stdout).get("BackendState") == "Running"
        except ValueError:
            online = False
        if not online:
            problems.append("private network (Tailscale) is down")
    return problems


def restart_if_stuck(backend_ok: bool) -> str | None:
    if backend_ok:
        FAILURES.unlink(missing_ok=True)
        return None
    count = int(FAILURES.read_text()) + 1 if FAILURES.exists() else 1
    if count < 3:
        FAILURES.write_text(str(count))
        return None
    FAILURES.unlink(missing_ok=True)
    subprocess.run(["systemctl", "restart", "--no-block", "trabot.service"], check=False)
    return "backend restarted automatically"


def ping(ok: bool, message: str, setting: str = "HEALTHCHECK_URL") -> None:
    url = os.getenv(setting, "").strip().rstrip("/")
    if not url:
        return
    try:
        request = urllib.request.Request(url if ok else url + "/fail", data=message.encode(), method="POST")
        with urllib.request.urlopen(request, timeout=15):
            pass
    except Exception as exc:
        print(f"Could not reach the downtime monitor ({type(exc).__name__})", file=sys.stderr)


def check_trades() -> str:
    """What needs attention, or an empty string. Not being able to tell counts as a problem."""
    script = Path(__file__).with_name("attention.py")
    try:
        out = subprocess.run(["runuser", "-u", "trabot", "--", "/usr/bin/python3", "-I", str(script)],
                             capture_output=True, text=True, timeout=30)
    except (OSError, subprocess.SubprocessError):
        return "the alerts could not be read"
    return out.stdout.strip() if out.returncode == 0 else "the alerts could not be read"


def main() -> int:
    backend, bot = check_backend()
    problems = backend + check_server()
    action = restart_if_stuck(not backend)
    if action:
        problems.append(action)
    message = ("Problems: " + "; ".join(problems)) if problems else f"OK. Bot status: {bot}"
    print(message)
    ping(not problems, message)
    if os.getenv("HEALTHCHECK_TRADES_URL", "").strip():
        trades = check_trades()
        print(f"Trades: {trades or 'OK'}")
        ping(not trades, f"{trades}. Open the Trabot dashboard." if trades else "OK", "HEALTHCHECK_TRADES_URL")
    return 1 if problems else 0


if __name__ == "__main__":
    sys.exit(main())
