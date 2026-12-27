"""A trade from fill to review: entries, stops, management, exits, the
post-session debrief, backfilled trades and replay practice.

The standard short risks 19 ticks (4.75 points, $23.75 a contract). With a
$50 cap that is 2 contracts and $47.50 at risk; +1R is 6999.00 and the target,
the near edge of S1, is 6980.00 (1:5).
"""

import pytest

from .conftest import LONG, SHORT, check_cmd

UNAPPROVED_SHORT = "enter --unapproved --direction short --fill 7003.75 --contracts 1 --stop 7008.50"


# --- entries -----------------------------------------------------------------------


def test_an_approved_entry_is_logged_with_its_plan(ready):
    checked, entered = ready.take("10:14")
    record = entered.record
    assert record["approved"] is True and record["check_id"] == checked.record["id"]
    assert (record["fill"], record["planned"], record["stop"], record["target"]) == (
        "7003.75", "7003.75", "7008.50", "6980.00")
    assert record["contracts"] == 2 and record["flags"] == [] and record["fill_notes"] == []
    lines = entered.text.splitlines()
    assert lines[0] == f"LOGGED: {record['trade_id']} SHORT 2 MES from 7003.75, stop 7008.50, target 6980.00"
    assert lines[1] == "Risk at this fill: $47.50 (limit $50.00)"
    assert lines[2] == "+1R at 6999.00: move the stop to entry there."
    assert lines[3] == "Is the hard stop resting in the market? Confirm it now."
    assert lines[4].startswith("Day: 1 of 2 trades")


def test_an_entry_needs_an_approval_or_an_admission(ready):
    assert "--check ID, or --unapproved" in ready.run("enter --fill 7003.75", code=2).text
    assert "not both" in ready.run("enter --check C-1 --unapproved --fill 7003.75", code=2).text
    assert "needs --direction" in ready.run("enter --unapproved --fill 7003.75", code=2).text
    assert "no check" in ready.run("enter --check C-000000 --fill 7003.75", code=2).text


def test_a_no_trade_check_cannot_be_entered(ready):
    refused = ready.check(c3="fail")
    answer = ready.run(f"enter --check {refused.record['id']} --fill 7003.75", code=2)
    assert "was NO TRADE" in answer.text and "--unapproved" in answer.text


def test_one_check_approves_one_entry(ready):
    checked, _ = ready.take("10:14")
    again = ready.run(f"enter --check {checked.record['id']} --fill 7003.75", code=2)
    assert "already has an entry" in again.text


def test_a_check_approves_only_its_own_session_and_only_afterwards(ready):
    checked = ready.check()
    tomorrow = ready.at("10:14", day="2026-12-22").run(f"enter --check {checked.record['id']} --fill 7003.75", code=2)
    assert "belongs to another session" in tomorrow.text
    earlier = ready.at("11:00", day="2026-12-21").run(
        f'enter --check {checked.record["id"]} --fill 7003.75 --backfill --at "2026-12-21 10:00"', code=2)
    assert "was made after this entry time" in earlier.text


def test_a_fill_that_makes_no_sense_is_refused(ready):
    checked = ready.check()
    wrong_side = ready.run(f"enter --check {checked.record['id']} --fill 7009", code=2)
    assert "the stop must be above the fill" in wrong_side.text
    assert "1 or more" in ready.run(f"enter --check {checked.record['id']} --fill 7003.75 --contracts 0", code=2).text
    assert "tick" in ready.run(f"enter --check {checked.record['id']} --fill 7003.80", code=2).text


@pytest.mark.parametrize("fill, risk, flags", [
    ("7004.25", "$42.50", ["entry_before_break"]),  # above the trigger candle's low: it had not broken
    ("7004.00", "$45.00", []),                    # at the low itself: one tick of slippage in the trade's favour
    ("7003.50", "$50.00", []),                    # the worst acceptable fill: exactly the cap
    ("7003.25", "$52.50", ["over_risk_cap"]),     # slipped past it
])
def test_a_fill_past_the_worst_acceptable_fill_is_a_violation(ready, fill, risk, flags):
    # The check names the worst fill that still fits the plan. Past it the
    # trade risks more than the cap, whatever the cause: slippage included.
    _, entered = ready.take("10:14", fill=fill)
    assert f"Risk at this fill: {risk} (limit $50.00)" in entered.text
    assert entered.record["flags"] == flags and entered.record["fill_notes"] == []
    assert ("RULE VIOLATIONS RECORDED: " + ", ".join(flags) in entered.text) == bool(flags)


