"""The six strategies side by side: their rules, how they are ranked, the evening's plans, and the offline learner."""
import json
import random
from datetime import date, timedelta

import pytest

from app.stocks import selector, tryouts
from app.stocks.selector import Month
from app.stocks.strategies import STRATEGIES, Bar, find_entry, rsi2, should_exit
from scripts import news_history, session_replay
from scripts.learner import NEWS, Learner, news_inputs
from tests.test_auto_strategy import auto, own_record  # noqa: F401
from tests.test_stocks_desk import trend, world  # noqa: F401

DAY = date(2027, 1, 4)


def bars(closes, swing=1.0, volume=1e6):
    n = len(closes)
    return [Bar(DAY - timedelta(days=n - 1 - i), c, c + swing, c - swing, c, volume) for i, c in enumerate(closes)]


def rising(n=260, step=0.3, wave=0.8):
    return [100 + step * i + (wave if i % 2 else -wave) for i in range(n)]


def entry(name, x):
    return find_entry(x, STRATEGIES[name])


# ── the new strategies ──────────────────────────────────────────────────────
def test_steady_prefers_the_calmer_stock_and_skips_one_that_barely_moves():
    calm, wild = entry("STEADY", bars(rising(wave=0.2))), entry("STEADY", bars(rising(wave=3)))
    assert calm.score > wild.score and calm.stop_distance == pytest.approx(4 * calm.atr)
    assert entry("STEADY", bars(rising(step=0.02, wave=0.01))) is None


def test_pullback_buys_a_dip_and_leaves_on_the_bounce_or_after_ten_sessions():
    dip = bars([*rising(), 176, 173, 170])
    s = STRATEGIES["PULLBACK"]
    assert rsi2(dip) < 10 and entry("PULLBACK", dip) and entry("PULLBACK", bars(rising())) is None
    assert should_exit(dip, s, dip[-9].day) is None
    assert should_exit(dip, s, dip[-10].day) == "Held for 10 sessions"
    assert "5-day" in should_exit(bars([*rising(), 176, 173, 170, 178]), s, DAY)


def test_squeeze_needs_quiet_days_before_the_breakout():
    quiet = [*bars(rising())[:-31], *bars([180.0] * 30, swing=0.3)]
    out = quiet[-1]._replace(day=DAY + timedelta(days=1), open=180, high=184, low=180, close=183)
    assert entry("SQUEEZE", [*quiet, out]) and entry("SQUEEZE", quiet) is None
    loud = [*bars(rising())[:-31], *bars([180.0] * 30, swing=2.5)]
    assert entry("SQUEEZE", [*loud, out]) is None
    assert entry("SQUEEZE", [b._replace(high=b.close, low=b.close) for b in bars([100.0] * 230)]) is None  # never moved


def test_surge_needs_a_big_move_on_heavy_volume_that_holds():
    x = bars(rising())
    last = x[-1]
    jump = last._replace(day=DAY + timedelta(days=1), open=last.close + 2, low=last.close + 1, high=last.close + 13,
                         close=last.close + 12, volume=4e6)
    assert entry("SURGE", [*x, jump])
    assert entry("SURGE", [*x, jump._replace(volume=2e6)]) is None
    assert entry("SURGE", [*x, jump._replace(high=last.close + 40)]) is None  # gave most of it back


def test_only_strategies_with_a_time_limit_look_at_the_buying_day():
    x = bars(rising())
    held = {n for n, s in STRATEGIES.items() if "Held" in (should_exit(x, s, x[-100].day) or "")}
    assert held == {n for n, s in STRATEGIES.items() if s.hold_days} - {"PULLBACK"}  # it left on the bounce first


# ── ranking ─────────────────────────────────────────────────────────────────
def verdict(name, chance, fall, good=True, t=2.0):
    return selector.Verdict(name, good, 36, 50, 0.5, 0.18, t, "", chance, 0.1, -0.05, fall)


