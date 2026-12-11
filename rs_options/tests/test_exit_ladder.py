"""Option exits must not hang on an unreachable price (2026-12-11).

The cycle sent each exit as a limit at the closing mid and, when it did
not fill, sent the same mid again the next session — through expiry.
An exit due because a trade went wrong is exactly when the next open is
lower than the close, so the mid kept missing. Now each unfilled
session steps the limit toward the bid. Still a limit, never market.
"""
import pandas as pd
import pytest

from paper import daily
from paper.daily import EXIT_LADDER, LAST_SESSIONS_DTE, exit_limit

Q = {"bid": 2.00, "ask": 2.40}              # mid 2.20, half-spread 0.20


@pytest.mark.parametrize("attempt,expected", [
    (1, 2.20),          # the doctrine's mid, as before
    (2, 2.10),          # halfway to the bid
    (3, 2.00),          # at the bid
    (7, 2.00),          # never below the bid
    (0, 2.20),          # a missing counter is a first attempt
])
def test_ladder_steps_from_mid_to_bid(attempt, expected):
    assert exit_limit(Q, attempt, dte=30) == pytest.approx(expected)


@pytest.mark.parametrize("dte", [LAST_SESSIONS_DTE, 1, 0])
def test_last_sessions_go_straight_to_the_bid(dte):
    assert exit_limit(Q, 1, dte=dte) == pytest.approx(2.00)


def test_three_days_left_still_starts_at_the_mid():
    assert exit_limit(Q, 1, dte=LAST_SESSIONS_DTE + 1) == pytest.approx(2.20)


@pytest.mark.parametrize("quote", [{}, {"bid": 0, "ask": 0.05},
                                   {"bid": 2.5, "ask": 2.4},
                                   {"bid": None, "ask": 2.4}])
def test_no_tradable_quote_means_no_order(quote):
    """Never a market order: no bid, crossed or missing -> retry later."""
    assert exit_limit(quote, 3, dte=1) is None


def test_ladder_is_frozen():
    assert EXIT_LADDER == (0.0, 0.5, 1.0) and LAST_SESSIONS_DTE == 2


# ── across sessions, through the real cycle ───────────────────────────
SYM = "KO270115C00100000"


class Broker:
    def __init__(self, bid=2.0, ask=2.4):
        self.q = {"bid": bid, "ask": ask}
        self.sold = []

    def account(self):
        return {"equity": "100000", "cash": "100000"}

    def option_positions(self):
        return {SYM: {"qty": "2", "unrealized_pl": "-50"}}

    def quotes(self, underlying):
        return {SYM: dict(self.q)}

    def sell_to_close(self, symbol, qty, limit_price):
        self.sold.append(round(limit_price, 4))
        return {"id": f"s{len(self.sold)}"}


def book(expiry="2027-01-15"):
    return {"open": {}, "closed": [], "options": {SYM: dict(
        ticker="KO", qty=2, entry_price=3.0, expiry=expiry, strike=100.0,
        entry_date="2026-11-16", invalidation_price=95.67,
        entry_underlying=99.6, basis="delta", delta=0.55, spread_pct=0.05)}}


def below(day):
    return {"KO": pd.DataFrame({"trade_date": [day], "close": [95.0]})}


def test_an_unfilled_exit_walks_to_the_bid_over_three_sessions():
    ledger = book()
    broker = Broker()
    for day in ("2026-12-14", "2026-12-15", "2026-12-16", "2026-12-17"):
        daily.run_option_cycle(broker, [], below(day), day, ledger)
    assert broker.sold == [2.20, 2.10, 2.00, 2.00]
    assert ledger["options"][SYM]["sell_pending"]["attempt"] == 4


def test_a_second_run_in_the_same_session_does_not_step_the_price():
    ledger = book()
    broker = Broker()
    daily.run_option_cycle(broker, [], below("2026-12-14"), "2026-12-14", ledger)
    daily.run_option_cycle(broker, [], below("2026-12-14"), "2026-12-14", ledger)
    assert broker.sold == [2.20]
    assert ledger["options"][SYM]["sell_pending"]["attempt"] == 1


def test_expiry_week_exit_goes_at_the_bid():
    """DTE floor fires at 5 days; in the last two the bid is the price."""
    ledger = book(expiry="2026-12-16")
    broker = Broker()
    daily.run_option_cycle(broker, [], below("2026-12-14"), "2026-12-14", ledger)
    assert broker.sold == [2.00]


def test_note_says_which_step_the_price_is_on():
    ledger = book()
    broker = Broker()
    _, _, n1 = daily.run_option_cycle(broker, [], below("2026-12-14"),
                                      "2026-12-14", ledger)
    _, _, n2 = daily.run_option_cycle(broker, [], below("2026-12-15"),
                                      "2026-12-15", ledger)
    assert any("(at the mid)" in n for n in n1)
    assert any("attempt 2, stepped toward the bid" in n for n in n2)
