"""The recommended limits, and saving and switching between your own."""
import pytest
from fastapi.testclient import TestClient

from app import main, setups
from app.scanner import api as scanner_api
from app.scanner.settings import STYLES
from app.stocks import api


@pytest.fixture
def web():
    return TestClient(main.app)


def test_the_recommended_numbers_pass_every_check_and_reset_uses_them(web):
    api.desk().update_settings({"mode": "AUTO", "IN": {"symbols": ["ITC"], "capital": 90_000}})
    assert web.post("/api/setups/recommended/use").status_code == 200
    now = web.get("/api/setups").json()["current"]
    for part in ("stocks", "scanner", "analyser"):
        for key, value in setups.RECOMMENDED[part].items():
            got = now[part][key]
            assert {k: got[k] for k in value} == value if isinstance(value, dict) else got == value, (part, key)
    desk, scan = api.desk().settings, scanner_api.scanner()
    assert desk.mode == "AUTO" and desk.IN.symbols == ["ITC"]            # not limits, so left alone
    assert not api.desk().is_on and not scan.is_on                       # it never turns trading on
    # The first trades are for 30,000 in total.
    assert sum(m.capital for m in (desk.IN, desk.US) if m.enabled) + scan.settings.capital * sum(
        scan.settings.style(s).trade for s in STYLES) <= 30_000


def test_saved_setups_can_be_switched_replaced_and_deleted(web):
    first = web.post("/api/setups", json={"name": "  Careful "}).json()
    assert first["name"] == "Careful" and first["stocks"]["IN"]["risk_per_trade"] == 500
    web.patch("/api/stocks/settings", json={"IN": {"risk_per_trade": 250}})
    web.patch("/api/scanner/settings", json={"INTRADAY": {"max_entries_per_day": 1}})
    second = web.post("/api/setups", json={"name": "Small"}).json()
    web.post(f"/api/setups/{first['id']}/use")
    assert api.desk().settings.IN.risk_per_trade == 500
    assert scanner_api.scanner().settings.INTRADAY.max_entries_per_day == 3
    web.post(f"/api/setups/{second['id']}/use")
    assert api.desk().settings.IN.risk_per_trade == 250
    assert web.put(f"/api/setups/{first['id']}", json={"name": "Careful"}).json()["stocks"]["IN"]["risk_per_trade"] == 250
    assert web.delete(f"/api/setups/{second['id']}").status_code == 200
    assert [s["name"] for s in web.get("/api/setups").json()["saved"]] == ["Careful"]
    assert api.desk().settings.IN.risk_per_trade == 250                  # deleting changes no limit


def test_names_are_unique_and_five_is_the_most(web):
    for n in range(5):
        assert web.post("/api/setups", json={"name": f"S{n}"}).status_code == 200
    assert "keep 5" in web.post("/api/setups", json={"name": "S5"}).json()["detail"]
    ids = [s["id"] for s in web.get("/api/setups").json()["saved"]]
    assert web.put(f"/api/setups/{ids[0]}", json={"name": "s1"}).status_code == 409
    web.delete(f"/api/setups/{ids[4]}")
    for bad in ("", "   ", "x" * 31):
        assert web.post("/api/setups", json={"name": bad}).status_code == 422
    assert web.post("/api/setups", json={"name": "S1"}).status_code == 409
    assert web.post("/api/setups", json={"name": setups.RECOMMENDED["name"]}).status_code == 409
    for call in (web.post("/api/setups/gone/use"), web.delete("/api/setups/recommended"),
                 web.put("/api/setups/recommended", json={"name": "x"})):
        assert call.status_code == 404


@pytest.mark.parametrize("part, bad", [("stocks", {"IN": {"risk_per_trade": 9_000}}), ("stocks", {"max_drawdown": 90_000}),
                                       ("scanner", {"INTRADAY": {"risk_per_trade": 9_000}})])
