"""Scanner: instrument lists, feeds, rules, entries, exits, limits, recovery and failure handling."""
import gzip
import json
from datetime import date, datetime, timedelta, timezone

import httpx
import pytest
from fastapi.testclient import TestClient

import app.audit as audit
from app import main
from app.scanner import api, costs, rules
from app.scanner.engine import Scanner, ScannerError
from app.scanner.feeds import IndiaFeed, Tick, Underlying, Universe, UsFeed, parse_india, parse_us
from app.scanner.settings import ScannerSettings
from app.stocks.costs import order_charges
from app.stocks.data import DataError
from app.stocks.markets import INDIA
from app.stocks.store import Store
from app.stocks.strategies import Bar

MONTH_END, NEXT = date(2027, 1, 29), date(2027, 2, 1)  # Friday and Monday


def at(text):
    return datetime.fromisoformat(text).astimezone(timezone.utc)


def series(last, n=280, start=100.0, step=0.4, volume=3e6, wobble=0.5):
    days, d = [], last
    while len(days) < n:
        if d.weekday() < 5:
            days.append(d)
        d -= timedelta(days=1)
    out, price = [], start
    for i, day in enumerate(reversed(days)):
        price += step + (wobble if i % 2 else -wobble)
        out.append(Bar(day, price - 0.2, price + 1, price - 1, price, volume))
    return out


class FakeFeed:
    def __init__(self, clock, prefix):
        self.clock, self.prefix = clock, prefix
        self.history, self.live, self.error, self.age, self.chains = {}, {}, None, timedelta(seconds=5), {}
        self.uni = Universe({}, frozenset())

    def configured(self):
        return None

    def universe(self, day):
        return self.uni

    def bars(self, keys, start, end):
        if self.error:
            raise self.error
        return {s: [b for b in self.history[s] if start <= b.day <= end] for s in keys if s in self.history}

    def ticks(self, keys):
        if self.error:
            raise self.error
        out = {}
        for k in keys:
            t = self.live.get(k)
            if t:
                out[k] = Tick(**{"at": self.clock() - self.age, **t})
        return out

    def chain(self, key, expiry):
        return self.chains[key]


class World:
    def __init__(self, path):
        self.now, self.path = at("2027-01-29T17:00:00+05:30"), path
        self.feeds = {c: FakeFeed(lambda: self.now, c) for c in ("IN", "US")}
        self.fx = 90.0
        self.scanner = self.restart()

    def restart(self):
        self.scanner = Scanner(Store(self.path), self.feeds, lambda: self.fx, lambda: self.now)
        return self.scanner

    def cycle(self, when=None, code="IN", times=1):
        if when:
            self.now = at(when)
        for _ in range(times):
            self.scanner.cycle(code)

    def setups(self, style):
        return {r["symbol"]: r for r in self.scanner.store.all("SELECT * FROM setups WHERE style=? ORDER BY created_at", style)}

    def trades(self, **where):
        rows = self.scanner.store.all("SELECT * FROM paper_trades ORDER BY opened_at")
        return [r for r in rows if all(r[k] == v for k, v in where.items())]

    def alerts(self, code="IN"):
        return {a["code"]: a["message"] for a in self.scanner.store.all("SELECT * FROM alerts WHERE market=?", code)}


@pytest.fixture
def world(tmp_path, monkeypatch):
    monkeypatch.setattr(audit, "DB_PATH", tmp_path / "audit.db")
    audit.init_audit()
    w = World(tmp_path / "scanner.db")
    india = w.feeds["IN"]
    names = [f"S{i:02d}" for i in range(60)]
    india.uni = Universe({n: f"NSE_EQ|{n}" for n in names}, frozenset(names[:30]),
                         {"NIFTY": Underlying("NIFTY", "NSE_INDEX|Nifty 50", "INDEX", {date(2027, 2, 2): 65, date(2027, 2, 9): 65}),
                          "S01": Underlying("S01", "NSE_EQ|S01", "STOCK", {date(2027, 2, 25): 5000})})
    for i, n in enumerate(names):  # S59 has the strongest trend
        india.history[n] = series(MONTH_END, step=0.05 + i * 0.01)
        india.live[f"NSE_EQ|{n}"] = {"price": india.history[n][-1].close, "volume": 3e6}
    india.history["NIFTY"] = series(MONTH_END, start=20000, step=20, volume=0)
    india.live["NSE_INDEX|Nifty 50"] = {"price": 25600.0}
    return w


def chain(spot, step=50.0, half=1.0):
    """Prices with a time value that fades away from the money."""
    rows, base = [], round(spot / step) * step
    for i in range(-8, 9):
        k = base + i * step
        time_value = max(5.0, 160 - abs(k - spot) * 0.4)
        ce, pe = max(0, spot - k) + time_value, max(0, k - spot) + time_value
        rows.append({"strike": k, "CE": {"key": f"NSE_FO|C{k:.0f}", "bid": ce - half, "ask": ce + half},
                     "PE": {"key": f"NSE_FO|P{k:.0f}", "bid": pe - half, "ask": pe + half}})
    return rows


def show_chain(feed, rows):
    for r in rows:
        for kind in ("CE", "PE"):
            q = r[kind]
            feed.live[q["key"]] = {"price": (q["bid"] + q["ask"]) / 2, "bid": q["bid"], "ask": q["ask"]}


def scanned(world):
    world.cycle(times=3)
    assert world.scanner.store.get("scan:IN")["finished_at"]
    return world


# ── data ─────────────────────────────────────────────────────────────────────
def expiry_ms(day):
    return int(at(f"{day}T15:30:00+05:30").timestamp() * 1000)


