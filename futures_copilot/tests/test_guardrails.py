"""The day's limits, the settings freeze, and the options the plan does not contain."""

import pytest

from .conftest import LONG


def headline(desk, clock, base=None, **changes):
    return desk.at(clock).check(base, **changes).headline


# --- max 2 trades, 2 consecutive losses, -2R ---------------------------------


def test_a_second_setup_is_refused_while_a_position_is_open(ready):
    ready.take("10:14")
    result = ready.at("10:20").check()
    assert result.headline == "NO TRADE — POSITION ALREADY OPEN"


def test_the_one_position_rule_can_be_switched_off_before_the_open(ready):
    ready.at("08:30").run("config set one_position off")
    ready.take("10:14")
    assert ready.at("10:20").check().record["verdict"] == "TRADE"


def test_two_trades_end_the_day(ready):
    ready.take("10:14")
    ready.at("10:20").run("exit --price 6980 --reason target")
    ready.take("10:40")
    ready.at("10:50").run("exit --price 6980 --reason target")
    result = ready.at("11:00").check()
    assert result.headline == "NO TRADE — DAY LOCKED"
    assert "2 of 2 trades taken" in result.text


def test_the_second_trade_is_allowed_after_one_loss(ready):
    ready.lose("10:14", "10:20")
    result = ready.at("10:40").check()
    assert result.record["verdict"] == "TRADE"
    assert "consecutive losses 1" in result.text


def test_two_consecutive_losses_end_the_day(ready):
    ready.lose("10:14", "10:20")
    ready.lose("10:40", "10:45")
    exit_text = ready.at("10:46").run("status").text
    assert "DAY LOCKED: 2 of 2 trades taken; 2 consecutive losses" in exit_text
    assert headline(ready, "10:50") == "NO TRADE — DAY LOCKED"


def test_a_win_between_losses_resets_the_run(ready):
    ready.lose("10:14", "10:20")
    ready.take("10:40")
    ready.at("10:50").run("exit --price 6980 --reason target")
    assert "consecutive losses 0" in ready.at("10:51").run("status").text


def test_a_scratch_after_fees_is_a_loss(ready):
    # Out at the entry price, but the fees make the result negative.
    ready.take("10:14")
    closed = ready.at("10:20").run("exit --price 7003.75 --reason breakeven --fees 2.48")
    assert "CLOSED: LOSS" in closed.text
    assert "consecutive losses 1" in closed.text


def test_the_daily_loss_limit_can_end_the_day_after_one_trade(ready):
    # An unapproved, oversized trade that slips well past its stop.
    ready.at("10:14").run("enter --unapproved --direction short --fill 7003.75 --contracts 4 --stop 7008.50")
    closed = ready.at("10:20").run("exit --price 7010 --reason stop")
    assert "DAY LOCKED: daily loss limit hit (-$125.00 against -$100.00)" in closed.text
    result = ready.at("10:40").check()
    assert result.headline == "NO TRADE — DAY LOCKED"
    assert "nothing" not in result.headline


def test_yesterdays_losses_do_not_lock_today(ready):
    ready.lose("10:14", "10:20")
    ready.lose("10:40", "10:45")
    ready.at("08:00", "2026-12-22")
    ready.run("zone add 7030 7033 --id R2")
    assert "DAY LOCKED" not in ready.at("09:45", "2026-12-22").run("status").text
    assert "0 of 2 trades" in ready.run("status").text


# --- the second trade is sized against what is left of the limit --------------


def test_a_costly_first_loss_shrinks_the_second_trade(ready):
    # 2 contracts, one tick of slippage and $5.00 of fees: -$55.00 against a $50 cap.
    ready.lose("10:14", "10:20", price="7008.75", fees="5.00")
    result = ready.at("10:40").check()
    assert result.headline == "TRADE VALID — SHORT 1 MES"
    assert "$45.00 left under the daily limit (cap $50.00)" in result.detail(5)
    assert result.record["budget"] == 4500
    assert "limit $45.00 left today (cap $50.00)" in result.text


