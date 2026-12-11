"""The order audit must not repeat the census's mistake: a confident
verdict from inputs that cannot support one."""
from paper.order_audit import (PAPER_URL, bracket_rows, format_audit,
                               leg_fate, verdict)


def bracket(symbol, filled, stop, target, tif="day"):
    """stop/target: (field, timestamp) or None for a leg still working."""
    def leg(kind, fate):
        row = {"type": kind, "side": "sell", "time_in_force": tif,
               "status": "held"}
        if fate:
            row[fate[0]] = fate[1]
        return row
    return {"symbol": symbol, "side": "buy", "order_class": "bracket",
            "time_in_force": tif, "filled_at": filled,
            "legs": [leg("limit", target), leg("stop", stop)]}


DEAD = bracket("BAC", "2026-09-04T13:30:01Z",
               ("expired_at", "2026-09-04T20:05:00Z"),
               ("expired_at", "2026-09-04T20:05:00Z"))
STOPPED = bracket("AAPL", "2026-10-01T13:30:01Z",
                  ("filled_at", "2026-10-01T15:02:00Z"),
                  ("canceled_at", "2026-10-01T15:02:00Z"))
LIVE = bracket("KO", "2026-12-14T14:30:01Z", None, None, tif="gtc")


def test_endpoint_is_the_paper_one():
    assert PAPER_URL == "https://paper-api.alpaca.markets"


def test_leg_fate():
    assert leg_fate({"expired_at": "2026-09-04T20:05:00Z"}) == \
        ("expired", "2026-09-04")
    assert leg_fate({"filled_at": "2026-10-01T15:02:00Z"}) == \
        ("filled", "2026-10-01")
    assert leg_fate({"status": "held"}) == ("held", None)


def test_unfilled_entries_and_simple_orders_are_not_bracket_rows():
    never = dict(DEAD, filled_at=None)
    simple = {"symbol": "X", "side": "buy", "order_class": "",
              "filled_at": "2026-09-04T13:30:00Z"}
    assert bracket_rows([never, simple]) == []
    assert len(bracket_rows([DEAD, STOPPED])) == 2


def test_no_brackets_is_no_verdict_not_a_clean_bill():
    head, detail = verdict([])
    assert head.startswith("NO VERDICT")
    assert "not evidence the stops worked" in detail


def test_brackets_without_legs_is_no_verdict():
    bare = dict(DEAD, legs=[])
    head, _ = verdict(bracket_rows([bare]))
    assert head.startswith("NO VERDICT")


def test_legs_dead_on_the_entry_day_confirms():
    rows = bracket_rows([DEAD, dict(DEAD, symbol="JPM"), STOPPED])
    head, detail = verdict(rows)
    assert head.startswith("CONFIRMED")
    assert "2 of 3 stop legs ended unfilled on the SAME day" in head
    assert "1 filled (a real stop-out)" in detail


def test_a_stop_cancelled_days_later_does_not_count_as_dead_on_day_one():
    """A leg cancelled by the 15-day time exit lived the whole hold."""
    lived = bracket("KO", "2026-12-14T14:30:01Z",
                    ("canceled_at", "2027-01-06T21:40:00Z"),
                    ("canceled_at", "2027-01-06T21:40:00Z"), tif="gtc")
    head, detail = verdict(bracket_rows([lived, LIVE]))
    assert head.startswith("NOT CONFIRMED")
    assert "1 ended unfilled on a later day" in detail


def test_report_prints_counts_and_no_identifiers():
    orders = [dict(DEAD, id="abc-123", client_order_id="zzz"), STOPPED]
    text = format_audit(orders, "2026-12-11")
    assert "filled stock bracket entries: 2" in text
    assert "time-in-force sent: {'day': 2}" in text
    assert "BAC" in text and "expired 2026-09-04" in text
    assert "abc-123" not in text and "zzz" not in text