INSTRUMENTS = [
    {"segment": "NSE_EQ", "instrument_type": "EQ", "trading_symbol": "ABC", "instrument_key": "NSE_EQ|INE1", "security_type": "NORMAL"},
    {"segment": "NSE_EQ", "instrument_type": "EQ", "trading_symbol": "TINY", "instrument_key": "NSE_EQ|INE2", "security_type": "SME"},
    {"segment": "NSE_EQ", "instrument_type": "BE", "trading_symbol": "BETYPE", "instrument_key": "NSE_EQ|INE3"},
    *({"segment": "NSE_FO", "instrument_type": k, "underlying_symbol": "ABC", "underlying_key": "NSE_EQ|INE1",
       "lot_size": 700, "expiry": expiry_ms("2027-02-25"), "instrument_key": f"NSE_FO|{k}"} for k in ("CE", "PE", "FUT")),
    {"segment": "NSE_FO", "instrument_type": "CE", "underlying_symbol": "NIFTY", "underlying_key": "NSE_INDEX|Nifty 50",
     "lot_size": 65, "expiry": expiry_ms("2027-02-09"), "instrument_key": "NSE_FO|N2"},
    {"segment": "NSE_FO", "instrument_type": "PE", "underlying_symbol": "NIFTY", "underlying_key": "NSE_INDEX|Nifty 50",
     "lot_size": 65, "expiry": expiry_ms("2027-02-02"), "instrument_key": "NSE_FO|N1"},
    {"segment": "NSE_FO", "instrument_type": "CE", "underlying_symbol": "GONE", "underlying_key": "NSE_EQ|INE9",
     "lot_size": 10, "expiry": expiry_ms("2027-02-25"), "instrument_key": "NSE_FO|G"},
]


def test_india_list_finds_stocks_and_every_option_underlying():
    u = parse_india(INSTRUMENTS, [INSTRUMENTS[0]])
    assert u.keys == {"ABC": "NSE_EQ|INE1"} and u.shortable == {"ABC"}
    assert set(u.underlyings) == {"ABC", "NIFTY"}
    assert u.underlyings["ABC"].kind == "STOCK" and u.underlyings["ABC"].lots == {date(2027, 2, 25): 700}
    assert list(u.underlyings["NIFTY"].lots) == [date(2027, 2, 2), date(2027, 2, 9)]


def test_funds_are_left_out_because_momentum_mistakes_cash_for_strength():
    fund = {**INSTRUMENTS[0], "trading_symbol": "LIQUIDCASE", "instrument_key": "NSE_EQ|INF0R8F01042"}
    assert "LIQUIDCASE" not in parse_india([*INSTRUMENTS, fund], []).keys
    rows = [{"trading_symbol": s, "instrument_key": s, "name": n} for s, n in (
        ("TQQQ", "ProShares UltraPro QQQ"), ("SPY", "SPDR S&P 500 ETF Trust"), ("AAPL", "Apple Inc"), ("NTRS", "Northern Trust"))]
    assert set(parse_us(rows).keys) == {"AAPL", "NTRS"}


def test_us_list_skips_untradable_and_odd_symbols():
    rows = [{"trading_symbol": s, "instrument_key": f"US_EQ|{s}", "tradable": t}
            for s, t in (("AAPL", True), ("BRK.B", True), ("OLD", False), ("ABC-WT", True), ("TOOLONG", True))]
    assert set(parse_us(rows).keys) == {"AAPL", "BRK.B"}


def test_india_feed_reads_quotes_bars_and_chain():
    stamp = int(at("2027-02-01T10:00:00+05:30").timestamp() * 1000)

    def answer(request):
        path = request.url.path
        if path.endswith("NSE.json.gz"):
            return httpx.Response(200, content=gzip.compress(json.dumps(INSTRUMENTS).encode()))
        if path.endswith("NSE_MIS.json.gz"):
            return httpx.Response(404)
        assert request.method == "GET" and request.headers["Authorization"] == "Bearer t"
        if path.endswith("/market-quote/quotes"):
            return httpx.Response(200, json={"data": {
                "NSE_EQ:ABC": {"instrument_token": "NSE_EQ|INE1", "last_price": 101.5, "last_trade_time": str(stamp), "volume": 900,
                               "ohlc": {"open": 100, "high": 102, "low": 99}, "upper_circuit_limit": 120, "lower_circuit_limit": 80,
                               "depth": {"buy": [{"price": 101.4}], "sell": [{"price": 101.6}]}},
                "NSE_INDEX:Nifty 50": {"instrument_token": "NSE_INDEX|Nifty 50", "last_price": 25000, "last_trade_time": None,
                                       "timestamp": "2027-02-01T10:00:00.000+05:30"},
                "NSE_EQ:DEAD": {"instrument_token": "NSE_EQ|INE8", "last_price": 5, "last_trade_time": None,
                                "timestamp": "2027-02-01T10:00:00.000+05:30"}}})
        if path.endswith("/option/chain"):
            assert request.url.params["expiry_date"] == "2027-02-02"
            leg = lambda k: {"instrument_key": k, "market_data": {"bid_price": 9, "ask_price": 10, "oi": 650}}
            return httpx.Response(200, json={"data": [{"strike_price": 25000, "underlying_spot_price": 25010,
                                                       "call_options": leg("C"), "put_options": leg("P")}]})
        return httpx.Response(200, json={"data": {"candles": [["2027-01-29T00:00:00+05:30", 1, 3, 1, 2, 50, 0]]}})

    feed = IndiaFeed("t", httpx.MockTransport(answer))
    assert feed.universe(NEXT).shortable == frozenset()  # no list means nothing can be shorted
    ticks = feed.ticks(["NSE_EQ|INE1", "NSE_INDEX|Nifty 50", "NSE_EQ|INE8"])
    assert set(ticks) == {"NSE_EQ|INE1", "NSE_INDEX|Nifty 50"}  # a stock that never traded has no price time
    t = ticks["NSE_EQ|INE1"]
    assert (t.price, t.bid, t.ask, t.open, t.volume, t.upper) == (101.5, 101.4, 101.6, 100, 900, 120)
    assert t.at == ticks["NSE_INDEX|Nifty 50"].at == at("2027-02-01T10:00:00+05:30")
    assert feed.bars({"ABC": "NSE_EQ|INE1"}, NEXT, NEXT)["ABC"][0].close == 2
    spot, rows = feed.chain("NSE_INDEX|Nifty 50", date(2027, 2, 2))
    assert spot == 25010 and rows[0]["CE"] == {"key": "C", "bid": 9, "ask": 10, "oi": 650}


