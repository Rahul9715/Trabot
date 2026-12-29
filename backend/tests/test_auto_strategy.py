"""Automatic strategy choice: the try-out accounts, the rule, and what the desk does with the answer."""
import json
from datetime import date, timedelta

import pytest

from app import audit
from app.stocks import selector, tryouts
from app.stocks.costs import order_charges
from app.stocks.strategies import STOCK_STRATEGIES, STRATEGIES, Bar, Entry, names_for
from tests.test_live_orders import w  # noqa: F401
from tests.test_stocks_desk import trend, world  # noqa: F401

MONTH = "2027-02"


def rec(rate, n=36, trades=2, before=MONTH, wobble=0.01, wins=1):
    """A record of n months averaging `rate`."""
    return {m: selector.Month(rate + (wobble if i % 2 else -wobble), trades, wins, wins * 0.1, (wins - trades) * 0.05) for i, m in enumerate(selector.months_before(before, n))}


# ── the rule ────────────────────────────────────────────────────────────────
def test_months_before_crosses_years():
    assert selector.months_before("2027-02", 3) == ["2026-11", "2026-12", "2027-01"]


def test_cash_unless_a_strategy_clearly_beats_it():
    pick = lambda **r: selector.choose("IN", r, MONTH)["strategy"]  # noqa: E731
    assert pick(MOMENTUM=rec(0.02), BREAKOUT=rec(0.01)) == "MOMENTUM"
    assert pick(MOMENTUM=rec(0.004), BREAKOUT=rec(-0.02)) is None            # made money, but less than cash
    assert pick(MOMENTUM=rec(0.006, wobble=0.05)) is None                    # ahead of cash, but too bumpy to trust
    assert pick(MOMENTUM=rec(0.02, trades=0, wins=0)) is None                        # too few trades
    assert pick(MOMENTUM=rec(0.02, n=33)) == "MOMENTUM" and pick(MOMENTUM=rec(0.02, n=32)) is None and pick() is None         # record too short, or none at all


def test_a_record_that_stopped_growing_expires():
    assert selector.choose("IN", {"MOMENTUM": rec(0.02, before="2026-10")}, MONTH)["strategy"] is None


def test_the_choice_never_reads_the_month_it_is_for():
    past = rec(0.004)
    future = {**past, MONTH: selector.Month(9.0, 99, 99), "2027-03": selector.Month(9.0, 99, 99)}
    assert selector.choose("IN", {"MOMENTUM": past}, MONTH) == selector.choose("IN", {"MOMENTUM": future}, MONTH)


def test_the_shipped_record_covers_every_strategy_and_a_full_window():
    for code in ("IN", "US"):
        kept = selector.shipped()[code]
        assert set(kept["strategies"]) == set(names_for(code))
        for months in kept["strategies"].values():
            assert set(selector.months_before("2027-01", selector.MONTHS)) <= set(months)
            assert all(abs(m[0]) < 0.5 and 0 <= m[2] <= m[1] and m[3] >= 0 >= m[4] for m in months.values())


# ── try-outs ────────────────────────────────────────────────────────────────
def signal(limit=1e9, stop=10.0):
    return Entry("MOMENTUM", date(2027, 1, 4), 100, 4, stop, limit, 1, "")


def flat(day, price=100.0, n=30, **last):
    days = [day - timedelta(days=i) for i in range(n)][::-1]
    out = [Bar(d, price, price + 1, price - 1, price, 1e6) for d in days]
    return [*out[:-1], out[-1]._replace(**last)]


