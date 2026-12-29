import time
import pytest
from app import auth, config
from app.scanner import api as scanner_api


@pytest.fixture(autouse=True)
def signed_in(request, tmp_path, monkeypatch):
    """Tests run as a signed-in owner. Mark a test `real_login` to exercise the login itself."""
    monkeypatch.setattr(auth, "DB_PATH", tmp_path / "auth.sqlite3")
    monkeypatch.setattr(config, "SCANNER_DB_PATH", str(tmp_path / "scanner.db"))
    monkeypatch.setattr(scanner_api, "_scanner", None)
    if "real_login" not in request.keywords:
        now = time.time()
        monkeypatch.setattr(auth, "authenticate", lambda cookies: {
            "token_hash": "test", "created": now, "seen": now, "mfa_at": now, "failures": 0})


def pytest_configure(config):
    config.addinivalue_line("markers", "real_login: use the real login instead of a signed-in test session")