def test_us_feed_reads_snapshots():
    def answer(request):
        return httpx.Response(200, json={"AAPL": {"latestTrade": {"p": 200, "t": "2027-02-01T15:00:00.123456789Z"},
                                                  "dailyBar": {"o": 198, "h": 201, "l": 197, "v": 5000},
                                                  "latestQuote": {"bp": 199.9, "ap": 200.1}}, "BAD": None})
    ticks = UsFeed("k", "s", httpx.MockTransport(answer)).ticks(["US_EQ|AAPL", "US_EQ|BAD"])
    assert set(ticks) == {"US_EQ|AAPL"} and ticks["US_EQ|AAPL"].ask == 200.1


# ── rules and costs ──────────────────────────────────────────────────────────
def test_charges_match_the_published_rates():
    # ₹50,000 intraday: ₹20 brokerage, ₹1.535 exchange, ₹0.05 SEBI, 18% GST on those, stamp or STT.
    assert costs.intraday("BUY", 500, 100) == pytest.approx(1.18 * 21.585 + 1.5, abs=0.01)
    assert costs.intraday("SELL", 500, 100) == pytest.approx(1.18 * 21.585 + 12.5, abs=0.01)
    assert costs.option("SELL", 100, 65) == pytest.approx(1.18 * (20 + 2.30945 + 0.0325 + 0.0065) + 9.75, abs=0.01)
    assert costs.charges("SWING", "BUY", 100, 10) == costs.charges("MONTHLY", "BUY", 100, 10) == order_charges("IN", "BUY", 100, 10)
    assert costs.charges("SWING_US", "BUY", 100, 1) == order_charges("US", "BUY", 100, 1)
    with pytest.raises(ValueError):
        costs.charges("INTRADAY", "HOLD", 1, 1)


def test_short_term_signals():
    bars = series(MONTH_END)
    assert rules.short_term(bars) is None and rules.short_term(bars[-200:]) is None
    last = bars[-1]
    up = bars[:-1] + [last._replace(close=last.close + 10, high=last.close + 11, volume=6e6)]
    assert rules.short_term(up).rule == rules.BREAKOUT
    assert rules.short_term(up[:-1] + [up[-1]._replace(volume=3e6)]) is None  # no extra volume
    dip = bars[:-3] + [b._replace(close=b.close - 4 * i, low=b.close - 4 * i - 1) for i, b in enumerate(bars[-3:], 1)]
    assert rules.short_term(dip).rule == rules.PULLBACK
    assert rules.short_term_exit(rules.PULLBACK, bars, 1) and rules.short_term_exit(rules.BREAKOUT, bars, 15)
    assert rules.short_term_exit(rules.BREAKOUT, bars, 14) is None


def test_momentum_ranks_only_in_a_healthy_market():
    assert rules.momentum(series(MONTH_END, step=0.5)) > rules.momentum(series(MONTH_END, step=0.1)) > 0
    assert rules.momentum(series(MONTH_END, start=300, step=-0.3)) is None
    assert rules.momentum(series(MONTH_END, n=252)) is None
    jumpy = series(MONTH_END)
    jumpy = [b if i < 200 else b._replace(open=b.open * 2, high=b.high * 2, low=b.low * 2, close=b.close * 2) for i, b in enumerate(jumpy)]
    assert rules.momentum(jumpy) is None  # looks like an unadjusted split
    rows = [("A", 9, True, 1.0), ("B", 8, True, 3.0), ("C", 7, False, None)]
    assert rules.rank(rows) == ["B", "A"]
    assert rules.rank([("A", 9, True, 1.0), ("C", 7, False, None), ("D", 7, False, None)]) == []


def test_opening_range_needs_activity_and_a_direction():
    up = rules.opening_range(100, 103, 99, 102, 1e6, 5e6, 4)
    assert (up.direction, up.price, up.stop_distance) == (1, 103, 2)
    assert rules.opening_range(100, 103, 97, 98, 1e6, 5e6, 4).price == 97
    assert rules.opening_range(100, 103, 99, 102, 1e5, 5e6, 4) is None
    assert rules.opening_range(100, 103, 99, 100, 1e6, 5e6, 4) is None


def test_spread_is_defined_risk_and_reports_why_it_is_refused():
    rows = chain(25600)
    s = rules.debit_spread(rows, 25600, 1, 65, 6000, 50_000, "INDEX")
    long, short = s.legs
    assert (long.strike, long.kind, long.side, short.strike, short.side) == (25600, "CE", 1, 25800, -1)
    assert s.debit == pytest.approx(long.ask - short.bid)
    assert s.max_loss == pytest.approx(s.debit * 65 + s.fees, abs=0.01)
    assert s.max_profit == pytest.approx((200 - s.debit) * 65 - s.fees, abs=0.01)
    assert s.margin == pytest.approx(s.max_loss + 0.02 * 25800 * 65, abs=0.01)
    assert rules.debit_spread(rows, 25600, -1, 65, 6000, 50_000, "INDEX").legs[1].strike == 25400
    assert "over the ₹1,000 limit" in rules.debit_spread(rows, 25600, 1, 65, 1000, 50_000, "INDEX")
    assert "margin" in rules.debit_spread(rows, 25600, 1, 65, 6000, 20_000, "INDEX")
    assert "tight two-sided" in rules.debit_spread(chain(25600, half=20), 25600, 1, 65, 6000, 50_000, "INDEX")
    assert "empty" in rules.debit_spread([], 25600, 1, 65, 6000, 50_000, "INDEX")