def test_a_setup_that_breaks_a_limit_changes_nothing(web, part, bad):
    setup = web.post("/api/setups", json={"name": "Old"}).json()
    setup["stocks"]["IN"]["max_positions"] = 4
    for key, value in bad.items():
        setup[part][key] = {**setup[part][key], **value} if isinstance(value, dict) else value
    api.desk().store.put("setups", [setup])
    before = web.get("/api/setups").json()["current"]
    got = web.post(f"/api/setups/{setup['id']}/use")
    assert got.status_code == 422 and got.json()["detail"].startswith("Nothing was changed")
    assert web.get("/api/setups").json()["current"] == before


def test_a_setup_never_touches_real_money(web):
    live = api.live_desk()
    before = live.settings.model_dump()
    web.post("/api/setups/recommended/use")
    assert live.settings.model_dump() == before and not live.active


def test_the_options_tab_remembers_its_numbers(web, monkeypatch):
    monkeypatch.setattr(scanner_api, "underlyings", lambda: {})
    web.post("/api/options/analyze", json={"underlying": "NOPE", "lots": 3, "max_risk": 9_000, "min_pop": 0.3})
    assert web.get("/api/setups").json()["current"]["analyser"] == {"lots": 3, "max_risk": 9_000, "min_pop": 0.3}
    web.post("/api/setups/recommended/use")
    assert setups.analyser()["lots"] == 1


def test_a_refused_risk_names_the_style_and_the_highest_amount(web):
    got = web.patch("/api/scanner/settings", json={"capital": 20_000, "max_drawdown": 6_000}).json()["detail"]
    assert got.startswith("Intraday stocks (India): risk per trade") and "₹400" in got and "₹20,000" in got


def restart(monkeypatch):
    monkeypatch.setattr(api, "_desk", None)
    monkeypatch.setattr(api, "_live", None)
    monkeypatch.setattr(scanner_api, "_scanner", None)
    setups.start_paper()


def test_paper_trading_turns_itself_on_with_the_recommended_limits(monkeypatch, web):
    restart(monkeypatch)
    desk, scan = api.desk(), scanner_api.scanner()
    assert desk.is_on and scan.is_on and desk.settings.mode == "AUTO"
    assert desk.settings.IN.capital == 10_000 and scan.settings.capital == 20_000
    assert not api.live_desk().is_on and api.live_desk().settings.mode == "SEMI" and not api.live_markets()


@pytest.mark.parametrize("stop", ("switch", "halt"))
def test_a_stop_by_you_holds_through_a_restart(monkeypatch, web, stop):
    restart(monkeypatch)
    for part in ("stocks", "scanner"):
        web.post(f"/api/{part}/{stop}", json={"on": False})
    restart(monkeypatch)
    assert not api.desk().is_on and not scanner_api.scanner().is_on


def test_the_update_keeps_your_limits_and_halts_but_not_one_made_by_trabot(monkeypatch, web):
    web.patch("/api/stocks/settings", json={"IN": {"risk_per_trade": 321}})
    web.patch("/api/scanner/settings", json={"capital": 60_000})
    api.desk().halt("Drawdown of ₹5,100 reached the ₹5,000 limit")
    scanner_api.scanner().halt("Emergency kill switch pressed")
    restart(monkeypatch)
    assert api.desk().is_on and api.desk().settings.IN.risk_per_trade == 321
    assert scanner_api.scanner().halted and not scanner_api.scanner().is_on
    assert scanner_api.scanner().settings.capital == 60_000


def test_a_failure_to_turn_on_does_not_stop_the_server_and_is_tried_again(monkeypatch, web):
    def broken(*a, **k):
        raise OSError("disk full")
    with monkeypatch.context() as m:
        m.setattr(type(api.desk()), "switch", broken)
        setups.start_paper()
        assert not api.desk().is_on and scanner_api.scanner().is_on
    restart(monkeypatch)
    assert api.desk().is_on
