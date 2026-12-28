"""Scoring against buy-and-hold, plus checks against two independent libraries from requirements-dev.txt."""
import random
from datetime import date, timedelta

import pytest

from app.stocks import api
from app.stocks import score as sc
from app.stocks.markets import INDIA, US
from app.stocks.store import Store, utcnow
from tests.test_stocks_desk import trend, world  # noqa: F401  (world is a fixture)

# (seed, days, mean) -> (confidence, max drawdown, total return), computed with quantstats 0.0.86
QUANTSTATS = {
    (1, 60, .001): (0.9918766444218245, 0.03627331514156262, 0.2459430598329444),
    (2, 250, .0005): (0.5182989836340888, 0.16112390020262668, -0.009735973514448548),
    (3, 500, -.0005): (0.01766574021092368, 0.4494647250902273, -0.432113039960494),
}


def returns(seed, n, mean):
    r = random.Random(seed)
    return [r.gauss(mean, .01) * (3 if r.random() < .05 else 1) for _ in range(n)]


@pytest.mark.parametrize("args", QUANTSTATS)
def test_maths_matches_saved_quantstats_results(args):
    x = returns(*args)
    assert (sc.confidence(x), sc.max_drawdown(x), sc.growth(x)) == pytest.approx(QUANTSTATS[args], rel=1e-9)


def test_maths_matches_installed_quantstats():
    pd = pytest.importorskip("pandas")
    qs = pytest.importorskip("quantstats.stats")
    for seed in range(20):
        x = returns(seed, 40 + 25 * seed, .0003)
        s = pd.Series(x, index=pd.date_range("2025-01-01", periods=len(x), freq="B"))
        assert sc.confidence(x) == pytest.approx(qs.probabilistic_sharpe_ratio(s), rel=1e-9)
        assert sc.max_drawdown(x) == pytest.approx(-qs.max_drawdown(s), rel=1e-9)


@pytest.mark.parametrize("market,name", [(INDIA, "NSE"), (US, "NYSE")])
def test_our_calendar_matches_pandas_market_calendars(market, name):
    calendars = pytest.importorskip("pandas_market_calendars")
    table = calendars.get_calendar(name).schedule(str(market.covered_from), str(market.covered_to))
    theirs = {t.date(): (r.market_open, r.market_close) for t, r in table.iterrows()}
    days = [market.covered_from + timedelta(n) for n in range((market.covered_to - market.covered_from).days + 1)]
    ours = {d: (market.session(d).open, market.session(d).close) for d in days if market.is_session(d)}
    assert ours == theirs


def test_confidence_is_unknown_without_enough_variation():
    assert sc.confidence([0.01, 0.02, 0.01]) is None
    assert sc.confidence([0.0] * 50) is None


@pytest.fixture
def store(tmp_path):
    return Store(tmp_path / "s.db")


def fill(store, desk, hold, trades=0, start=date(2027, 1, 4), funded=1000.0):
    """Benchmark starts one session before the desk, as it does after the first scan."""
    store.run("INSERT INTO benchmark VALUES ('IN',?,0.05)", start.isoformat())
    value = funded
    for i, (d, h) in enumerate(zip(desk, hold), 1):
        day, value = (start + timedelta(i)).isoformat(), value * (1 + d)
        store.run("INSERT INTO benchmark VALUES ('IN',?,?)", day, h)
        store.run("INSERT INTO equity VALUES ('IN',?,?,?,?)", day, value, value - funded, utcnow())
    for _ in range(trades):
        store.run("INSERT INTO trades (market,symbol,strategy,qty,entry,exit,charges,net,opened_at,closed_at,reason) "
                  "VALUES ('IN','A','MOMENTUM',1,1,1,0,0,'','','')")


def test_first_day_counts_and_benchmark_lines_up(store):
    fill(store, [-0.02, 0.01], [0.01, 0.03])
    assert [r[1:] for r in sc.daily_returns(store, "IN")] == [pytest.approx((-0.02, 0.01)), pytest.approx((0.01, 0.03))]