def test_stock_size_respects_risk_cash_and_costs():
    qty, no = rules.stock_size("INTRADAY", 500, 10, 500, 25_000)
    assert no is None and qty == 49  # cash is the limit, with room for charges
    assert "Costs would be" in rules.stock_size("INTRADAY", 500, 2, 500, 25_000)[1]
    assert "doesn't fit" in rules.stock_size("SWING", 30_000, 1000, 1500, 25_000)[1]
    assert "Costs would be" in rules.stock_size("SWING_US", 100, 4, 8, 280)[1]


# ── scan ─────────────────────────────────────────────────────────────────────
def test_scan_covers_everything_in_batches_and_survives_a_restart(world):
    world.cycle()
    state = world.scanner.store.get("scan:IN")
    assert (state["listed"], state["liquid"], state["underlyings"], state["checked"]) == (60, 60, 2, 60)
    assert not state["finished_at"]
    world.restart()
    world.cycle()
    state = world.scanner.store.get("scan:IN")
    assert state["checked"] == 61 and state["finished_at"]
    before = world.scanner.store.all("SELECT id FROM setups")
    world.cycle(times=2)
    assert world.scanner.store.all("SELECT id FROM setups") == before
    options = world.setups("OPTIONS")
    assert {s: x["status"] for s, x in options.items()} == {"NIFTY": "WAITING", "S01": "LISTED"}
    assert "only tested on Nifty" in options["S01"]["note"]


def test_scan_waits_for_complete_prices_and_keeps_the_alert(world):
    good = dict(world.feeds["IN"].history)
    for s in list(good)[:30]:
        world.feeds["IN"].history[s] = good[s][:-1]
    world.cycle(times=2)
    assert "Waiting for complete" in world.alerts()["scan"]
    world.feeds["IN"].history = good
    world.cycle("2027-01-29T17:16:00+05:30", times=2)
    assert "scan" not in world.alerts() and world.scanner.store.get("scan:IN")["finished_at"]


def test_a_missed_evening_scan_is_done_the_next_morning(world):
    world.cycle("2027-02-01T08:00:00+05:30", times=2)  # quotes are now from Monday, bars still end on Friday
    assert world.scanner.store.get("scan:IN")["day"] == MONTH_END.isoformat() and "scan" not in world.alerts()
    assert world.setups("MONTHLY")["S59"]["session_day"] == NEXT.isoformat()


def test_monthly_list_only_at_month_end(world):
    scanned(world)
    picks = list(world.setups("MONTHLY").values())
    assert len(picks) == rules.MOMENTUM_KEEP and max(picks, key=lambda p: p["score"])["symbol"] == "S59"
    assert picks[0]["session_day"] == NEXT.isoformat()


def test_a_missed_month_end_is_ranked_on_the_next_scan(world):
    for s, bars in world.feeds["IN"].history.items():
        world.feeds["IN"].history[s] = series(NEXT, step=0.05 + int(s[1:]) * 0.01) if s != "NIFTY" else series(NEXT, start=20000, step=20)
    for t in world.feeds["IN"].live.values():
        t["at"] = at("2027-02-01T15:29:00+05:30")
    world.cycle("2027-02-01T17:00:00+05:30", times=2)
    assert world.setups("MONTHLY")["S59"]["session_day"] == "2027-02-02"


def test_no_monthly_list_in_mid_month(world):
    for s, bars in world.feeds["IN"].history.items():
        world.feeds["IN"].history[s] = [b for b in bars if b.day <= date(2027, 1, 20)]
    for t in world.feeds["IN"].live.values():
        t["at"] = at("2027-01-20T15:29:00+05:30")
    world.cycle("2027-01-20T17:00:00+05:30", times=2)
    assert world.scanner.store.get("scan:IN")["finished_at"] and not world.setups("MONTHLY")


# ── stock trades ─────────────────────────────────────────────────────────────
def bought(world):
    scanned(world)
    world.scanner.switch(True)
    world.cycle("2027-02-01T09:21:00+05:30")
    return world.trades(style="MONTHLY")


def test_nothing_trades_until_switched_on(world):
    scanned(world)
    world.cycle("2027-02-01T09:21:00+05:30")
    assert not world.trades() and world.setups("MONTHLY")["S59"]["note"] == "Paper trading is off"
    world.cycle("2027-02-01T15:31:00+05:30")
    assert world.setups("MONTHLY")["S59"]["status"] == "EXPIRED"


def test_monthly_buys_the_best_five_once(world):
    trades = bought(world)
    assert sorted(t["symbol"] for t in trades) == ["S55", "S56", "S57", "S58", "S59"]
    world.cycle()
    assert len(world.trades(style="MONTHLY")) == 5
    t = trades[0]
    assert t["qty"] * t["entry"] <= 10_000 and t["entry"] > t["mark"]  # slippage is against the trade
    assert t["max_loss"] <= 2_000
    account = world.scanner.account("MONTHLY")
    assert account["pnl"] < 0 and account["free"] < 5_000  # costs count from the start
    assert audit.verify_chain()["valid"]


def test_stop_sells_and_the_money_is_free_the_next_day(world):
    t = bought(world)[0]
    world.feeds["IN"].live[t["key"]]["price"] = t["stop"] - 1
    world.cycle("2027-02-01T11:00:00+05:30")
    done = world.trades(id=t["id"])[0]
    assert done["exit_reason"].startswith("Stop hit") and done["exit"] < t["stop"] - 1
    expected = (done["exit"] - t["entry"]) * t["qty"] - t["entry_charges"] - done["exit_charges"]
    assert done["pnl"] == pytest.approx(expected)
    free = world.scanner.account("MONTHLY")["free"]
    world.now = at("2027-02-02T10:00:00+05:30")
    assert world.scanner.account("MONTHLY")["free"] > free + 6_000