def test_a_tryout_buys_at_the_next_open_and_books_the_stop_after_costs():
    t = tryouts.Tryout("IN", "MOMENTUM")
    d = date(2027, 1, 4)
    t.step(d, lambda s: flat(d), [("A", signal())])
    assert not t.s["held"] and t.s["value"] == 0
    d += timedelta(days=1)
    t.step(d, lambda s: flat(d, open=101), [])
    p = t.s["held"]["A"]
    entry = 101 * 1.0005
    assert p["entry"] == pytest.approx(entry) and p["qty"] == 50  # ₹500 risk over a ₹10 stop
    d += timedelta(days=1)
    t.step(d, lambda s: flat(d, open=95, low=80, close=82), [])
    out = p["stop"] * 0.9995
    net = (out - entry) * 50 - order_charges("IN", "BUY", entry, 50) - order_charges("IN", "SELL", out, 50)
    assert not t.s["held"] and t.s["realised"] == pytest.approx(net)
    assert t.s["months"]["2027-01"] == {"return": pytest.approx(net / 125_000), "trades": 1, "wins": 0, "won": 0.0,
                                        "lost": pytest.approx(net / (entry * 50)), "days": 3}
    assert json.loads(json.dumps(t.s)) == t.s


def test_a_tryout_ignores_a_repeated_day_and_a_price_over_the_limit():
    t = tryouts.Tryout("IN", "MOMENTUM")
    d = date(2027, 1, 4)
    t.step(d, lambda s: flat(d), [("A", signal(limit=99))])
    t.step(d, lambda s: flat(d), [("B", signal())])
    assert [e["symbol"] for e in t.s["pending"]] == ["A"]
    d += timedelta(days=1)
    t.step(d, lambda s: flat(d), [])
    assert not t.s["held"]


def test_a_split_or_a_delisting_doesnt_fake_a_result():
    t = tryouts.Tryout("IN", "MOMENTUM")
    d = date(2027, 1, 4)
    t.step(d, lambda s: flat(d), [("A", signal())])
    for price in (100, 50):  # the second time, the whole history has been halved
        d += timedelta(days=1)
        t.step(d, lambda s: flat(d, price), [])
    assert t.s["held"]["A"]["qty"] == 100 and abs(t.s["value"]) < 100
    t.step(d + timedelta(days=5), lambda s: None, [])
    assert t.s["held"]
    t.step(d + timedelta(days=25), lambda s: None, [])
    assert not t.s["held"] and abs(t.s["realised"]) < 100


# ── the desk ────────────────────────────────────────────────────────────────
def auto(world, record, **settings):  # noqa: F811
    world.desk.update_settings({"mode": "AUTO", "IN": {"strategy": "AUTO", **settings}})
    world.desk.switch(True)
    selector.shipped()["IN"] = {"strategies": record}


@pytest.fixture(autouse=True)
def own_record():
    yield
    selector.shipped.cache_clear()


GOOD = {"MOMENTUM": rec(0.03, before="2027-01"), "BREAKOUT": rec(-0.01, before="2027-01")}
POOR = {"MOMENTUM": rec(0.0, before="2027-01"), "BREAKOUT": rec(-0.01, before="2027-01")}


def test_the_desk_trades_the_chosen_strategy(world):  # noqa: F811
    auto(world, GOOD)
    world.desk.cycle("IN")
    assert {o["strategy"] for o in world.orders()} == {"MOMENTUM"}
    assert "STOCKS_STRATEGY_CHOSEN" in str(audit.list_events()) and audit.verify_chain()["valid"]


def test_the_desk_stays_in_cash_and_still_protects_what_it_holds(world):  # noqa: F811
    world.buy()
    auto(world, POOR)
    world.data["IN"].bars = {"AAA": trend(date(2027, 1, 5), step=0.3), "BBB": trend(date(2027, 1, 5), step=0.2)}
    before = world.position()["last_close"]
    world.go("2027-01-05T17:00:00+05:30")
    scan = json.loads(world.desk.store.one("SELECT result FROM scans ORDER BY session_day DESC LIMIT 1")["result"])
    assert scan["strategy"] is None and "cash" in scan["note"] and scan["proposed"] == 0
    assert world.position()["last_close"] != before
    world.data["IN"].prices["AAA"] = world.position()["stop"] - 1
    world.go("2027-01-06T09:30:00+05:30")
    assert world.position() is None