def test_a_fill_far_past_the_worst_fill_is_a_violation_not_a_note(ready):
    _, entered = ready.take("10:14", fill="6995.00")  # $135.00 at risk against $50.00
    assert entered.record["flags"] == ["below_min_rr_at_fill", "over_risk_cap"]
    trade_id = entered.record["trade_id"]
    ready.at("10:20").run("exit --price 7008.50 --reason stop")
    assert "over_risk_cap" in ready.at("11:45").run("debrief").text
    assert trade_id in ready.run("debrief").text


def test_taking_more_contracts_than_approved_is_a_violation(ready):
    checked = ready.check()
    entered = ready.run(f"enter --check {checked.record['id']} --fill 7003.75 --contracts 3")
    assert entered.record["flags"] == ["over_risk_cap", "size_exceeds_approval"]
    assert "RULE VIOLATIONS RECORDED: over_risk_cap, size_exceeds_approval" in entered.text
    assert "Risk at this fill: $71.25 (limit $50.00)" in entered.text


def test_taking_fewer_contracts_than_approved_is_fine(ready):
    checked = ready.check()
    entered = ready.run(f"enter --check {checked.record['id']} --fill 7003.75 --contracts 1")
    assert entered.record["flags"] == [] and "Risk at this fill: $23.75" in entered.text


@pytest.mark.parametrize("minutes_later, stale", [("10:24", False), ("10:25", True)])
def test_a_fill_long_after_its_check_is_noted(ready, minutes_later, stale):
    checked = ready.check()
    entered = ready.at(minutes_later).run(f"enter --check {checked.record['id']} --fill 7003.75")
    assert ("stale_check" in entered.record["fill_notes"]) is stale


def test_a_fill_after_the_close_is_a_violation_even_with_a_valid_check(ready):
    checked = ready.at("11:29").check()
    assert checked.record["verdict"] == "TRADE"
    entered = ready.at("11:31").run(f"enter --check {checked.record['id']} --fill 7003.75")
    assert entered.record["flags"] == ["outside_window"]


def test_a_fill_that_no_longer_offers_one_to_three_is_a_violation(ready):
    entered = ready.run(UNAPPROVED_SHORT + " --target 6995")
    assert entered.record["flags"] == ["below_min_rr_at_fill", "unapproved"]


# --- trades taken without approval ----------------------------------------------------


def test_an_unapproved_trade_is_logged_as_one(ready):
    entered = ready.run(UNAPPROVED_SHORT)
    assert entered.text.startswith("UNAPPROVED TRADE LOGGED: ")
    assert entered.record["approved"] is False and entered.record["flags"] == ["unapproved"]
    assert "RULE VIOLATIONS RECORDED: unapproved" in entered.text
    assert "Day: 1 of 2 trades" in entered.text  # it counts against the day like any other


def test_a_trade_with_no_stop_says_so_until_one_is_logged(ready):
    entered = ready.run("enter --unapproved --direction long --fill 6985.25 --contracts 1")
    assert entered.record["flags"] == ["no_stop", "unapproved"] and entered.record["stop"] is None
    assert "NO STOP RECORDED. Place a hard stop now and log it: stop --price PRICE" in entered.text
    managed = ready.run("manage --price 6986").text
    assert "0.75 pts in profit" in managed and "NO STOP RECORDED. Place a hard stop now." in managed

    assert ready.run("stop --price 6980.50").text.startswith(f"{entered.record['trade_id']} stop none -> 6980.50")
    assert "No stop was recorded at entry, so R cannot be measured" in ready.run("manage --price 6986").text
    closed = ready.at("10:40").run("exit --price 6990.25 --reason manual").text
    assert "CLOSED: WIN +0.50R, $25.00 before fees" in closed  # measured against the $50 cap
    assert "Violations on this trade: no_stop, unapproved" in closed


