"""Dashboard login: one owner account with a password and an authenticator app (TOTP, RFC 6238).

Everything is refused unless a request carries a valid session cookie; `SecurityMiddleware`
applies that to every route, including ones added later. The few open paths are in PUBLIC.

Command line (run from backend/):
  python -m app.auth reset     remove the login and print a new setup code (lost phone)
  python -m app.auth unlock    clear the wait after too many failed sign-ins
"""
from __future__ import annotations

import base64
import hashlib
import hmac
import json
import math
import os
import re
import secrets
import sqlite3
import sys
import threading
import time
from contextlib import contextmanager
from pathlib import Path
from urllib.parse import quote

from fastapi import APIRouter, HTTPException, Request, Response
from pydantic import BaseModel, Field

from . import audit

# Beside the audit ledger. Not named *.db on purpose: it holds the authenticator secret,
# so the server's database backup must not copy it elsewhere.
DB_PATH = Path(os.getenv("AUTH_DB_PATH") or audit.DB_PATH.parent / "auth.sqlite3")
IDLE_SECONDS = int(float(os.getenv("SESSION_IDLE_HOURS", "2")) * 3600)
MAX_SECONDS = int(float(os.getenv("SESSION_MAX_HOURS", "24")) * 3600)
RECENT_MFA_SECONDS = 300
SETUP_SECONDS = 900
FREE_FAILURES = 5
MAX_WAIT = 900

COOKIE = "trabot_session"
SECURE_COOKIE = "__Host-trabot_session"

_login_lock = threading.Lock()   # one password hash at a time: each needs 64 MB
_clock = time.time


# ── Storage ─────────────────────────────────────────────────────────────────
@contextmanager
def _db():
    if not DB_PATH.exists():
        DB_PATH.parent.mkdir(parents=True, exist_ok=True)
        os.close(os.open(DB_PATH, os.O_CREAT | os.O_RDWR, 0o600))
    c = sqlite3.connect(DB_PATH, timeout=5)
    c.row_factory = sqlite3.Row
    try:
        with c:
            c.execute("CREATE TABLE IF NOT EXISTS meta (key TEXT PRIMARY KEY, value TEXT NOT NULL)")
            c.execute("CREATE TABLE IF NOT EXISTS recovery (code_hash TEXT PRIMARY KEY)")
            c.execute("""CREATE TABLE IF NOT EXISTS sessions (token_hash TEXT PRIMARY KEY, created REAL NOT NULL,
                         seen REAL NOT NULL, mfa_at REAL NOT NULL, failures INTEGER NOT NULL DEFAULT 0)""")
            yield c
    finally:
        c.close()


def _get(c, key, default=None):
    row = c.execute("SELECT value FROM meta WHERE key=?", (key,)).fetchone()
    return json.loads(row[0]) if row else default


def _set(c, **values):
    for key, value in values.items():
        c.execute("INSERT INTO meta VALUES (?,?) ON CONFLICT(key) DO UPDATE SET value=excluded.value",
                  (key, json.dumps(value)))


def _log(event: str, request: Request | None = None, **payload):
    """Security events go to the audit ledger, but a broken ledger must not lock the owner out."""
    if request is not None:
        payload["client"] = request.client.host if request.client else None
        payload["device"] = request.headers.get("user-agent", "")[:200]
    try:
        audit.record_event(event, payload, actor="auth")
    except Exception:
        print(f"Audit ledger unavailable while recording {event}", file=sys.stderr)


# ── Password, authenticator and recovery codes ──────────────────────────────
def _sha(value: str) -> str:
    return hashlib.sha256(value.encode()).hexdigest()


def hash_password(password: str) -> str:
    salt = secrets.token_bytes(16)
    return f"scrypt$65536$8$2${salt.hex()}${_scrypt(password, salt, 65536, 8, 2).hex()}"


def _scrypt(password: str, salt: bytes, n: int, r: int, p: int) -> bytes:
    return hashlib.scrypt(password.encode(), salt=salt, n=n, r=r, p=p, maxmem=256 * 1024 * 1024, dklen=32)


def check_password(password: str, stored: str) -> bool:
    _, n, r, p, salt, digest = stored.split("$")
    return hmac.compare_digest(_scrypt(password, bytes.fromhex(salt), int(n), int(r), int(p)), bytes.fromhex(digest))