def test_monthly_picks_close_at_their_target(world):
    t = bought(world)[0]
    assert t["target"] == pytest.approx(t["entry"] + 5 * (t["entry"] - t["stop"]))  # five times the 20% stop
    # Rises in steps, as a jump of 30% overnight would pause the trade.
    for price, hour in ((t["entry"] * 1.25, 11), (t["entry"] * 1.6, 12), (t["target"] - 0.5, 13)):
        world.feeds["IN"].live[t["key"]]["price"] = price
        world.scanner.store.run("UPDATE paper_trades SET last_close=? WHERE id=?", price, t["id"])
        world.cycle(f"2027-02-01T{hour}:00:00+05:30")
        assert world.trades(id=t["id"])[0]["closed_at"] is None
    world.feeds["IN"].live[t["key"]]["price"] = t["target"]
    world.cycle("2027-02-01T14:00:00+05:30")
    done = world.trades(id=t["id"])[0]
    assert done["exit_reason"] == f"Target reached at {t['target']:.2f}" and done["pnl"] > 0


def test_every_scanner_stock_style_has_a_target(world):
    scanned(world)
    s = world.scanner
    s.switch(True)
    x = dict(world.setups("MONTHLY")["S59"])
    tick = s.feeds["IN"].ticks([x["key"]])[x["key"]]
    got = []
    s._open = lambda x, day, **row: got.append(row)
    for style in ("SWING", "MONTHLY"):
        s._enter_stock(style, {**x, "style": style, "stop_distance": tick.price * 0.05, "price": tick.price * 1.1}, tick, NEXT.isoformat())
    assert len(got) == 2
    for row in got:
        assert row["target"] - row["entry"] == pytest.approx(5 * (row["entry"] - row["stop"]))


def test_older_open_trades_get_a_target_on_restart(world):
    t = bought(world)[0]
    world.scanner.store.run("UPDATE paper_trades SET target=NULL, stop=stop*1.1")
    type(world.scanner)(world.scanner.store, world.scanner.feeds, world.scanner.usd_inr, world.scanner.clock)
    assert world.trades(id=t["id"])[0]["target"] == pytest.approx(t["target"])


def test_stale_price_never_trades_and_raises_an_alert(world):
    t = bought(world)[0]
    world.feeds["IN"].live[t["key"]]["price"] = t["stop"] - 5
    world.feeds["IN"].age = timedelta(minutes=10)
    world.cycle("2027-02-01T11:00:00+05:30")
    assert world.trades(id=t["id"])[0]["closed_at"] is None
    assert "stop can't be checked" in world.alerts()[f"unprotected:{t['id']}"]


def test_suspected_split_pauses_the_trade_until_confirmed(world):
    t = bought(world)[0]
    pnl = t["pnl"]
    world.feeds["IN"].live[t["key"]]["price"] = t["last_close"] / 2
    world.cycle("2027-02-02T10:00:00+05:30")
    paused = world.trades(id=t["id"])[0]
    assert paused["frozen"] and paused["closed_at"] is None and paused["pnl"] == pytest.approx(pnl)
    with pytest.raises(ScannerError):
        world.scanner.request_close(t["id"])
    world.scanner.resolve_split(t["id"], 2)
    world.cycle()
    after = world.trades(id=t["id"])[0]
    assert after["qty"] == 2 * t["qty"] and not after["frozen"] and after["closed_at"] is None
    assert after["pnl"] == pytest.approx(pnl, abs=5)


def test_monthly_review_drops_a_stock_that_fell_back(world):
    trades = bought(world)
    gone = trades[0]["symbol"]
    end = date(2027, 2, 26)
    for s in world.feeds["IN"].history:
        world.feeds["IN"].history[s] = series(end, step=0.05 + int(s[1:]) * 0.01) if s != "NIFTY" else series(end, start=20000, step=20)
        if s != "NIFTY":
            world.feeds["IN"].live[f"NSE_EQ|{s}"] = {"price": world.feeds["IN"].history[s][-1].close, "volume": 3e6}
    weak = world.feeds["IN"].history[gone]
    world.feeds["IN"].history[gone] = [b._replace(volume=b.volume) for b in weak[:-22]] + [
        b._replace(close=b.close * 0.9, low=b.close * 0.89, open=b.close * 0.9, high=b.close * 0.91) for b in weak[-22:]]
    world.cycle("2027-02-26T17:00:00+05:30", times=3)
    row = world.trades(symbol=gone)[0]
    assert "No longer among" in row["exit_reason"] and row["closed_at"] is None
    assert world.trades(symbol=trades[1]["symbol"])[0]["exit_reason"] is None


def test_us_trades_use_dollars_and_wait_for_a_rate(world):
    us = world.feeds["US"]
    names = [f"U{chr(65 + i // 26)}{chr(65 + i % 26)}" for i in range(55)]
    us.uni = Universe({n: f"US_EQ|{n}" for n in names})
    for n in names:
        us.history[n] = series(MONTH_END)
        us.live[f"US_EQ|{n}"] = {"price": us.history[n][-1].close, "volume": 3e6}
    b = us.history["UAA"][-1]
    us.history["UAA"][-1] = b._replace(close=b.close + 10, high=b.close + 11, volume=6e6)
    us.live["US_EQ|UAA"]["price"] = b.close + 10
    world.cycle("2027-01-29T17:00:00-05:00", code="US", times=2)
    assert list(world.setups("SWING_US")) == ["UAA"]
    world.scanner.switch(True)
    world.cycle("2027-02-01T09:40:00-05:00", code="US")
    assert "list only" in world.setups("SWING_US")["UAA"]["note"]
    world.scanner.update_settings({"capital": 1_000_000, "SWING_US": {"trade": True, "risk_per_trade": 20_000}})
    world.fx = None
    world.cycle(code="US")
    assert "USD/INR" in world.setups("SWING_US")["UAA"]["note"]
    world.fx = 90.0
    world.cycle(code="US")
    t = world.trades()[0]
    assert t["fx"] == 90 and t["tied"] == pytest.approx((t["qty"] * t["entry"] + t["entry_charges"]) * 90)