def test_with_no_stop_and_no_cap_the_result_cannot_be_measured_in_r(desk):
    desk.at("10:14").run("enter --unapproved --direction long --fill 6985.25 --contracts 1")
    closed = desk.at("10:40").run("exit --price 6990.25 --reason manual").text
    assert "CLOSED: WIN R not measurable (no stop was recorded), $25.00 before fees" in closed
    stats = desk.run("stats").text
    assert "Trades 0 closed (0 win, 0 scratch, 0 loss), 1 with no risk recorded" in stats
    assert "Recorded violations: no_stop x1, unapproved x1" in stats


def test_every_standing_block_an_unapproved_entry_went_through_is_recorded(ready):
    ready.take("10:14")
    second = ready.at("10:16").run(UNAPPROVED_SHORT + " --instrument ES")
    assert second.record["flags"] == ["instrument_locked", "over_risk_cap", "position_already_open", "unapproved"]
    ready.at("10:20").run("exit --price 7008.50 --reason stop --trade " + second.record["trade_id"])
    third = ready.at("10:25").run(UNAPPROVED_SHORT)
    assert third.record["flags"] == ["day_locked", "position_already_open", "unapproved"]
    late = ready.at("12:05").run(UNAPPROVED_SHORT)
    assert "outside_window" in late.record["flags"]


# --- stops ---------------------------------------------------------------------------


def test_a_stop_may_tighten(ready):
    _, entered = ready.take("10:14")
    moved = ready.at("10:16").run("stop --price 7006 --reason \"lower high\"")
    assert moved.text == f"{entered.record['trade_id']} stop 7008.50 -> 7006.00"
    assert moved.record["widened"] is False and moved.record["from"] == "7008.50"


def test_a_stop_moved_away_is_a_violation_that_a_review_cannot_erase(ready):
    ready.take("10:14")
    moved = ready.at("10:16").run("stop --price 7010")
    assert moved.record["widened"] is True
    assert "RULE VIOLATION RECORDED: the stop was moved away from the entry. A stop only ever tightens." in moved.text
    closed = ready.at("10:30").run("exit --price 7010 --reason stop").text
    assert "Violations on this trade: stop_widened" in closed
    reviewed = ready.at("11:45").run('review --grade A --adherence Y --note "leave the stop alone"').text
    assert "Rule adherence: N" in reviewed
    assert "Adherence is recorded as N: the journal holds violations for this trade (stop_widened)." in reviewed


def test_a_long_stop_widens_downwards(ready):
    ready.take("10:14", LONG)
    assert ready.run("stop --price 6983").record["widened"] is False
    assert ready.run("stop --price 6979").record["widened"] is True


def test_a_stop_move_logged_late_cannot_hide_a_widened_stop(ready):
    ready.take("10:14")
    ready.at("10:30").run("stop --price 7005")  # tightened, logged on time
    late = ready.at("10:35").run('stop --price 7010 --backfill --at "2026-12-21 10:20"')
    assert late.text.splitlines()[0].endswith("stop 7008.50 -> 7010.00")  # measured against the stop at 10:20
    assert late.record["widened"] is True and late.record["backfilled"] is True
    assert "stop 7005.00" in ready.run("status").text  # the stop in force is still the latest one
    assert "Violations on this trade: stop_widened" in ready.at("10:40").run("exit --price 7005 --reason trail").text


def test_a_stop_move_cannot_precede_its_entry(ready):
    ready.take("10:14")
    early = ready.at("10:30").run('stop --price 7006 --backfill --at "2026-12-21 10:00"', code=2)
    assert "cannot be earlier than its entry" in early.text


def test_stop_at_entry_and_beyond(ready):
    ready.take("10:14")
    assert "The stop is at the entry: the trade can no longer lose more than costs." in ready.run(
        "stop --price 7003.75 --reason breakeven").text
    assert "Locked in +1.47R." in ready.run("stop --price 6996.75 --reason trail").text


