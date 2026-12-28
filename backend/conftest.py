"""No test may touch the real databases, the saved broker login or the network."""
import httpx
import pytest

from app import audit, config
from app.stocks import api


@pytest.fixture(autouse=True)
def isolated(tmp_path, monkeypatch):
    monkeypatch.setattr(audit, "DB_PATH", tmp_path / "audit.db")
    monkeypatch.setattr(config, "STOCKS_DB_PATH", str(tmp_path / "stocks.db"))
    monkeypatch.setattr(config, "STOCKS_LIVE_DB_PATH", str(tmp_path / "stocks-live.db"))
    monkeypatch.setattr(config, "UPSTOX_SESSION_PATH", str(tmp_path / "upstox-session.json"))
    monkeypatch.setattr(api, "_desk", None)
    monkeypatch.setattr(api, "_live", None)

    def blocked(self, request):
        raise AssertionError(f"A test tried to reach {request.url.host}")
    monkeypatch.setattr(httpx.HTTPTransport, "handle_request", blocked)