def test_too_wide_for_what_is_left_of_the_daily_limit(desk):
    desk.prepare(cap="25")
    desk.lose("10:14", "10:20", price="7009.00", fees="2.50")   # -$28.75; $21.25 is left
    result = desk.at("10:40").check()
    assert result.headline == "NO TRADE — STOP TOO WIDE FOR WHAT IS LEFT OF THE DAILY LIMIT"
    # What is left of the daily limit pays for the estimated costs of a loss too.
    assert "$28.75 per contract with estimated costs against $21.25 left today (cap $25.00)" in result.detail(5)


def test_sizing_to_the_daily_limit_can_be_switched_off(desk):
    desk.prepare(cap="25")
    desk.at("08:30").run("config set size_to_daily_limit off")
    desk.lose("10:14", "10:20", price="7009.00", fees="2.50")
    result = desk.at("10:40").check()
    assert result.headline == "TRADE VALID — SHORT 1 MES"
    assert "a full loss here ($23.75) would take the day past the -$50.00 limit: $21.25 is left" in result.advisories


def test_a_winning_first_trade_does_not_raise_the_second(ready):
    ready.take("10:14")
    ready.at("10:20").run("exit --price 6980 --reason target")
    result = ready.at("10:40").check()
    assert result.headline == "TRADE VALID — SHORT 2 MES"
    assert result.record["budget"] == 5000


# --- settings freeze at the open ----------------------------------------------


def test_raising_the_cap_during_the_session_waits_for_the_next(ready):
    changed = ready.at("10:00").run("config set max_risk 80")
    assert "takes effect at the next session" in changed.text
    status = ready.at("10:05").run("status").text
    assert "risk cap $50.00" in status and "Waiting for the next session: max_risk -> $80.00" in status
    assert ready.at("10:14").check().record["sizing"]["contracts"] == 2
    tomorrow = ready.at("08:00", "2026-12-22").run("status").text
    assert "risk cap $80.00" in tomorrow and "Waiting" not in tomorrow


def test_lowering_the_cap_applies_at_once(ready):
    assert "max_risk is now $25.00" in ready.at("10:00").run("config set max_risk 25").text
    assert ready.at("10:14").check().record["sizing"]["contracts"] == 1


def test_raising_the_cap_before_the_open_applies_at_once(ready):
    ready.at("09:29").run("config set max_risk 80")
    assert ready.at("10:14").check().record["sizing"]["contracts"] == 3


def test_a_first_cap_inside_the_plans_range_can_start_mid_session(desk):
    desk.at("08:00")
    desk.run("zone add 7010 7013 --id R1")
    desk.run("zone add 6976 6980 --id S1")
    assert desk.at("10:00").check().headline == "NO TRADE — RISK CAP NOT SET"
    assert "max_risk is now $50.00" in desk.at("10:05").run("config set max_risk 50").text
    assert desk.at("10:14").check().record["verdict"] == "TRADE"


def test_a_first_cap_above_the_plans_range_cannot_start_mid_session(desk):
    desk.at("08:00")
    desk.run("zone add 7010 7013 --id R1")
    desk.run("zone add 6976 6980 --id S1")
    changed = desk.at("10:05").run("config set max_risk 500")
    assert "a first cap above $50.00 cannot start in the middle of one" in changed.text
    assert desk.at("10:14").check().headline == "NO TRADE — RISK CAP NOT SET"
    assert "risk cap $500.00" in desk.at("08:00", "2026-12-22").run("status").text


@pytest.mark.parametrize("command, waits", [
    ("config set require_premarked_zone off", True),
    ("config set one_position off", True),
    ("config set size_to_daily_limit off", True),
    ("config set stop_anchor trigger", True),
    ("config set stop_anchor extreme", False),
    ("config set phase LIVE_EMINI", True),
    ("config set phase LIVE_MICRO", False),
    ("config set news_blackout on", False),
    ("config set weekly_trade_cap 3", False),
    ("config set min_stop_ticks 8", False),
    ("config set balance 5000", False),
])
def test_only_a_looser_setting_waits(ready, command, waits):
    text = ready.at("10:00").run(command).text
    assert ("takes effect at the next session" in text) is waits


def test_an_option_switched_on_cannot_be_relaxed_mid_session(ready):
    ready.at("08:30").run("config set news_blackout on")
    ready.run("config set weekly_trade_cap 2")
    ready.run("config set last_entry_minutes 30")
    ready.run("config set max_contracts 1")
    for command in ("config set news_blackout off", "config set weekly_trade_cap 5", "config set weekly_trade_cap off",
                    "config set last_entry_minutes 10", "config set max_contracts 4"):
        assert "takes effect at the next session" in ready.at("10:00").run(command).text