# --- managing an open trade -------------------------------------------------------------


def test_the_break_even_rule(ready):
    ready.take("10:14")
    before = ready.at("10:16").run("manage --price 7001").text.splitlines()
    assert before[0].endswith("now 7001.00 = +0.58R")
    assert before[1] == "Stop stays at 7008.50 until +1R (6999.00). Do not move it early and never move it away."
    assert before[2] == "Target 6980.00 is 21.00 pts away (+5.00R if reached)."

    at_one_r = ready.at("10:18").run("manage --price 6999").text.splitlines()
    assert at_one_r[0].endswith("now 6999.00 = +1.00R")
    assert at_one_r[1] == "MOVE THE STOP TO ENTRY (7003.75) NOW. +1R has been reached."

    ready.run("stop --price 7003.75 --reason breakeven")
    after = ready.run("manage --price 6999").text
    assert "Stop 7003.75 is at breakeven or better (+0.00R locked)." in after and "MOVE THE STOP" not in after


def test_the_parabolic_rule_trails_behind_candle_structure(ready):
    ready.take("10:14")
    ready.at("10:18").run("stop --price 7003.75 --reason breakeven")
    hint = ready.at("10:22").run("manage --price 6994.25").text
    assert "now 6994.25 = +2.00R" in hint
    assert "Parabolic rule" in hint and "manage --price PRICE --behind CANDLE_HIGH" in hint

    trail = ready.run("manage --price 6994.25 --behind 6996.50").text.splitlines()
    assert trail[-2] == "TRAIL: move the stop to 6996.75, one tick beyond 6996.50. That locks in +1.47R."
    assert trail[-1] == "Then log it: stop --price 6996.75 --reason trail"

    not_behind = ready.run("manage --price 6994.25 --behind 6993").text
    assert "6993.00 is not behind the price: a trailing stop goes beyond the high of the last candle" in not_behind
    looser = ready.run("manage --price 6994.25 --behind 7005").text
    assert "Keep the stop at 7003.75." in looser and "a stop only tightens" in looser


def test_trailing_a_long_mirrors_the_short(ready):
    ready.take("10:14", LONG)
    text = ready.at("10:25").run("manage --price 6995 --behind 6992").text
    assert "now 6995.00 = +2.05R" in text
    assert "TRAIL: move the stop to 6991.75, one tick beyond 6992.00. That locks in +1.37R." in text
    assert "beyond the low of the last candle" in ready.run("manage --price 6995 --behind 6996").text


def test_a_trail_short_of_breakeven_says_what_risk_is_left(ready):
    ready.take("10:14")
    text = ready.at("10:16").run("manage --price 7001 --behind 7006").text
    assert "TRAIL: move the stop to 7006.25, one tick beyond 7006.00. That cuts the risk left to 0.53R." in text


def test_manage_at_the_stop_and_at_the_target(ready):
    ready.take("10:14")
    through = ready.at("10:16").run("manage --price 7008.75").text
    assert "= -1.05R" in through and "Price is at or through the stop." in through
    assert "Parabolic" not in through
    there = ready.run("manage --price 6980").text
    assert "= +5.00R" in there and "Price is at or beyond the target 6980.00." in there


def test_an_open_trade_after_the_close(ready):
    ready.take("11:20")
    managed = ready.at("11:35").run("manage --price 7001").text
    assert "The window has closed: no new entries. This trade runs to its stop or target" in managed
    status = ready.run("status").text
    assert "Window: CLOSED at 11:30 ET. Stop trading." in status
    assert "The window is closed: no new entries. The open trade runs to its stop or target" in status
    assert "Cancel any resting entry order." in status
    debrief = ready.run("debrief").text
    assert "STILL OPEN after the close" in debrief and "Review owed" not in debrief