def test_the_best_mix_of_chance_and_risk_comes_first_and_only_among_those_that_beat_cash():
    a, b, c = verdict("A", 0.5, 0.2), verdict("B", 0.6, 0.1), verdict("C", 0.4, 0.3, t=9)
    assert selector.rank([a, b, c]) == ["B", "A", "C"]
    assert selector.rank([a, verdict("D", 0.99, 0.0, good=False)]) == ["A"]
    assert selector.rank([verdict("E", 0.6, 0.3, t=3), verdict("F", 0.5, 0.2, t=4)]) == ["F", "E"]  # a tie: the larger lead


def test_more_strategies_need_a_larger_lead_so_luck_stays_as_rare():
    assert selector.lead_needed(1) == selector.lead_needed(2) == pytest.approx(1.0)
    assert selector.lead_needed(6) == pytest.approx(1.59, abs=0.005)
    rng, lucky = random.Random(7), {2: 0, 6: 0}
    for n in lucky:
        for _ in range(20_000):
            lucky[n] += any(rng.gauss(0, 1) >= selector.lead_needed(n) for _ in range(n))
    assert lucky[2] == pytest.approx(lucky[6], rel=0.06)


def test_a_verdict_counts_wins_losses_and_the_worst_fall():
    months = selector.months_before("2027-02", 36)
    rec = {m: Month(0.02, 2, 1, 0.10, -0.04) for m in months}
    rec[months[10]] = Month(-0.05, 1, 0, 0.0, -0.04)
    rec[months[11]] = Month(-0.03, 0)
    v = selector.judge("IN", "MOMENTUM", rec, "2027-02")
    assert v.trades == 69 and v.chance == pytest.approx(34 / 69) and v.fall == pytest.approx(0.08)
    assert v.average_win == pytest.approx(0.10) and v.average_loss == pytest.approx(-0.04)


# ── the evening's plans ─────────────────────────────────────────────────────
def months(rate, wins):
    return {m: Month(rate + (0.01 if i % 2 else -0.01), 2, wins, wins * 0.1, (wins - 2) * 0.05)
            for i, m in enumerate(selector.months_before("2027-01", 36))}


def scan(world):  # noqa: F811
    return json.loads(world.desk.store.one("SELECT result FROM scans WHERE market='IN' ORDER BY session_day DESC LIMIT 1")["result"])


def test_every_strategy_shows_its_plan_and_only_a_qualified_one_trades(world):  # noqa: F811
    auto(world, {**{s: months(-0.01, 1) for s in STRATEGIES}, "MOMENTUM": months(0.03, 1)})
    world.desk.cycle("IN")
    plans = {p["strategy"]: p for p in scan(world)["plans"]}
    assert set(plans) == set(STRATEGIES) and [s for s, p in plans.items() if p["used"]] == ["MOMENTUM"]
    best = plans["MOMENTUM"]
    assert best["symbol"] and best["chance"] == 0.5 and best["risk"] > best["cost"] > 0 and best["stop"] < best["price"]
    assert best["expected"] == pytest.approx(best["value"] * (0.5 * 0.1 - 0.5 * 0.05), abs=0.01)
    assert plans["SURGE"]["symbol"] is None
    assert {o["strategy"] for o in world.orders()} == {"MOMENTUM"}


def test_when_the_best_strategy_has_no_trade_the_next_one_is_used(world):  # noqa: F811
    auto(world, {**{s: months(-0.01, 1) for s in STRATEGIES}, "SURGE": months(0.04, 2), "MOMENTUM": months(0.03, 1)})
    world.desk.cycle("IN")
    assert world.desk.choice("IN", "2027-01")["order"] == ["SURGE", "MOMENTUM"]
    assert {o["strategy"] for o in world.orders()} == {"MOMENTUM"}


def test_plans_are_shown_but_nothing_trades_when_the_choice_is_cash(world):  # noqa: F811
    auto(world, {s: months(-0.01, 1) for s in STRATEGIES})
    world.desk.cycle("IN")
    assert not world.orders() and any(p["symbol"] for p in scan(world)["plans"])
    assert not any(p["used"] for p in scan(world)["plans"])