# ── intraday ─────────────────────────────────────────────────────────────────
def morning(world, symbol="S05", up=True):
    scanned(world)
    world.scanner.update_settings({"MONTHLY": {"trade": False}, "OPTIONS": {"trade": False}})
    world.scanner.switch(True)
    feed = world.feeds["IN"]
    for i in range(60):
        n = f"S{i:02d}"
        p = feed.history[n][-1].close
        feed.live[f"NSE_EQ|{n}"] = {"price": p, "open": p, "high": p + 0.5, "low": p - 0.5, "volume": 1e4}
    p = feed.history[symbol][-1].close
    end = p + 2 if up else p - 2
    feed.live[f"NSE_EQ|{symbol}"] = {"price": end, "open": p, "high": p + 2.5, "low": p - 2.5, "volume": 1e6}
    # The made-up daily range is about 2.2. Widen it, so costs stay small against the stop.
    world.scanner.store.run("UPDATE stats SET atr=5 WHERE symbol=?", symbol)
    return feed.live[f"NSE_EQ|{symbol}"], p


def test_intraday_breakout_enters_and_is_closed_by_the_end_of_the_day(world):
    tick, p = morning(world)
    world.cycle("2027-02-01T09:30:20+05:30")
    assert list(world.setups("INTRADAY")) == ["S05"] and not world.trades()
    tick["price"] = p + 2.6
    world.cycle("2027-02-01T09:40:00+05:30")
    t = world.trades()[0]
    assert t["direction"] == 1 and t["stop"] == pytest.approx(t["entry"] - 2.5) and t["target"] == pytest.approx(t["entry"] + 5)
    world.cycle("2027-02-01T15:09:00+05:30")
    assert world.trades()[0]["closed_at"] is None
    world.cycle("2027-02-01T15:10:30+05:30")
    assert world.trades()[0]["exit_reason"] == "Closed before the end of the day"


def test_intraday_short_profits_from_a_fall(world):
    tick, p = morning(world, up=False)
    world.cycle("2027-02-01T09:30:20+05:30")
    tick["price"] = p - 2.6
    world.cycle("2027-02-01T09:40:00+05:30")
    t = world.trades()[0]
    assert t["direction"] == -1 and t["stop"] > t["entry"] > t["target"]
    tick["price"] = t["target"] - 0.1
    world.cycle("2027-02-01T10:00:00+05:30")
    t = world.trades()[0]
    assert t["exit_reason"].startswith("Target") and t["pnl"] > 0


def test_intraday_never_shorts_a_stock_the_broker_does_not_allow(world):
    morning(world, symbol="S45", up=False)
    world.cycle("2027-02-01T09:30:20+05:30")
    assert not world.setups("INTRADAY")


def test_intraday_skips_stocks_near_the_circuit_or_past_the_trigger(world):
    tick, p = morning(world)
    world.cycle("2027-02-01T09:30:20+05:30")
    tick.update(price=p + 2.6, upper=p + 2.7)
    world.cycle("2027-02-01T09:40:00+05:30")
    assert "circuit" in world.setups("INTRADAY")["S05"]["note"] and not world.trades()


def test_missing_the_opening_range_means_no_intraday_trades(world):
    morning(world)
    world.cycle("2027-02-01T09:45:00+05:30")
    assert "missed" in world.scanner.store.get("range")["note"] and not world.setups("INTRADAY")


# ── options ──────────────────────────────────────────────────────────────────
def option_trade(world):
    scanned(world)
    world.scanner.update_settings({"MONTHLY": {"trade": False}, "INTRADAY": {"trade": False}})
    world.scanner.switch(True)
    rows = chain(25600)
    world.feeds["IN"].chains = {"NSE_INDEX|Nifty 50": (25600, rows), "NSE_EQ|S01": (world.feeds["IN"].history["S01"][-1].close, [])}
    show_chain(world.feeds["IN"], rows)
    world.cycle("2027-02-01T09:31:00+05:30")
    return world.trades(style="OPTIONS")


def test_option_spread_is_bought_on_the_first_expiry_with_enough_days(world):
    t = option_trade(world)[0]
    assert t["expiry"] == "2027-02-09" and t["qty"] == 65       # 2 February is one day away
    assert t["exit_by"] == "2027-02-08"                          # a Monday, the session before expiry
    assert [leg["side"] for leg in json.loads(t["legs"])] == [1, -1]
    assert t["max_loss"] <= 5_000 and t["stop"] == pytest.approx(t["entry"] / 2)
    assert t["pnl"] < 0  # the bid-ask gap and fees are already counted


def test_option_exits_at_target_stop_and_expiry(world):
    t = option_trade(world)[0]
    long, short = json.loads(t["legs"])
    live = world.feeds["IN"].live
    live[long["key"]].update(bid=None)
    world.cycle("2027-02-01T10:00:00+05:30")
    assert "nobody is bidding" in world.alerts()[f"unprotected:{t['id']}"]
    live[long["key"]].update(bid=long["bid"])
    world.cycle("2027-02-08T15:09:00+05:30")
    assert world.trades(id=t["id"])[0]["closed_at"] is None
    world.cycle("2027-02-08T15:10:00+05:30")
    done = world.trades(id=t["id"])[0]
    assert done["exit_reason"] == "Closed ahead of expiry"
    assert done["exit"] == pytest.approx(long["bid"] - short["ask"])
    assert done["pnl"] == pytest.approx((done["exit"] - t["entry"]) * 65 - t["entry_charges"] - done["exit_charges"])