def test_flat_at_close_is_an_option(ready):
    ready.at("08:05").run("config set flat_at_close on")
    ready.take("11:20")
    assert "flat_at_close is on: CLOSE THE OPEN POSITION NOW." in ready.at("11:31").run("status").text
    assert "CLOSE THE POSITION NOW" in ready.run("manage --price 7001").text
    in_grace = ready.at("11:32").run("exit --price 7001 --contracts 1 --reason time")
    assert in_grace.record["flags"] == []
    late = ready.at("11:33").run("exit --price 7001 --reason time")
    assert late.record["flags"] == ["held_past_close"]
    assert "RULE VIOLATION RECORDED: held past the 11:30 close with flat_at_close on." in late.text
    assert "Violations on this trade: held_past_close" in late.text


def test_without_the_option_holding_past_the_close_is_not_a_violation(ready):
    ready.take("11:20")
    late = ready.at("11:50").run("exit --price 6999 --reason manual")
    assert late.record["flags"] == [] and "Violations" not in late.text


# --- exits ---------------------------------------------------------------------------------


def test_a_stop_out_is_minus_one_r(ready):
    ready.take("10:14")
    closed = ready.at("10:20").run("exit --price 7008.50 --reason stop").text.splitlines()
    assert closed[0].endswith("CLOSED: LOSS -1.00R, -$47.50 before fees")
    assert closed[1].startswith("Day: 1 of 2 trades | realized -$47.50 | consecutive losses 1")
    assert closed[1].endswith("loss limit -$100.00 ($52.50 left)")
    assert closed[2] == ("1 trade(s) left today. A second trade needs its own A+ setup. "
                         "A loss is not a reason to take the next one.")
    assert closed[3].startswith("After the close: review --grade A|B|C --adherence Y|N")


def test_slippage_and_fees_make_a_stop_out_cost_more_than_one_r(ready):
    ready.take("10:14")
    closed = ready.at("10:20").run("exit --price 7008.75 --reason stop --fees 5").text
    assert "CLOSED: LOSS -1.16R, -$55.00 after recorded fees" in closed  # (5.00 pts x $5 x 2 + $5) / $47.50


def test_partial_exits_add_up(ready):
    _, entered = ready.take("10:14")
    trade = entered.record["trade_id"]
    first = ready.at("10:25").run("exit --price 6990 --contracts 1 --reason manual").text
    assert first.startswith(f"{trade}: 1 out at 6990.00, 1 still open. Realized so far $68.75.")
    assert "Open: " in ready.run("status").text
    too_many = ready.run("exit --price 6985 --contracts 2", code=2)
    assert f"{trade} has 1 contract(s) open" in too_many.text
    last = ready.at("10:31").run("exit --price 6980 --reason target --fees 2.50").text
    assert f"{trade} CLOSED: WIN +3.89R, $185.00 after recorded fees" in last  # (68.75 + 118.75 - 2.50) / 47.50
    assert "A result is not a reason to take the next one." in last
    assert "already closed" in ready.run(f"exit --price 6980 --trade {trade}", code=2).text


def test_a_stop_at_entry_is_a_scratch(ready):
    ready.take("10:14")
    ready.at("10:18").run("stop --price 7003.75 --reason breakeven")
    closed = ready.at("10:20").run("exit --price 7003.75 --reason breakeven").text
    assert "CLOSED: SCRATCH +0.00R, $0.00 before fees" in closed
    assert "consecutive losses 0" in closed


def test_an_exit_that_makes_no_sense_is_refused(ready):
    assert "there is no open trade" in ready.run("exit --price 7000", code=2).text
    ready.take("10:14")
    assert "has 2 contract(s) open" in ready.run("exit --price 7000 --contracts 0", code=2).text
    assert "cannot be earlier than its entry" in ready.at("10:30").run(
        'exit --price 7000 --backfill --at "2026-12-21 10:00"', code=2).text
    assert "no trade" in ready.run("exit --price 7000 --trade T-000000", code=2).text
    ready.run("exit --price 7000 --reason nonsense", code=2)  # not one of the plan's exit reasons


