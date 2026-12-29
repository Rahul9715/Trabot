"""A bonus issue in real-money mode, with the pretend broker."""
from datetime import date

import pytest

from tests.test_live_orders import w  # noqa: F401
from tests.test_stocks_desk import at, trend


@pytest.mark.parametrize("bonus", [True, False])
def test_a_bonus_issue_sends_no_real_sale_but_a_crash_does(w, bonus):  # noqa: F811
    data = w.data["IN"]
    if not hasattr(data, "previous"):
        pytest.skip("Needs pull request 10, which reads the exchange's own previous close")
    w.held()
    for symbol, step in (("AAA", 0.3), ("BBB", 0.2)):
        data.bars[symbol] = trend(date(2027, 1, 5), step=step)
    w.go("2027-01-05T17:00:00+05:30")
    close = w.position()["last_close"]
    data.prices["AAA"] = w.upstox.price = round(close * 0.75, 2)      # a 1:3 bonus, or a crash of the same size
    data.previous["AAA"] = data.prices["AAA"] if bonus else close
    w.now = at("2027-01-06T10:59:00+05:30")
    w.relogin()                                                       # the login ends every night
    w.go("2027-01-06T11:00:00+05:30")
    w.go("2027-01-06T11:00:45+05:30")
    assert [o["transaction_type"] for o in w.upstox.sent] == (["BUY"] if bonus else ["BUY", "SELL"])