def test_the_choice_is_kept_all_month(world):  # noqa: F811
    auto(world, POOR)
    world.desk.cycle("IN")
    first = world.desk.store.get("choice:IN")
    selector.shipped()["IN"] = {"strategies": GOOD}
    world.data["IN"].bars = {"AAA": trend(date(2027, 1, 5)), "BBB": trend(date(2027, 1, 5), step=0.2)}
    world.go("2027-01-05T17:00:00+05:30")
    assert first["month"] == "2027-01" and world.desk.store.get("choice:IN") == first and not world.orders()


def test_no_ledger_means_no_new_trades(world, monkeypatch):  # noqa: F811
    auto(world, GOOD)
    monkeypatch.setattr(audit, "DB_PATH", audit.DB_PATH.parent / "missing" / "audit.db")
    monkeypatch.setattr("app.stocks.engine.record_event", lambda *a, **k: 1 / 0)
    world.desk.cycle("IN")
    assert not world.orders() and "audit" in world.alerts() and world.desk.store.get("choice:IN") is None


def test_tryouts_follow_every_liquid_stock_even_when_the_desk_is_off(world):  # noqa: F811
    world.desk.liquid = lambda code, day: ["AAA", "BBB"]
    world.desk.update_settings({"IN": {"strategy": "AUTO", "universe": "ALL"}})
    world.desk.cycle("IN")
    t = world.desk.store.get("tryout:IN:MOMENTUM")
    assert t["day"] == "2027-01-04" and {*t["held"], *(e["symbol"] for e in t["pending"])} == {"AAA", "BBB"}
    world.data["IN"].bars = {"AAA": trend(date(2027, 1, 7)), "BBB": trend(date(2027, 1, 7), step=0.2)}
    world.go("2027-01-07T17:00:00+05:30")  # two evenings were missed
    t = world.desk.store.get("tryout:IN:MOMENTUM")
    assert t["day"] == "2027-01-07" and set(t["held"]) == {"AAA", "BBB"} and t["months"]["2027-01"]["days"] == 5
    assert not world.orders()


def everything(world, last):  # noqa: F811
    world.desk.liquid = lambda code, day: ["AAA", "BBB"]
    world.desk.update_settings({"IN": {"strategy": "AUTO", "universe": "ALL"}})
    world.data["IN"].bars = {s: [b for b in trend(date(2027, 12, 31), n=700, step=0.1 * i, start=100) if b.day <= last]
                             for i, s in enumerate(("AAA", "BBB"), 1)}


def test_a_late_first_evening_fills_in_the_months_before_it(world):  # noqa: F811
    everything(world, date(2027, 2, 2))
    world.go("2027-02-02T17:00:00+05:30")
    months = world.desk.store.get("tryout:IN:MOMENTUM")["months"]
    assert months["2026-12"]["days"] == 4 and months["2027-01"]["days"] == 20
    kept = tryouts.record("IN", selector.shipped()["IN"], "MOMENTUM", {"months": months})
    assert set(selector.months_before("2027-02", 36)) <= set(kept) and "2027-02" not in kept


def test_missed_evenings_give_the_same_record_as_never_missing_one(tmp_path, monkeypatch):
    from tests.test_stocks_desk import World
    monkeypatch.setattr(audit, "DB_PATH", tmp_path / "audit.db")
    states = []
    for name, days in (("daily", (4, 5, 6, 7, 8, 11, 12)), ("gaps", (4, 7, 12))):
        world = World(tmp_path / f"{name}.db")
        for d in days:
            everything(world, date(2027, 1, d))
            world.go(f"2027-01-{d:02d}T17:00:00+05:30")
        states.append([world.desk.store.get(f"tryout:IN:{s}") for s in STRATEGIES])
    assert states[0] == states[1] and states[0][1]["months"]["2027-01"]["days"] == 8