def test_with_two_trades_open_each_must_be_named(ready):
    ready.at("08:05").run("config set one_position off")
    _, first = ready.take("10:14")
    _, second = ready.take("10:20", LONG)
    assert "more than one open trade" in ready.run("exit --price 7000", code=2).text
    ready.run(f"exit --price 7008.50 --reason stop --trade {first.record['trade_id']}")
    ready.run("exit --price 6980.50 --reason stop")  # only one is left, so no name is needed
    assert "DAY LOCKED: 2 of 2 trades taken; 2 consecutive losses" in ready.run("status").text


# --- the post-trade review ---------------------------------------------------------------------


def test_the_review_logs_grade_adherence_r_and_one_improvement(ready):
    trade = ready.lose("10:14", "10:20")
    reviewed = ready.at("11:45").run('review --grade b --adherence y --note "  wait for the candle to close "')
    assert reviewed.text.splitlines() == [
        f"{trade} reviewed.",
        "Setup grade: B",
        "Rule adherence: Y",
        "R-multiple: -1.00R",
        "Behavioural improvement: wait for the candle to close",
    ]
    assert (reviewed.record["grade"], reviewed.record["adherence"]) == ("B", "Y")


def test_what_a_review_refuses(ready):
    assert "there is no closed trade waiting for review" in ready.run(
        'review --grade A --adherence Y --note x', code=2).text
    _, entered = ready.take("10:14")
    still_open = ready.run(f'review --trade {entered.record["trade_id"]} --grade A --adherence Y --note x', code=2)
    assert "is still open" in still_open.text
    ready.at("10:20").run("exit --price 7008.50 --reason stop")
    assert "one behavioural improvement" in ready.run('review --grade A --adherence Y --note " "', code=2).text
    ready.run("review --grade D --adherence Y --note x", code=2)  # grades are A, B or C
    ready.run("review --grade A --adherence maybe --note x", code=2)


def test_a_trader_can_mark_their_own_trade_non_adherent(ready):
    ready.lose("10:14", "10:20")
    reviewed = ready.at("11:45").run('review --grade C --adherence N --note "chased the entry"').text
    assert "Rule adherence: N" in reviewed
    assert "Rule adherence 0% (0 yes, 1 no, 0 not reviewed)" in ready.run("stats").text


def test_a_second_review_replaces_the_first(ready):
    trade = ready.lose("10:14", "10:20")
    ready.at("11:45").run('review --grade A --adherence Y --note "first thoughts"')
    assert "there is no closed trade waiting" in ready.run('review --grade B --adherence Y --note x', code=2).text
    ready.at("11:50").run(f'review --trade {trade} --grade C --adherence N --note "on reflection"')
    assert 'reviewed: grade C, adherence N, "on reflection"' in ready.run("debrief").text


# --- the debrief ---------------------------------------------------------------------------------


def test_zero_trades_is_a_successful_session(ready):
    ready.check(c3="unclear")
    during = ready.run("debrief").text.splitlines()
    assert during[:4] == ["DEBRIEF Mon 2026-12-21", "The window is still open: this is the day so far.",
                          "Checks: 1 (0 valid, 1 NO TRADE)", "Trades: 0."]
    after = ready.at("11:45").run("debrief").text.splitlines()
    assert after[2] == "Trades: 0. Walking away with 0 trades is a successful session."
    assert after[3].startswith("Reconcile: compare the 0 trade(s) above with the broker's fills")


def test_the_debrief_lists_trades_violations_and_what_is_owed(ready):
    first = ready.lose("10:14", "10:20")
    second = ready.at("10:30").run(UNAPPROVED_SHORT).record["trade_id"]
    ready.at("10:35").run("exit --price 6999 --reason manual")
    ready.at("11:45").run(f'review --trade {first} --grade A --adherence Y --note "nothing to change"')
    lines = ready.run("debrief").text.splitlines()
    assert lines[0] == "DEBRIEF Mon 2026-12-21"
    assert lines[1] == "Checks: 1 (1 valid, 0 NO TRADE)"
    assert lines[2] == "Trades: 2 | realized -$23.75 | +0.00R"  # -1R on $47.50, then +1R on $23.75
    assert lines[3] == (f"  {first} SHORT 2 MES from 7003.75: LOSS -1.00R, -$47.50 | approved | "
                        'reviewed: grade A, adherence Y, "nothing to change"')
    assert lines[4] == (f"  {second} SHORT 1 MES from 7003.75: WIN +1.00R, $23.75 | UNAPPROVED | "
                        "VIOLATIONS: unapproved")
    assert lines[5] == "Rule violations: unapproved"
    assert lines[6].startswith(f"Review owed: review --trade {second} ")
    assert lines[7].startswith("Reconcile: compare the 2 trade(s) above")