def test_settings_are_refused_when_they_make_no_sense(ready):
    for command in ("config set max_risk 0", "config set max_risk -5", "config set max_risk abc",
                    "config set stop_anchor wherever", "config set phase PRO", "config set bogus 1",
                    "config set last_entry_minutes 500", "config set one_position maybe",
                    "config set contract MESF7", "config set max_risk"):
        assert ready.run(command, code=2).text.startswith("Cannot do that")


def test_settings_change_on_the_real_clock_only(ready):
    ready.run('config set max_risk 500 --replay --at "2026-12-18 08:00"', code=2)
    ready.run('config set max_risk 500 --backfill --at "2026-12-18 08:00"', code=2)


# --- the news option -----------------------------------------------------------


def test_a_release_window_is_an_advisory_by_default(ready):
    ready.at("08:30").run('event add 10:00 "ISM Manufacturing" --tier 1')
    inside = ready.at("09:52").check()
    assert inside.record["verdict"] == "TRADE"
    assert "inside the release window for ISM Manufacturing (10:00 ET, tier 1)" in inside.advisories
    assert "no new entry from 09:50 to 10:15 ET" in inside.advisories
    ahead = ready.at("09:40").check()
    assert "release ahead: 10:00 ET ISM Manufacturing (tier 1), in 20 min" in ahead.advisories


@pytest.mark.parametrize("tier, clock, blocked", [
    (1, "09:49", False), (1, "09:50", True), (1, "10:14", True), (1, "10:15", False),
    (2, "09:54", False), (2, "09:55", True), (2, "10:04", True), (2, "10:05", False),
    (3, "10:00", False),
])
def test_the_news_blackout_blocks_inside_the_tier_window(ready, tier, clock, blocked):
    ready.at("08:30").run("config set news_blackout on")
    ready.run(f'event add 10:00 "Release" --tier {tier}')
    result = ready.at(clock).check()
    assert (result.headline == "NO TRADE — NEWS BLACKOUT") is blocked
    if not blocked:
        assert result.record["verdict"] == "TRADE"


def test_a_removed_release_no_longer_blocks(ready):
    ready.at("08:30").run("config set news_blackout on")
    added = ready.run('event add 10:00 "ISM Manufacturing"')
    ready.run(f"event remove --id {added.record['event_id']}")
    assert ready.at("10:00").check().record["verdict"] == "TRADE"


def test_a_release_on_another_day_does_not_block(ready):
    ready.at("08:30").run("config set news_blackout on")
    ready.run('event add 10:00 "ISM Services" --date 2026-12-22')
    assert ready.at("10:00").check().record["verdict"] == "TRADE"


# --- the other options ----------------------------------------------------------


def test_last_entry_cut_off(ready):
    ready.at("08:30").run("config set last_entry_minutes 30")
    assert ready.at("10:59").check().record["verdict"] == "TRADE"   # 31 minutes left
    # The last 30 minutes run from 11:00 on the minute, as the window runs
    # from 09:30 on the minute: 11:00:00 is inside them.
    late = ready.at("11:00").check()
    assert late.headline == "NO TRADE — ENTRY CUT-OFF"
    assert "30 min left in the window; no new entry in the last 30 min" in late.text


def test_weekly_trade_cap(ready):
    ready.at("08:30").run("config set weekly_trade_cap 1")
    ready.take("10:14")
    ready.at("10:20").run("exit --price 6980 --reason target")
    assert ready.at("10:40").check().headline == "NO TRADE — WEEK LOCKED"
    # Tuesday is the same week; the next Monday is not.
    ready.at("08:00", "2026-12-22").run("zone add 7030 7033 --id R2")
    assert ready.at("10:00", "2026-12-22").check().headline == "NO TRADE — WEEK LOCKED"
    assert ready.at("10:00", "2026-12-28").check().record["verdict"] == "TRADE"