def test_saved_state_from_the_two_strategy_version_starts_again(world):  # noqa: F811
    world.desk.store.put("tryout:IN:MOMENTUM", {"day": "2026-12-31", "held": {"X": {}}, "pending": [], "months": {}})
    world.desk.store.put("choice:IN", {"month": "2027-01", "strategy": "MOMENTUM", "verdicts": [{"strategy": "MOMENTUM"}]})
    assert world.desk._tryout("IN", "MOMENTUM").s["day"] is None
    assert len(world.desk.choice("IN", "2027-01")["verdicts"]) == len(STRATEGIES)
    assert tryouts.Tryout("IN", "SURGE").s["version"] == tryouts.VERSION


# ── learning from past sessions ─────────────────────────────────────────────
def test_the_learner_finds_a_real_pattern_and_nothing_in_noise():
    rng = random.Random(3)
    useful, noise = Learner(), Learner()
    for _ in range(3000):
        x = [1.0, rng.gauss(0, 1), rng.gauss(0, 1)]
        useful.update(x, 0.5 * x[1] + rng.gauss(0, 1))
        noise.update(x, rng.gauss(0, 1))
    assert useful.predict([1, 1, 0])[0] == pytest.approx(0.5, abs=0.1) and useful.predict([1, 2, 0])[1] > 0.7
    assert abs(noise.predict([1, 1, 1])[0]) < 0.1
    assert Learner(json.loads(json.dumps(useful.s))).predict([1, 1, 1]) == useful.predict([1, 1, 1])


def test_news_is_compared_with_the_year_before_and_missing_news_is_neutral():
    names = [n.format(m="IN") for n in NEWS]
    year = [{n: float(i % 2) for n in names} for i in range(100)]
    assert news_inputs("IN", {n: 1.0 for n in names}, year) == [1.0] * len(names)
    assert news_inputs("IN", None, year) == news_inputs("IN", year[0], year[:10]) == [0.0] * len(names)


def test_each_article_counts_once_and_topics_come_from_its_address():
    def row(url, tone, quad="1", place="IN"):
        x = [""] * 58
        x[news_history.QUAD], x[news_history.TONE], x[news_history.PLACE], x[news_history.ADDRESS] = quad, str(tone), place, url
        return "\t".join(x) + "\n"
    lines = [row(f"https://market.example/{i}/local-sport", 1, place="US") for i in range(999)]
    lines += [row("https://a.example/oil-prices-crash-as-markets-tumble", -5, "4")] * 2
    out = news_history.measure(lines)
    assert out["articles"] == 1000 and out["oil"] == out["fear"] == out["business"] == 0.001
    assert out["tone_IN"] == out["business_tone_IN"] == -5 and out["conflict_IN"] == 1 and out["tone_US"] == 1
    assert news_history.measure(lines[:10]) is None


def test_the_replay_never_uses_a_result_or_news_from_later():
    first = date(2020, 1, 1)
    days = [first + timedelta(days=i) for i in range(500)]
    names = [n.format(m="IN") for n in NEWS]
    rng = random.Random(5)

    def run(change_after=None):
        rng.seed(5)
        found, news = [], {}
        for i, d in enumerate(days):
            late = change_after is not None and d > change_after
            news[d.isoformat()] = {n: rng.random() + 50 * late for n in names}
            for place in range(3):
                x, noise = [rng.gauss(0, 1) for _ in range(8)], rng.gauss(0, 1)
                closed = d + timedelta(days=5)
                late = change_after is not None and closed > change_after
                found.append(session_replay.Trade(d, "MOMENTUM", f"S{place}", place, x, 9.0 if late else x[0] + noise, closed))
        return session_replay.replay("IN", days, found, news)

    (_, a, booked_a), (_, b, booked_b) = run(), run(days[400])
    same = lambda rows, end: [(t.day, t.symbol, g) for t, g in rows if t.day <= end]  # noqa: E731
    assert same(a, days[400]) == same(b, days[400]) and same(a, days[420]) != same(b, days[420])
    assert [(d, t and t.symbol) for d, t, _ in booked_a][:401] == [(d, t and t.symbol) for d, t, _ in booked_b][:401]
    picks = [t.result for d, t, _ in booked_a if t and d > days[200]]
    assert len(picks) > 100 and sum(picks) / len(picks) > 0.5  # it learned the pattern