def test_the_debrief_picks_the_latest_session(desk):
    assert desk.at("08:00").run("debrief").text.startswith("DEBRIEF Fri 2026-12-18")  # before Monday's open
    assert desk.at("09:30").run("debrief").text.startswith("DEBRIEF Mon 2026-12-21")
    assert desk.at("15:00", day="2026-12-26").run("debrief").text.startswith("DEBRIEF Thu 2026-12-24")
    holiday = desk.at("08:00", day="2026-12-28").run("debrief --date 2026-12-25").text
    assert "No session: NYSE closed, Christmas Day." in holiday
    assert "No session: weekend." in desk.run("debrief --date 2026-12-26").text
    assert "has not happened yet" in desk.run("debrief --date 2026-12-29", code=2).text
    assert "YYYY-MM-DD" in desk.run("debrief --date 12/21/2026", code=2).text


def test_reconciling_the_journal_with_the_broker(ready):
    ready.lose("10:14", "10:20")
    assert "reconcile after the window has closed" in ready.run("debrief --reconciled yes", code=2).text
    ready.at("11:45")
    assert "is not yes or no" in ready.run("debrief --reconciled maybe", code=2).text
    mismatch = ready.run('debrief --reconciled no --note "broker shows two fills"')
    assert mismatch.record["matches"] is False and mismatch.record["trades"] == 1
    assert "Reconciled with the broker: MISMATCH REPORTED" in mismatch.text
    assert "Days with fills or stop moves reconciled against the broker: 0 of 1" in ready.run("stats").text

    ready.at("11:50").run("debrief --reconciled yes")
    text = ready.run("debrief").text
    assert "Reconciled with the broker: matches (recorded Mon 2026-12-21 11:50 ET" in text
    assert "Reconcile: compare" not in text
    assert "Days with fills or stop moves reconciled against the broker: 1 of 1" in ready.run("stats").text
    assert "there was no session that day" in ready.at("08:00", day="2026-12-28").run(
        "debrief --date 2026-12-25 --reconciled yes", code=2).text


# --- trades logged after the fact -------------------------------------------------------------------


def test_only_fills_can_be_backfilled(ready):
    ready.at("12:00")
    stamp = '--backfill --at "2026-12-21 10:00"'
    assert "check cannot be backfilled" in ready.run(f"check --direction short {stamp}", code=2).text
    assert "zone cannot be backfilled" in ready.run(f"zone add 7000 7001 {stamp}", code=2).text
    assert "config cannot be backfilled" in ready.run(f"config set max_risk 100 {stamp}", code=2).text
    assert "debrief cannot be backfilled" in ready.run(f"debrief {stamp}", code=2).text
    assert "cannot be in the future" in ready.run('note x --backfill --at "2026-12-21 13:00"', code=2).text
    assert "--at needs --replay" in ready.run('status --at "2026-12-21 10:00"', code=2).text
    assert "need --at" in ready.run("note x --backfill", code=2).text
    assert "not both" in ready.run(f"note x --replay {stamp}", code=2).text
    assert "cannot read the time" in ready.run('note x --backfill --at "10 o\'clock"', code=2).text


def test_a_trade_logged_late_counts_from_the_moment_it_happened(ready):
    ready.at("10:35")
    logged = ready.run(UNAPPROVED_SHORT + ' --backfill --at "2026-12-21 10:10"')
    assert logged.record["backfilled"] is True and logged.record["session_date"] == "2026-12-21"
    ready.run('exit --price 7008.50 --reason stop --backfill --at "2026-12-21 10:20"')
    status = ready.at("10:36").run("status").text
    assert "Day: 1 of 2 trades | realized -$23.75 | consecutive losses 1" in status
    checked = ready.check()
    assert checked.record["verdict"] == "TRADE"  # one loss does not end the day
    assert "Day: 1 of 2 trades" in checked.text