def test_the_fourth_trade_of_a_week_is_flagged_without_a_cap(ready):
    for day in ("2026-12-21", "2026-12-22", "2026-12-23"):
        ready.at("10:14", day)
        checked = ready.check()
        ready.run(f"enter --check {checked.record['id']} --fill 7003.75")
        ready.at("10:20", day).run("exit --price 6980 --reason target")
    fourth = ready.at("10:14", "2026-12-24").check()
    assert fourth.record["verdict"] == "TRADE"
    assert "this would be trade 4 this week; the plan expects 1 to 3" in fourth.advisories


# --- contract months --------------------------------------------------------------


def test_zones_are_tied_to_the_contract_they_were_marked_on(desk):
    desk.at("08:00")
    desk.run("config set max_risk 50")
    set_text = desk.run("config set contract MESH7").text
    assert "contract is now MESH7 / ESH7 (March 2027)" in set_text
    marked = desk.run("zone add 7010 7013 --id R1")
    assert marked.record["contract"] == "2027-03"
    desk.run("zone add 6976 6980 --id S1")
    assert desk.at("10:14").check().record["verdict"] == "TRADE"
    # The roll: the trader moves to June. The old zones are levels at the wrong price.
    rolled = desk.at("08:00", "2026-12-22").run("config set contract M7")
    assert "2 zone(s) were marked on another contract month and cannot be used: R1, S1" in rolled.text
    result = desk.at("10:14", "2026-12-22").check()
    assert result.record["verdict"] == "NO_TRADE"
    assert result.grades[2] == "FAIL" and "was marked on MESH7, not the current MESM7" in result.detail(2)
    assert "ANOTHER CONTRACT MONTH" in desk.run("status").text


def test_a_stale_zone_in_the_path_blocks_the_ratio(desk):
    desk.at("08:00")
    desk.run("config set max_risk 50")
    desk.run("config set contract MESH7")
    desk.run("zone add 6976 6980 --id S1")
    desk.run("config set contract MESM7")
    desk.run("zone add 7010 7013 --id R1")     # marked on June
    result = desk.at("10:14").check()
    assert result.grades[2] == "PASS"
    assert result.grades[5] == "UNCLEAR" and "S1 marked on another contract month" in result.detail(5)
    # Cleared before the next open, the day is usable again.
    desk.at("08:00", "2026-12-22")
    desk.run("zone remove --id S1")
    desk.run("zone add 6976 6980 --id S2")
    assert desk.at("10:14", "2026-12-22").check().record["verdict"] == "TRADE"


def test_zones_marked_before_the_contract_was_tracked_stay_usable(ready):
    ready.at("08:30").run("config set contract MESH7")
    assert ready.at("10:14").check().record["verdict"] == "TRADE"


def test_an_expired_contract_cannot_be_set_or_traded(desk):
    refused = desk.at("08:00").run("config set contract MESZ6", code=2)
    assert "MESZ6 stopped trading Fri 2026-12-18; the current contract is MESH7" in refused.text
    desk.prepare()
    desk.run("config set contract MESH7")
    day = "2027-03-19"   # the March contract stops at 09:30 this morning
    desk.at("08:00", day).run("zone add 7110 7113 --id R2")
    assert "Roll window: volume is moving to MESM7" in desk.run("status").text
    result = desk.at("10:14", day).check()
    assert result.headline == "NO TRADE — CONTRACT EXPIRED"
    assert "CONTRACT EXPIRED: MESH7 stopped trading Fri 2027-03-19" in desk.run("status").text


def test_the_roll_window_is_flagged_even_when_no_contract_is_tracked(ready):
    result = ready.at("10:14", "2027-03-15").check()
    assert "roll window: MESH7 stops trading Fri Mar 19 at 09:30 ET" in result.advisories
    assert "volume is moving to MESM7" in result.advisories
    quiet = ready.at("10:14", "2027-03-09").check()
    assert "roll window" not in quiet.advisories


def test_status_names_the_contract(ready):
    assert "Contract month not set (the front month is MESH7)" in ready.run("status").text
    ready.at("08:30").run("config set contract H7")
    assert "Contract MESH7: last trading day Fri 2027-03-19 (88 days)" in ready.run("status").text


def test_long_and_short_are_blocked_alike(ready):
    ready.take("10:14")
    assert ready.at("10:20").check(LONG).headline == "NO TRADE — POSITION ALREADY OPEN"