def test_an_option_leg_without_a_bid_is_settled_after_expiry(world):
    t = option_trade(world)[0]
    long, short = json.loads(t["legs"])
    feed = world.feeds["IN"]
    feed.live[long["key"]].update(bid=None)
    feed.live["NSE_INDEX|Nifty 50"].update(price=long["strike"] + 40)  # worth something, so a missing bid is a gap in the data
    world.cycle("2027-02-09T15:20:00+05:30")
    assert world.trades(id=t["id"])[0]["closed_at"] is None
    world.cycle("2027-02-10T09:20:00+05:30")  # expired, but the closing price isn't available yet
    assert world.trades(id=t["id"])[0]["closed_at"] is None and f"unprotected:{t['id']}" in world.alerts()
    feed.history["NIFTY"] = [*feed.history["NIFTY"], Bar(date(2027, 2, 9), 0, 0, 0, long["strike"] + 50, 0)]
    world.cycle("2027-02-10T09:21:00+05:30")
    done = world.trades(id=t["id"])[0]
    assert done["exit"] == 50 and done["exit_reason"].startswith("Expired with NIFTY") and done["pnl"] < 0
    assert f"unprotected:{t['id']}" not in world.alerts()


def test_a_bonus_issue_pauses_the_trade(world):
    t = bought(world)[0]
    feed = world.feeds["IN"]
    for s in feed.history:
        feed.history[s] = series(NEXT, step=0.05 + int(s[1:]) * 0.01) if s != "NIFTY" else series(NEXT, start=20000, step=20)
    for x in feed.live.values():
        x["at"] = at("2027-02-01T15:29:00+05:30")
    world.cycle("2027-02-01T17:00:00+05:30", times=2)
    for x in feed.live.values():
        x.pop("at")
    close = world.trades(id=t["id"])[0]["last_close"]
    feed.live[t["key"]].update(price=close * 0.75, previous=close * 0.75)
    world.cycle("2027-02-02T09:16:00+05:30")
    assert world.trades(id=t["id"])[0]["frozen"] and not world.trades(id=t["id"])[0]["closed_at"]


def test_option_target(world):
    t = option_trade(world)[0]
    long, short = json.loads(t["legs"])
    live = world.feeds["IN"].live
    live[long["key"]].update(bid=t["target"] + 11, ask=t["target"] + 12)
    live[short["key"]].update(bid=9, ask=10)
    world.cycle("2027-02-02T10:00:00+05:30")
    done = world.trades(id=t["id"])[0]
    assert done["exit_reason"].startswith("Target") and done["pnl"] > 0


def test_stale_chain_is_not_traded(world):
    scanned(world)
    world.scanner.switch(True)
    world.feeds["IN"].chains = {"NSE_INDEX|Nifty 50": (25000, chain(25000)), "NSE_EQ|S01": (100, [])}
    world.cycle("2027-02-01T09:31:00+05:30")
    assert not world.trades(style="OPTIONS") and "behind the market" in world.setups("OPTIONS")["NIFTY"]["note"]


# ── limits and controls ──────────────────────────────────────────────────────
def test_five_ordinary_stops_dont_end_the_monthly_test(world):
    """The rupee limit equals five planned losses, and this style fell further than that in every backtest."""
    for t in bought(world):
        world.feeds["IN"].live[t["key"]]["price"] = t["entry"] * 0.78
    world.cycle("2027-02-01T10:30:00+05:30")
    assert world.scanner.pnl("MONTHLY") < -10_000 and not world.scanner.store.get("stopped:MONTHLY")


def test_monthly_position_size_follows_the_account(world):
    scanned(world)
    s = world.scanner
    s.switch(True)
    s.store.run("INSERT INTO paper_trades (id,setup_id,style,market,symbol,key,rule,direction,qty,fx,entry,entry_charges,stop,high,"
                "last_close,max_loss,tied,mark,mark_at,pnl,opened_day,opened_at,closed_day) SELECT 'old',id,style,market,'OLD','k',rule,1,1,1,1,0,1,1,1,1,0,1,'',"
                "50000,'2026-12-01','2026-12-01','2026-12-02' FROM setups LIMIT 1")
    s.store.run("UPDATE paper_trades SET closed_at='2026-12-02', style='MONTHLY' WHERE id='old'")
    world.cycle("2027-02-01T09:21:00+05:30")
    new = [t for t in world.trades(style="MONTHLY") if t["id"] != "old"]
    assert len(new) == 5 and all(18_000 < t["qty"] * t["entry"] <= 20_000 for t in new)


def test_a_held_stock_without_a_month_end_price_is_kept(world):
    """Its rank is unknown, which is not the same as having dropped out."""
    held = [t["symbol"] for t in bought(world)]
    feed = world.feeds["IN"]
    for s in feed.history:
        feed.history[s] = series(date(2027, 2, 26), step=0.05 + int(s[1:]) * 0.01) if s != "NIFTY" else \
            series(date(2027, 2, 26), start=20000, step=20)
    feed.history["S59"] = feed.history["S59"][:-1]
    for t in feed.live.values():
        t["at"] = at("2027-02-26T15:29:00+05:30")
    world.cycle("2027-02-26T17:00:00+05:30", times=2)
    assert world.scanner.store.get("monthly")["month"] == "2027-03" and "S59" in held
    assert "S59" not in world.scanner.store.get("monthly")["best"] and not world.trades(symbol="S59")[0]["exit_reason"]


def test_a_daily_loss_stops_that_style_for_the_day_and_a_large_fall_only_warns(world):
    trades = bought(world)
    for t in trades:
        world.feeds["IN"].live[t["key"]]["price"] = t["entry"] * 0.5
    world.cycle("2027-02-01T10:30:00+05:30")
    s = world.scanner
    assert "drawdown:MONTHLY" in [a["code"] for a in s.store.all("SELECT * FROM alerts WHERE level='WARN'")]
    assert s.store.get("locked:MONTHLY") == "2027-02-01" and s._blocked("INTRADAY", "2027-02-01") is None
    assert s.is_on and not s.halted and s._blocked("MONTHLY", "2027-02-01") == "Daily loss limit reached"
    assert s._blocked("MONTHLY", "2027-02-02") is None and s.pnl("MONTHLY") < -10_000


