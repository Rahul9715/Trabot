"""Known problems in the stock desk. Each test says what should happen; delete its mark when it is fixed."""
import pytest

from tests.test_live_orders import w  # noqa: F401
from tests.test_stocks_desk import world  # noqa: F401


@pytest.mark.xfail(reason="Only a move over 30% pauses, so a 1:3 bonus looks like a crash", strict=False)
def test_a_bonus_issue_does_not_sell_the_paper_position(world):  # noqa: F811
    bought = world.buy()
    world.data["IN"].prices["AAA"] = bought["last_close"] * 0.75
    world.go("2027-01-05T11:00:00+05:30")
    assert world.position() is not None


@pytest.mark.xfail(reason="Only a move over 30% pauses, so a 1:3 bonus sends a real sale", strict=False)
def test_a_bonus_issue_does_not_send_a_real_sale(w):  # noqa: F811
    bought = w.held()
    w.data["IN"].prices["AAA"] = w.upstox.price = round(bought["last_close"] * 0.75, 2)
    w.go("2027-01-05T11:00:00+05:30")
    assert [o["transaction_type"] for o in w.upstox.sent] == ["BUY"]


@pytest.mark.xfail(reason="Nothing clears the alert when the next cycle works", strict=False)
def test_a_passing_error_clears_when_the_next_cycle_works(world, monkeypatch):  # noqa: F811
    real, calls = world.desk._fund, []

    def fail_once(*args, **kwargs):
        calls.append(1)
        if len(calls) == 1:
            raise RuntimeError("database is locked")
        return real(*args, **kwargs)
    monkeypatch.setattr(world.desk, "_fund", fail_once)
    world.go("2027-01-05T11:00:00+05:30")
    world.go("2027-01-05T11:01:00+05:30")
    assert len(calls) > 1 and world.desk.store.all("SELECT code FROM alerts WHERE market='IN'") == []