def test_moving_capital_is_not_a_return(store):
    fill(store, [0.01, 0.0], [0, 0])
    # 500 more goes in, then the account makes 1% on the new total.
    store.run("INSERT INTO benchmark VALUES ('IN','2027-01-07',0)")
    store.run("INSERT INTO equity VALUES ('IN','2027-01-07',?,?,?)", 1510 * 1.01, 1510 * 1.01 - 1500, utcnow())
    assert sc.daily_returns(store, "IN")[-1][1] == pytest.approx(0.01)


def test_missed_sessions_compare_the_same_period_and_today_waits_for_its_benchmark(store):
    fill(store, [0.01, 0.0, 0.02], [0.01, 0.02, 0.03])
    store.run("DELETE FROM equity WHERE session_day='2027-01-06'")
    store.run("INSERT INTO equity VALUES ('IN','2027-01-08',2000,1000,?)", utcnow())
    rows = sc.daily_returns(store, "IN")
    assert [r[0] for r in rows] == ["2027-01-05", "2027-01-07"]
    assert rows[-1][1:] == pytest.approx((0.02, 1.02 * 1.03 - 1))


def test_verdicts(tmp_path):
    noise = [0.004 if i % 2 else -0.004 for i in range(200)]
    cases = {
        "COLLECTING": ([0.002 + x for x in noise[:50]], [0.0] * 50, 99),
        "BEHIND": (noise, [0.001] * 200, 30),
        "UNPROVEN": ([0.0001 + x for x in noise], [0.0] * 200, 30),
        "AHEAD": ([0.002 + x for x in noise], [0.0] * 200, 30),
    }
    for want, args in cases.items():
        s = Store(tmp_path / f"{want}.db")
        fill(s, *args)
        assert sc.score(s, "IN")["verdict"] == want
    s = Store(tmp_path / "few.db")
    fill(s, *cases["AHEAD"][:2], trades=29)
    assert sc.score(s, "IN")["verdict"] == "COLLECTING"
    # Losing less than a falling market is still a loss.
    s = Store(tmp_path / "loss.db")
    fill(s, [x - 0.001 for x in noise], [-0.004] * 200, trades=30)
    assert sc.score(s, "IN")["verdict"] == "UNPROVEN"


def test_scan_records_the_benchmark_once_and_catches_up(world):  # noqa: F811
    def saved():
        return world.desk.store.all("SELECT session_day d, ret FROM benchmark WHERE market='IN' ORDER BY d")

    bars = world.data["IN"].bars
    world.go("2027-01-04T17:00:00+05:30")
    want = sum(b[-1].close / b[-2].close - 1 for b in bars.values()) / 2
    assert [(r["d"], pytest.approx(r["ret"])) for r in saved()] == [("2027-01-04", want)]
    world.desk.switch(True)  # repeats the scan
    world.go("2027-01-04T17:30:00+05:30")
    assert len(saved()) == 1
    # The backend is down on Tuesday, and AAA splits 1:2 on Wednesday.
    for s in bars:
        bars[s] = trend(date(2027, 1, 6), step=0.4 if s == "AAA" else 0.2)
    a, b = bars["AAA"], bars["BBB"]
    a[-1] = a[-1]._replace(open=a[-1].open / 2, high=a[-1].high / 2, low=a[-1].low / 2, close=a[-1].close / 2)
    world.go("2027-01-06T17:00:00+05:30")
    assert [r["d"] for r in saved()] == ["2027-01-04", "2027-01-05", "2027-01-06"]
    assert saved()[-1]["ret"] == pytest.approx(b[-1].close / b[-2].close - 1)


def test_score_route(world, monkeypatch):  # noqa: F811
    monkeypatch.setattr(api, "_desk", world.desk)
    world.buy()
    world.go("2027-01-05T15:29:00+05:30")
    world.data["IN"].bars = {s: trend(date(2027, 1, 5)) for s in ("AAA", "BBB")}
    world.go("2027-01-05T17:00:00+05:30")
    india, us = api.scores()["markets"]
    assert (india["verdict"], india["days"]) == ("COLLECTING", 1)
    assert india["return_pct"] < 0  # entry costs
    assert us["return_pct"] is None
