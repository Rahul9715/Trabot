"""Print what needs the owner's attention, such as a stop that can't sell. Prints nothing when all is well.

Reads the alerts in Trabot's databases, as the trabot user. The text goes to an outside service,
so it holds counts only: no shares, amounts or account details.
"""
import json
import os
import sqlite3
import sys
from datetime import datetime, timedelta, timezone
from pathlib import Path

DATA = Path(os.getenv("TRABOT_DATA_DIR", "/var/lib/trabot"))
REAL = "stocks-live.db"
# These stay open until they are dealt with. Any other error counts only if it keeps coming back,
# so a brief connection problem sends no email.
LASTING = {"gate", "login", "audit", "calendar"}
KEEPS_FAILING = timedelta(minutes=10)
SCAN_KEEPS_FAILING = timedelta(hours=16)   # Upstox can publish a day's prices as late as 7 AM the next morning
STILL_HAPPENING = timedelta(hours=1)
OWN_HALTS = {"Halted by you", "Emergency kill switch pressed"}


def counts(code: str, since: str, updated: str, now: datetime) -> bool:
    if ":" in code or code in LASTING:
        return True
    limit = SCAN_KEEPS_FAILING if code == "scan" else KEEPS_FAILING
    return (now - datetime.fromisoformat(since) >= limit
            and now - datetime.fromisoformat(updated) <= STILL_HAPPENING)


def read(path: Path, now: datetime) -> tuple[int, bool]:
    """(open errors, whether Trabot halted this book itself)"""
    con = sqlite3.connect(f"file:{path}?mode=ro", uri=True, timeout=10)
    try:
        tables = {r[0] for r in con.execute("SELECT name FROM sqlite_master WHERE type='table'")}
        if not {"alerts", "kv"} <= tables:
            return 0, False
        errors = sum(counts(*row, now) for row in
                     con.execute("SELECT code, since, updated_at FROM alerts WHERE level='ERROR'"))
        halt = con.execute("SELECT v FROM kv WHERE k='halt'").fetchone()
        reason = json.loads(halt[0]) if halt else None
        return errors, bool(reason) and reason not in OWN_HALTS
    finally:
        con.close()


def summary(data: Path, now: datetime) -> str:
    parts = []
    for path in sorted(data.glob("*.db"), key=lambda p: p.name != REAL):   # real money first
        kind = "REAL MONEY" if path.name == REAL else "paper"
        errors, halted = read(path, now)
        if errors:
            parts.append(f"{kind}: {errors} open problem{'s' if errors > 1 else ''}")
        if halted:
            parts.append(f"{kind}: trading was halted automatically")
    return "; ".join(parts)


if __name__ == "__main__":
    found = summary(DATA, datetime.now(timezone.utc))
    if found:
        print(found)
    sys.exit(0)