def password_problem(password: str) -> str | None:
    if len(password) < 12:
        return "Use at least 12 characters. A few unrelated words work well."
    if len(set(password.lower())) < 5 or re.search(r"password|trabot|qwerty|123456", password, re.I):
        return "That password is too easy to guess."
    return None


def totp(secret: str, step: int) -> str:
    digest = hmac.new(base64.b32decode(secret), step.to_bytes(8, "big"), hashlib.sha1).digest()
    at = digest[-1] & 15
    return f"{(int.from_bytes(digest[at:at + 4], 'big') & 0x7FFFFFFF) % 1_000_000:06d}"


def matching_step(secret: str, code: str, after: int) -> int | None:
    """The 30-second step this code belongs to. Codes at or before `after` were already used."""
    now, found = int(_clock() // 30), None
    for step in (now - 1, now, now + 1):
        if hmac.compare_digest(totp(secret, step), code) and step > after:
            found = step
    return found


def _code(groups: int) -> str:
    alphabet = "ABCDEFGHJKMNPQRSTUVWXYZ23456789"
    return "-".join("".join(secrets.choice(alphabet) for _ in range(4)) for _ in range(groups))


def _tidy(code: str) -> str:
    return re.sub(r"[\s-]", "", code).upper()


def _new_recovery_codes(c) -> list[str]:
    codes = [_code(4) for _ in range(10)]
    c.execute("DELETE FROM recovery")
    c.executemany("INSERT INTO recovery VALUES (?)", [(_sha(_tidy(x)),) for x in codes])
    return codes


def _use_second_factor(c, code: str, allow_recovery: bool) -> str | None:
    """Check and use up a code. Call it only once every other check has passed."""
    code = _tidy(code)
    if re.fullmatch(r"[0-9]{6}", code):
        step = matching_step(_get(c, "totp"), code, _get(c, "last_step", 0))
        if step is None:
            return None
        _set(c, last_step=step)
        return "authenticator"
    if allow_recovery and c.execute("DELETE FROM recovery WHERE code_hash=?", (_sha(code),)).rowcount:
        return "recovery code"
    return None


# ── Waiting after failures ──────────────────────────────────────────────────
@contextmanager
def _one_at_a_time():
    # Never queue: waiting sign-ins would use up the threads that serve the kill switch.
    if not _login_lock.acquire(blocking=False):
        raise HTTPException(429, "Another sign-in is being checked. Try again in a moment.")
    try:
        yield
    finally:
        _login_lock.release()


def _refuse_if_waiting(c):
    left = _get(c, "wait_until", 0) - _clock()
    if left > 0:
        raise HTTPException(429, f"Too many failed attempts. Try again in {math.ceil(left / 60)} min.",
                            headers={"Retry-After": str(math.ceil(left))})


def _count_failure():
    with _db() as c:
        failures = _get(c, "failures", 0) + 1
        wait = min(30 * 2 ** min(failures - FREE_FAILURES, 10), MAX_WAIT) if failures >= FREE_FAILURES else 0
        _set(c, failures=failures, wait_until=_clock() + wait)


# ── Sessions ────────────────────────────────────────────────────────────────
def _start_session(c, request: Request, response: Response):
    token, now = secrets.token_urlsafe(32), _clock()
    c.execute("DELETE FROM sessions WHERE created < ? OR seen < ?", (now - MAX_SECONDS, now - IDLE_SECONDS))
    c.execute("INSERT INTO sessions VALUES (?,?,?,?,0)", (_sha(token), now, now, now))
    # The proxy in front ends HTTPS, so also trust the browser's own Origin header.
    secure = request.url.scheme == "https" or request.headers.get("origin", "").startswith("https://")
    # Lax, not Strict: Upstox sends the browser back here after its own sign-in page.
    # Cross-site writes are refused by the Origin check in SecurityMiddleware.
    response.set_cookie(SECURE_COOKIE if secure else COOKIE, token, max_age=MAX_SECONDS, path="/",
                        httponly=True, secure=secure, samesite="lax")


def authenticate(cookies: dict[str, str]) -> dict | None:
    token = cookies.get(SECURE_COOKIE) or cookies.get(COOKIE)
    if not token:
        return None
    now, key = _clock(), _sha(token)
    with _db() as c:
        row = c.execute("SELECT * FROM sessions WHERE token_hash=?", (key,)).fetchone()
    if not row or now - row["created"] > MAX_SECONDS or now - row["seen"] > IDLE_SECONDS:
        return None
    if now - row["seen"] > 60:
        try:
            with _db() as c:
                c.execute("UPDATE sessions SET seen=? WHERE token_hash=?", (now, key))
        except sqlite3.Error:
            pass  # a full disk must not sign the owner out
    return dict(row)


def require_recent_mfa(request: Request) -> None:
    """Dependency for actions that add real-money risk: needs an authenticator code from the
    last 5 minutes. Do not use it on anything that stops trading or lowers risk."""
    if _clock() - request.state.session["mfa_at"] > RECENT_MFA_SECONDS:
        raise HTTPException(403, "Enter a code from your authenticator app to continue.",
                            headers={"X-Trabot-MFA": "required"})


# ── Setup ───────────────────────────────────────────────────────────────────
def is_configured() -> bool:
    with _db() as c:
        return _get(c, "password") is not None


def new_setup_code(slot: str) -> str:
    """Start-up and `reset` each have their own slot, so a restart keeps the code reset printed."""
    code = _code(4)
    with _db() as c:
        _set(c, **{f"setup_{slot}": _sha(_tidy(code))})
    return code


def announce_setup() -> None:
    """At start-up, print the code that proves whoever sets up the login controls this machine."""
    if not is_configured():
        print(f"\n  Trabot has no login yet. Open the dashboard and enter this setup code:  {new_setup_code("startup")}\n",
              file=sys.stderr, flush=True)


def _check_setup_code(code: str):
    with _db() as c:
        if _get(c, "password") is not None:
            raise HTTPException(409, "The login is already set up.")
        _refuse_if_waiting(c)
        given = _sha(_tidy(code))
        good = any([hmac.compare_digest(_get(c, f"setup_{slot}", ""), given) for slot in ("startup", "reset")])
    if not good:
        _count_failure()
        raise HTTPException(401, "That setup code is not right. Use the newest one from the backend's log.")


# ── Routes ──────────────────────────────────────────────────────────────────
router = APIRouter(prefix="/api/auth", tags=["auth"])
PUBLIC = {("GET", "/api/health"), ("GET", "/api/auth/status"), ("POST", "/api/auth/login"),
          ("POST", "/api/auth/setup/start"), ("POST", "/api/auth/setup/finish")}


class SetupStart(BaseModel):
    setup_code: str = Field(max_length=40)


class SetupFinish(SetupStart):
    password: str = Field(max_length=200)
    code: str = Field(max_length=20)


class Login(BaseModel):
    password: str = Field(max_length=200)
    code: str = Field(max_length=40)


class Code(BaseModel):
    code: str = Field(max_length=20)


class PasswordChange(BaseModel):
    current_password: str = Field(max_length=200)
    new_password: str = Field(max_length=200)


@router.get("/status")
def auth_status(request: Request):
    session = authenticate(request.cookies)
    out = {"configured": is_configured(), "signed_in": session is not None}
    if session:
        with _db() as c:
            out["recovery_codes_left"] = c.execute("SELECT COUNT(*) FROM recovery").fetchone()[0]
    return out


@router.post("/setup/start")
def setup_start(body: SetupStart):
    import segno
    with _one_at_a_time():
        _check_setup_code(body.setup_code)
        secret = base64.b32encode(secrets.token_bytes(20)).decode()
        with _db() as c:
            _set(c, pending_totp=secret, pending_until=_clock() + SETUP_SECONDS)
    uri = f"otpauth://totp/{quote('Trabot:owner')}?secret={secret}&issuer=Trabot"
    return {"secret": secret, "qr": segno.make(uri, error="m").svg_data_uri(scale=5, border=3, light="#fff")}


@router.post("/setup/finish")
def setup_finish(body: SetupFinish, request: Request, response: Response):
    with _one_at_a_time():
        _check_setup_code(body.setup_code)
        if problem := password_problem(body.password):
            raise HTTPException(400, problem)
        with _db() as c:
            secret, until = _get(c, "pending_totp"), _get(c, "pending_until", 0)
        if not secret or _clock() > until:
            raise HTTPException(409, "This setup took too long. Start again to get a new QR code.")
        step = matching_step(secret, _tidy(body.code), 0)
        if step is None:
            raise HTTPException(400, "That authenticator code is not right. Check that your phone's clock is automatic.")
        password = hash_password(body.password)
        with _db() as c:
            c.execute("DELETE FROM meta")
            c.execute("DELETE FROM sessions")
            _set(c, password=password, totp=secret, last_step=step)
            codes = _new_recovery_codes(c)
            _start_session(c, request, response)
    _log("LOGIN_CREATED", request)
    return {"recovery_codes": codes}


@router.post("/login")
def login(body: Login, request: Request, response: Response):
    with _one_at_a_time():
        with _db() as c:
            stored = _get(c, "password")
            if stored is None:
                raise HTTPException(409, "The login is not set up yet.")
            _refuse_if_waiting(c)
        # Hash outside the transaction, and always, so timing does not show which part was wrong.
        password_ok = check_password(body.password, stored)
        factor = None
        if password_ok:
            with _db() as c:
                c.execute("BEGIN IMMEDIATE")
                factor = _use_second_factor(c, body.code, allow_recovery=True)
                if factor:
                    _set(c, failures=0, wait_until=0)
                    _start_session(c, request, response)
        if not factor:
            _count_failure()
    if not factor:
        _log("LOGIN_FAILED", request)
        raise HTTPException(401, "The password or code is not right. Each code works only once.")
    _log("LOGIN_SUCCEEDED", request, factor=factor)
    return {"signed_in": True}


@router.post("/logout")
def logout(request: Request, response: Response, everywhere: bool = False):
    with _db() as c:
        if everywhere:
            c.execute("DELETE FROM sessions")
        else:
            c.execute("DELETE FROM sessions WHERE token_hash=?", (request.state.session["token_hash"],))
    for name in (COOKIE, SECURE_COOKIE):
        response.delete_cookie(name, path="/", secure=name == SECURE_COOKIE, httponly=True, samesite="lax")
    _log("LOGGED_OUT", request, everywhere=everywhere)
    return {"signed_in": False}


def _session_failure(request: Request):
    """A few wrong codes end this session, so a borrowed one cannot be used to guess."""
    key = request.state.session["token_hash"]
    with _db() as c:
        c.execute("UPDATE sessions SET failures=failures+1 WHERE token_hash=?", (key,))
        c.execute("DELETE FROM sessions WHERE token_hash=? AND failures>=?", (key, FREE_FAILURES))
    _log("SECURITY_CHECK_FAILED", request)


@router.post("/step-up")
def step_up(body: Code, request: Request):
    with _one_at_a_time():
        with _db() as c:
            c.execute("BEGIN IMMEDIATE")
            ok = _use_second_factor(c, body.code, allow_recovery=False)
            if ok:
                c.execute("UPDATE sessions SET mfa_at=?, failures=0 WHERE token_hash=?",
                          (_clock(), request.state.session["token_hash"]))
        if not ok:
            _session_failure(request)
            raise HTTPException(400, "That code is not right, or it was already used. Wait for the next one.")
    _log("MFA_CONFIRMED", request)
    return {"confirmed_for_seconds": RECENT_MFA_SECONDS}


@router.post("/password")
def change_password(body: PasswordChange, request: Request):
    require_recent_mfa(request)
    if problem := password_problem(body.new_password):
        raise HTTPException(400, problem)
    with _one_at_a_time():
        with _db() as c:
            stored = _get(c, "password")
        if not check_password(body.current_password, stored):
            _session_failure(request)
            raise HTTPException(400, "The current password is not right.")
        password = hash_password(body.new_password)
        with _db() as c:
            _set(c, password=password)
            c.execute("DELETE FROM sessions WHERE token_hash<>?", (request.state.session["token_hash"],))
    _log("PASSWORD_CHANGED", request)
    return {"changed": True}


@router.post("/recovery-codes")
def replace_recovery_codes(request: Request):
    require_recent_mfa(request)
    with _db() as c:
        codes = _new_recovery_codes(c)
    _log("RECOVERY_CODES_REPLACED", request)
    return {"recovery_codes": codes}


def _main(argv: list[str]) -> int:
    if argv == ["reset"]:
        with _db() as c:
            for table in ("meta", "sessions", "recovery"):
                c.execute(f"DELETE FROM {table}")
        _log("LOGIN_RESET")
        print("The login was removed and everyone is signed out.")
        print("Open the dashboard and enter this setup code:", new_setup_code("reset"))
    elif argv == ["unlock"]:
        with _db() as c:
            _set(c, failures=0, wait_until=0)
        print("You can sign in again now.")
    else:
        print(__doc__)
        return 2
    return 0


if __name__ == "__main__":
    sys.exit(_main(sys.argv[1:]))