@pytest.mark.parametrize("limits, trades", (({"max_positions": 2}, 2), ({"max_entries_per_day": 3}, 3), ({"trade": False}, 0), ({}, 5)))
def test_each_styles_limits_decide_how_many_trades_open(world, limits, trades):
    world.scanner.update_settings({"MONTHLY": limits})
    assert len(bought(world)) == trades
    world.cycle("2027-02-01T09:25:00+05:30", times=2)
    assert len(world.trades(style="MONTHLY")) == trades


def test_risk_and_capital_bound_every_scanner_trade(world):
    world.scanner.update_settings({"capital": 100_000, "MONTHLY": {"risk_per_trade": 1_000}})
    got = bought(world)
    assert got and all(t["max_loss"] <= 1_000 and t["tied"] <= 20_100 for t in got)


def test_a_split_also_moves_the_target(world):
    t = bought(world)[0]
    world.scanner.store.run("UPDATE paper_trades SET target=?, frozen='check' WHERE id=?", t["entry"] * 2, t["id"])
    world.scanner.resolve_split(t["id"], 2)
    after = world.trades(id=t["id"])[0]
    assert after["target"] == pytest.approx(t["entry"]) and after["qty"] == t["qty"] * 2


def test_halt_blocks_entries_but_stops_still_work(world):
    t = bought(world)[0]
    world.scanner.halt("test")
    assert not world.scanner.is_on
    with pytest.raises(ScannerError):
        world.scanner.switch(True)
    world.feeds["IN"].live[t["key"]]["price"] = t["stop"] - 1
    world.cycle("2027-02-01T11:00:00+05:30")
    assert world.trades(id=t["id"])[0]["closed_at"]


def test_a_halt_during_an_entry_wins(world, monkeypatch):
    scanned(world)
    world.scanner.switch(True)
    real = Scanner._value
    monkeypatch.setattr(Scanner, "_value", lambda self, *a: (self.store.put("halt", "now"), real(self, *a))[1])
    world.cycle("2027-02-01T09:21:00+05:30")
    assert not world.trades()


def test_broken_audit_ledger_blocks_entries_but_not_exits(world, monkeypatch):
    t = bought(world)[0]
    broken = lambda *a, **k: (_ for _ in ()).throw(RuntimeError("disk full"))
    monkeypatch.setattr("app.scanner.engine.record_event", broken)
    world.feeds["IN"].live[t["key"]]["price"] = t["stop"] - 1
    world.cycle("2027-02-01T09:25:00+05:30")
    assert world.trades(id=t["id"])[0]["closed_at"] and "audit" in world.alerts()
    count = len(world.trades())
    with pytest.raises(RuntimeError):
        world.scanner.switch(True)
    world.cycle("2027-02-01T09:26:00+05:30")
    assert len(world.trades()) == count


def test_a_failed_scan_does_not_stop_exits(world):
    t = bought(world)[0]
    world.feeds["IN"].uni = None  # breaks everything that needs the instrument list
    world.feeds["IN"].live[t["key"]]["price"] = t["stop"] - 1
    world.cycle("2027-02-01T09:31:00+05:30")
    assert world.trades(id=t["id"])[0]["closed_at"]


def test_settings_are_validated():
    s = ScannerSettings()
    assert not s.SWING.trade and not s.SWING_US.trade
    for bad in ({"OPTIONS": {"risk_per_trade": 6_000}}, {"daily_loss_limit": 20_000}, {"max_drawdown": 20_000}, {"surprise": 1}):
        with pytest.raises(ValueError):
            s.patched(bad)
    assert s.patched({"INTRADAY": {"trade": False}}).INTRADAY.max_positions == 2


def test_routes_and_the_kill_switch(world, monkeypatch):
    monkeypatch.setattr(api, "_scanner", world.scanner)
    monkeypatch.setattr(main.stocks_api, "emergency_halt", lambda: (_ for _ in ()).throw(RuntimeError("stock desk down")))
    t = bought(world)[0]
    client = TestClient(main.app, raise_server_exceptions=False)
    view = client.get("/api/scanner/overview").json()
    assert view["mode"] == "PAPER" and len(view["open"]) == 5 and len(view["styles"]) == 6
    assert client.patch("/api/scanner/settings", json={"capital": 1}).status_code == 422
    assert client.post(f"/api/scanner/trades/{t['id']}/close", json={}).status_code == 200
    assert client.post("/api/scanner/trades/nope/close", json={}).status_code == 409
    client.post("/api/kill-switch")  # one desk failing must not save the other from the kill switch
    assert world.scanner.halted and client.post("/api/scanner/switch", json={"on": True}).status_code == 409
    paths = [r.path for r in api.router.routes]
    assert not any("order" in p or "live" in p for p in paths)


def test_the_scanner_cannot_reach_a_broker():
    import pathlib
    for f in pathlib.Path(api.__file__).parent.glob("*.py"):
        text = f.read_text()
        assert ".post(" not in text.replace("@router.post(", "") and "broker import" not in text and "/order/" not in text


def test_a_monthly_stop_stays_put_while_other_stops_trail(world):
    t = bought(world)[0]
    s, key = world.scanner, t["key"]
    world.feeds["IN"].live[key]["price"] = t["entry"] * 1.2
    world.cycle("2027-02-01T11:00:00+05:30")
    after = world.trades(id=t["id"])[0]
    assert after["stop"] == t["stop"] and after["high"] == pytest.approx(t["entry"] * 1.2)
    s.store.run("UPDATE paper_trades SET style='SWING' WHERE id=?", t["id"])
    world.feeds["IN"].live[key]["price"] = t["entry"] * 1.25
    world.cycle("2027-02-01T11:01:00+05:30")
    assert world.trades(id=t["id"])[0]["stop"] > t["stop"]
    for style, trails in (("MONTHLY", False), ("SWING", True)):  # skipped trades are followed in the same way
        bars = series(NEXT)
        stop, _, _ = s._rules(style, "MOMENTUM" if style == "MONTHLY" else "BREAKOUT").after_close(bars, 1.0, 1.25, bars[-2].day)
        assert (stop > 1.0) == trails