def test_a_backfilled_trade_inherits_the_locks_of_its_moment(ready):
    ready.lose("10:14", "10:20")
    ready.lose("10:30", "10:40")
    assert "DAY LOCKED" in ready.run("status").text
    logged = ready.at("12:30").run(UNAPPROVED_SHORT + ' --backfill --at "2026-12-21 10:50"')
    assert logged.record["flags"] == ["day_locked", "unapproved"]  # inside the window, after the lock
    earlier = ready.run(UNAPPROVED_SHORT + ' --backfill --at "2026-12-21 10:05"')
    assert earlier.record["flags"] == ["unapproved"]  # before the first trade nothing was locked


# --- replay practice is kept apart ---------------------------------------------------------------------


def replay(clock: str) -> str:
    return f' --replay --at "2026-12-21 {clock}"'


def test_replay_and_real_trading_never_mix(ready):
    ready.at("12:00")  # the real clock: after Monday's close
    unknown = ready.run(
        "check --direction short --zone R1 --entry 7003.75 --stop 7008.50" + replay("10:14"))
    assert unknown.record["verdict"] == "NO_TRADE" and unknown.record["mode"] == "replay"
    assert "R1" in unknown.detail(2) and unknown.grades[2] == "UNCLEAR"  # real zones are not replay zones

    ready.run("zone add 7010 7013 --id R1" + replay("08:00"))
    ready.run("zone add 6976 6980 --id S1" + replay("08:00"))
    for clock, out in (("10:14", "10:20"), ("10:30", "10:40")):
        checked = ready.run(check_cmd(SHORT) + replay(clock))
        assert checked.text.startswith("[REPLAY: practice on old data, not a live approval]\n**TRADE VALID")
        assert "no check" in ready.run(f"enter --check {checked.record['id']} --fill 7003.75", code=2).text
        ready.run(f"enter --check {checked.record['id']} --fill 7003.75" + replay(clock))
        ready.run("exit --price 7008.50 --reason stop" + replay(out))

    practice = ready.run("status" + replay("10:45")).text
    assert "[REPLAY CLOCK]" in practice and "DAY LOCKED: 2 of 2 trades taken; 2 consecutive losses" in practice
    assert "Contract" not in practice  # the contract month says nothing about old data
    real = ready.run("status").text
    assert "Day: 0 of 2 trades | realized $0.00" in real and "DAY LOCKED" not in real

    assert "Trades: 0." in ready.run("debrief").text
    rehearsal = ready.run("debrief" + replay("12:00")).text
    # The first loss leaves $52.50 of the $100 limit: a second loss of 2 MES
    # with its costs would not fit, so the second trade is sized at 1 MES.
    assert rehearsal.startswith("DEBRIEF Mon 2026-12-21  [REPLAY]") and "Trades: 2 | realized -$71.25" in rehearsal
    assert "Reconcile" not in rehearsal

    stats = ready.run("stats").text
    assert stats.startswith("REAL CLOCK (all phases): NO CLOSED TRADES")
    assert "REPLAY PRACTICE (not real trading): INSUFFICIENT SAMPLE: 2 of the 30" in stats
    assert "Checks run on the real clock" not in stats


def test_replay_cannot_change_settings_or_reconcile(ready):
    assert "real clock only" in ready.run("config set max_risk 20" + replay("10:00"), code=2).text
    past = ' --replay --at "2026-12-18 12:00"'  # a replay time cannot be in the future
    assert "real clock only" in ready.run("debrief --reconciled yes" + past, code=2).text


def test_replay_reads_the_settings_as_they_stand_now(ready):
    ready.at("10:30").run("config set max_risk 80")  # waits for the next real session
    assert "risk cap $50.00" in ready.run("status").text
    assert "risk cap $80.00" in ready.run("status" + replay("10:00")).text