def test_a_long_pause_leaves_the_missed_months_out(world):  # noqa: F811
    everything(world, date(2027, 1, 4))
    world.go("2027-01-04T17:00:00+05:30")
    everything(world, date(2027, 6, 30))
    data = world.data["IN"]
    data.bars = {s: [b for b in x if b.day >= date(2026, 7, 14)] for s, x in data.bars.items()}  # what the desk asks for
    world.go("2027-06-30T17:00:00+05:30")
    kept = tryouts.record("IN", selector.shipped()["IN"], "MOMENTUM", world.desk.store.get("tryout:IN:MOMENTUM"))
    assert not {"2027-01", "2027-02", "2027-03", "2027-04"} & set(kept) and "2027-06" in kept
    assert selector.judge("IN", "MOMENTUM", kept, "2027-07").months < 33


def test_long_catch_ups_are_spread_over_cycles_and_a_failure_doesnt_stop_the_scan(world, monkeypatch):  # noqa: F811
    monkeypatch.setattr("app.stocks.engine.CATCH_UP_SECONDS", 0)
    everything(world, date(2027, 1, 5))
    count = lambda: world.desk.store.one("SELECT COUNT(*) n FROM scans WHERE market='IN'")["n"]  # noqa: E731
    world.go("2027-01-05T17:00:00+05:30")
    assert world.desk.store.get("tryout:IN:MOMENTUM")["day"] == "2026-12-28" and count() == 0
    for _ in range(12):
        world.desk.cycle("IN")
    assert world.desk.store.get("tryout:IN:MOMENTUM")["day"] == "2027-01-05" and count() == 1
    everything(world, date(2027, 1, 7))
    monkeypatch.setattr(world.desk, "_catch_up", lambda *a: 1 / 0)
    world.go("2027-01-07T17:00:00+05:30")
    assert count() == 2 and world.desk.store.get("tryout:IN:MOMENTUM")["months"]["2027-01"]["days"] == 4


def test_paper_moves_to_automatic_once_and_real_money_keeps_its_strategy(world, w):  # noqa: F811
    old = world.desk.settings.model_dump()
    old["IN"]["strategy"] = "BREAKOUT"
    for store in (world.desk.store, w.live.store):
        store.put("settings", old)
        store.put("auto_strategy", None)
    assert world.open_desk().settings.IN.strategy == "AUTO"
    world.desk.update_settings({"IN": {"strategy": "BREAKOUT"}})
    assert world.open_desk().settings.IN.strategy == "BREAKOUT"
    type(w.live)(w.live.store, world.desk, w.live.broker, True, 1, 1)
    assert w.live.settings.IN.strategy == "BREAKOUT"


def test_both_books_use_one_choice_and_it_cannot_turn_on_real_money(world, w):  # noqa: F811
    selector.shipped()["IN"] = {"strategies": GOOD}
    before = w.live.store.all("SELECT * FROM kv")
    assert w.live.choice("IN", "2027-01") == w.live.paper.choice("IN", "2027-01")
    assert w.live.choice("IN", "2027-01")["strategy"] == "MOMENTUM"
    assert w.live.store.all("SELECT * FROM kv") == before
    text = open(selector.__file__).read() + open(tryouts.__file__).read()
    assert "live" not in text.replace("delisted", "") and "broker" not in text


def test_the_dashboard_shows_the_reasons(world, monkeypatch):  # noqa: F811
    from app.stocks import api
    world.desk.update_settings({"IN": {"strategy": "AUTO"}})
    monkeypatch.setattr(api, "_desk", world.desk)
    view = api._market_view(world.desk, "IN")["choice"]
    assert view["month"] == "2027-01" and len(view["verdicts"]) == len(STRATEGIES) and all(v["why"] for v in view["verdicts"])
    assert api._market_view(world.desk, "US")["choice"] is None
