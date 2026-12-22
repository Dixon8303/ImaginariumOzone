"""The five-point gate: every way it passes, fails or cannot tell."""

import io
import shlex

import pytest

from futures_copilot.cli import DETAIL_MARKER, main
from futures_copilot.config import BRIEF_WORD_BUDGET, MARKET_HOURS_WORD_LIMIT

from .conftest import LONG, SHORT, check_cmd, deadline


def no_trade(result) -> bool:
    return result.record["verdict"] == "NO_TRADE" and result.headline.startswith("NO TRADE")


# --- the two setups that pass ------------------------------------------------


def test_the_standard_short_is_valid(ready):
    result = ready.check()
    assert result.headline == "TRADE VALID — SHORT 2 MES"
    assert result.grades == {1: "PASS", 2: "PASS", 3: "PASS", 4: "PASS", 5: "PASS"}
    sizing = result.record["sizing"]
    assert (sizing["entry"], sizing["stop"], sizing["target"]) == ("7003.75", "7008.50", "6980.00")
    assert (sizing["stop_ticks"], sizing["reward_ticks"], sizing["contracts"]) == (19, 95, 2)
    assert sizing["total_risk"] == 4750
    assert result.record["target_from"] == "first zone in the way: S1 at 6980.00"


def test_the_standard_long_is_valid(ready):
    result = ready.check(LONG)
    assert result.headline == "TRADE VALID — LONG 2 MES"
    sizing = result.record["sizing"]
    assert (sizing["entry"], sizing["stop"], sizing["target"]) == ("6985.25", "6980.50", "7010.00")
    assert (sizing["stop_ticks"], sizing["reward_ticks"], sizing["contracts"]) == (19, 99, 2)


def test_the_verdict_leads_in_bold_and_carries_the_trade_plan(ready):
    lines = ready.check().text.splitlines()
    assert lines[0] == "**TRADE VALID — SHORT 2 MES**"
    text = "\n".join(lines)
    assert "Entry 7003.75 | Stop 7008.50 (4.75 pts, $23.75 per contract) | Target 6980.00 (1:5.00)" in text
    assert "Size 2 MES: $47.50 at risk, limit $50.00" in text
    assert "+1R at 6999.00: move the stop to entry | +2R 6994.25 | +3R 6989.50" in text
    assert "If stopped out, with estimated costs: about -$57.50 (-1.21R)" in text
    assert "Place the hard stop with the entry order. No stop, no trade." in text


def test_no_trade_is_bold_and_first(ready):
    lines = ready.check(c3="fail").text.splitlines()
    assert lines[0] == "**NO TRADE**"
    assert "Do not take this trade." in "\n".join(lines)


def test_the_worst_acceptable_fill_keeps_the_ratio_and_the_cap(ready):
    # Two contracts under a $50 cap leave 20 ticks each: 7008.50 - 5.00.
    assert ready.check().record["sizing"]["worst_fill"] == "7003.50"
    # One contract under the same cap: the 1:3 ratio is what binds.
    # 4 x fill >= target + 3 x stop = 6980 + 21030, so the fill must be 7002.50 or higher.
    result = ready.check(stop="7010.00", swing="7009.75")
    assert result.record["sizing"]["contracts"] == 1
    assert result.record["sizing"]["worst_fill"] == "7002.50"


# --- the co-pilot's grades ---------------------------------------------------


@pytest.mark.parametrize("number", [1, 2, 3, 4])
@pytest.mark.parametrize("grade, expected", [("fail", "FAIL"), ("unclear", "UNCLEAR"), (None, "UNCLEAR")])
def test_any_fail_or_unclear_or_missing_grade_is_no_trade(ready, number, grade, expected):
    result = ready.check(**{f"c{number}": grade})
    assert no_trade(result)
    assert result.grades[number] == expected


def test_the_engine_overrules_a_pass_the_prices_contradict(ready):
    # Graded PASS on the chart, but the move since the open runs down: a short goes with it.
    result = ready.check(impulse_from="7012", impulse_to="6990", c1="pass")
    assert no_trade(result) and result.grades[1] == "FAIL"
    assert "continuation" in result.detail(1)


# --- missing or unusable prices ----------------------------------------------


@pytest.mark.parametrize("field, criterion", [
    ("impulse_from", 1), ("zone", 2), ("break_level", 3), ("shift_extreme", 3), ("swing", 3),
    ("entry", 4), ("entry", 5), ("stop", 5),
])
def test_a_missing_price_is_unclear(ready, field, criterion):
    result = ready.check(**{field: None})
    assert no_trade(result)
    assert result.grades[criterion] == "UNCLEAR"


def test_a_missing_trigger_candle_is_unclear(ready):
    result = ready.check(trigger_low=None)
    assert no_trade(result) and result.grades[4] == "UNCLEAR"
    assert "trigger candle's low was not given" in result.detail(4)


def test_a_price_off_the_tick_grid_is_unclear_not_rounded(ready):
    result = ready.check(entry="7003.80")
    assert no_trade(result)
    assert result.grades[5] == "UNCLEAR"
    assert "tick grid" in result.detail(5)
    assert result.record["problems"]["entry"]


def test_a_trigger_candle_without_its_open_and_close_is_unclear(ready):
    # Without the open and the close nobody can say it was a momentum candle in
    # the reversal direction, so the engine cannot pass criterion 4.
    result = ready.check(trigger_open=None, trigger_close=None)
    assert no_trade(result) and result.grades[4] == "UNCLEAR"
    assert "the trigger candle's open, close were not given" in result.detail(4)
    assert "not given" in ready.check(trigger_high=None).detail(4)


@pytest.mark.parametrize("field, value", [
    ("target", "6980.1"), ("trigger_open", "7007.6"), ("trigger_close", "abc"), ("trigger_high", "7008.3"),
    ("trigger", "7004.1"), ("impulse_from", "6990.2"), ("break_level", "7006.6"), ("shift_extreme", "x"),
    ("swing", "7008.3"), ("entry", "7003.7"),
])
def test_a_price_typed_but_unreadable_is_never_dropped(ready, field, value):
    # Leaving a price out and typing it wrong are not the same thing: a price
    # that cannot be read makes every criterion that reads it UNCLEAR.
    result = ready.check(**{field: value})
    assert no_trade(result)
    assert result.record["problems"][field]
    assert any(grade == "UNCLEAR" and result.record["problems"][field] in result.detail(number)
               for number, grade in result.grades.items())


def test_prices_that_do_not_make_a_candle_are_unclear(ready):
    result = ready.check(trigger_close="7008.75")  # closes above its own high
    assert result.grades[4] == "UNCLEAR" and "do not make a candle" in result.detail(4)


# --- criterion 1 --------------------------------------------------------------


def test_a_long_after_an_up_move_is_a_continuation(ready):
    result = ready.check(LONG, impulse_from="6977", impulse_to="7000")
    assert result.grades[1] == "FAIL"


# --- criterion 2 --------------------------------------------------------------


def test_reversals_only(ready):
    for setup in ("breakout", "continuation"):
        result = ready.check(setup=setup)
        assert result.headline == "NO TRADE — REVERSALS ONLY"


def test_a_breakout_is_refused_at_once_without_a_checklist_to_argue_about(ready):
    for setup in ("breakout", "continuation"):
        refused = ready.check(setup=setup)  # every price and every grade would pass as a reversal
        assert refused.brief.splitlines()[:3] == [
            "**NO TRADE — REVERSALS ONLY**",
            f"- BLOCKED: a {setup} is not in the plan.",
            "- Do not take this trade.",
        ]
        assert "PASS" not in refused.brief and "Note:" not in refused.brief
        assert refused.record["verdict"] == "NO_TRADE"


def test_an_unknown_zone_is_unclear(ready):
    result = ready.check(zone="R9")
    assert result.grades[2] == "UNCLEAR"


def test_a_zone_marked_after_the_open_is_not_pre_marked(ready):
    ready.at("09:45").run("zone add 7020 7022 --id LATE")
    result = ready.at("10:14").check(zone="LATE", impulse_to="7020.50", break_level="7015", shift_extreme="7012",
                                     swing="7017", trigger_open="7016", trigger_high="7016.50",
                                     trigger_low="7012.50", trigger_close="7012.75", entry="7012.25", stop="7017.25")
    assert no_trade(result) and result.grades[2] == "FAIL"
    assert "not pre-marked" in result.detail(2)


def test_the_pre_marking_rule_can_be_switched_off_before_the_open(ready):
    ready.at("08:30").run("config set require_premarked_zone off")
    ready.at("09:45").run("zone add 7020 7022 --id LATE")
    result = ready.at("10:14").check(zone="LATE", impulse_to="7020.50", break_level="7015", shift_extreme="7012",
                                     swing="7017", trigger_open="7016", trigger_high="7016.50",
                                     trigger_low="7012.50", trigger_close="7012.75", entry="7012.25", stop="7017.25")
    assert result.grades[2] == "PASS"
    assert "pre-marking rule is switched off" in result.advisories


def test_price_must_reach_the_zone(ready):
    result = ready.check(impulse_to="7009.75")
    assert result.grades[2] == "FAIL" and "never reached" in result.detail(2)


def test_a_zone_removed_before_the_check_fails(ready):
    ready.at("08:30").run("zone remove --id R1")
    result = ready.at("10:14").check()
    assert result.grades[2] == "FAIL" and "removed" in result.detail(2)


def test_price_far_through_the_zone_is_flagged(ready):
    result = ready.check(impulse_to="7016.50", stop="7008.50")
    assert result.grades[2] == "PASS"
    assert "may have failed rather than held" in result.advisories


def test_a_zone_in_the_trades_path_cannot_be_named_as_its_zone(ready):
    # MID sits 11.75 points under the entry: 1:2.47 to it. Naming it as the
    # zone of the reversal must not take it off the path.
    ready.at("08:00").run("zone add 6990 6992 --id MID")
    ready.at("10:14")
    assert ready.check().detail(5).startswith("1:2.47 to first zone in the way: MID at 6992.00")
    named = ready.check(zone="MID")
    assert no_trade(named) and named.grades[2] == "FAIL"
    assert "in the trade's path" in named.detail(2)
    assert named.grades[5] == "FAIL" and "MID at 6992.00" in named.detail(5)
    long_side = ready.check(LONG, zone="R1")  # resistance above a long's entry is in its path too
    assert long_side.grades[2] == "FAIL" and "above the entry" in long_side.detail(2)


def test_zone_ids_ignore_case(ready):
    assert ready.check(zone="r1").record["verdict"] == "TRADE"


# --- criterion 3 --------------------------------------------------------------


@pytest.mark.parametrize("changes, reason", [
    (dict(shift_extreme="7006.25"), "no break of structure"),   # never took out the higher low
    (dict(shift_extreme="7006"), "no break of structure"),      # touching it is not breaking it
    (dict(swing="7012"), "no lower high"),                      # an equal high is not a lower high
    (dict(swing="7003.25"), "is not above the lower low"),
    (dict(break_level="7012.25"), "not inside the move"),
    (dict(break_level="6989"), "not inside the move"),
    (dict(entry="7008.25", trigger_low="7008.50", trigger_high="7009", trigger_open="7009",
          trigger_close="7008.50", stop="7009.50"), "is not below the lower high"),
])
def test_structure_that_has_not_shifted_fails(ready, changes, reason):
    result = ready.check(**changes)
    assert no_trade(result)
    assert result.grades[3] == "FAIL"
    assert reason in result.detail(3)


def test_long_structure_is_the_mirror_image(ready):
    assert ready.check(LONG, shift_extreme="6982.75").grades[3] == "FAIL"   # no higher high
    assert ready.check(LONG, swing="6977").grades[3] == "FAIL"              # no higher low
    assert ready.check(LONG, swing="6986").grades[3] == "FAIL"


# --- criterion 4 --------------------------------------------------------------


def test_the_trigger_candle_must_actually_break(ready):
    result = ready.check(entry="7004.00")
    assert result.grades[4] == "FAIL" and "has not broken" in result.detail(4)


def test_a_candle_closing_against_the_reversal_fails(ready):
    result = ready.check(trigger_open="7004.25", trigger_close="7007.50")
    assert result.grades[4] == "FAIL" and "not a momentum candle" in result.detail(4)
    assert ready.check(trigger_open="7005", trigger_close="7005").grades[4] == "FAIL"


def test_two_trigger_prices_that_disagree_are_unclear(ready):
    result = ready.check(trigger="7004.50")
    assert result.grades[4] == "UNCLEAR" and "disagree" in result.detail(4)


def test_the_trigger_price_alone_is_not_the_candle(ready):
    alone = ready.check(trigger="7004", trigger_low=None, trigger_high=None, trigger_open=None,
                        trigger_close=None)
    assert no_trade(alone) and alone.grades[4] == "UNCLEAR"
    assert ready.check(trigger="7004").record["verdict"] == "TRADE"  # agreeing with the candle's low is fine


def test_a_trigger_candle_through_the_swing_fails(ready):
    result = ready.check(trigger_high="7008.50")
    assert result.grades[4] == "FAIL" and "no longer stands" in result.detail(4)


def test_a_trigger_candle_not_beyond_the_swing_fails(ready):
    result = ready.check(trigger_low="7008.25", trigger_high="7009", trigger_open="7009", trigger_close="7008.50",
                         entry="7008")
    assert result.grades[4] == "FAIL"


def test_late_entries_and_weak_candles_are_flagged_not_failed(ready):
    late = ready.check(entry="7002.75", stop="7008.50")
    assert late.grades[4] == "PASS" and "ticks past the trigger break: late" in late.advisories
    weak = ready.check(trigger_open="7005.50", trigger_close="7004.25")
    assert weak.grades[4] == "PASS" and "weak for a decisive candle" in weak.advisories


# --- criterion 5: the stop -----------------------------------------------------


def test_a_stop_on_the_wrong_side_fails(ready):
    assert ready.check(stop="7003").grades[5] == "FAIL"
    assert ready.check(stop="7003.75").grades[5] == "FAIL"


def test_a_stop_inside_the_swing_fails(ready):
    result = ready.check(stop="7008.25")  # at the lower high, not beyond it
    assert no_trade(result) and result.grades[5] == "FAIL"
    assert "inside structure: it must be 7008.50 or higher" in result.detail(5)


def test_stop_anchor_extreme_needs_the_stop_beyond_the_high(ready):
    ready.at("08:30").run("config set stop_anchor extreme")
    ready.at("10:14")
    inside = ready.check()
    assert inside.grades[5] == "FAIL" and "it must be 7012.25 or higher" in inside.detail(5)
    # Beyond the high the stop is 34 ticks: 95 ticks of reward is 1:2.79, short of 1:3.
    wide = ready.check(stop="7012.25")
    assert wide.grades[5] == "FAIL" and "1:2.79" in wide.detail(5)


def test_stop_anchor_extreme_passes_with_room_to_the_target(desk):
    desk.at("08:00")
    desk.run("config set max_risk 50")
    desk.run("config set stop_anchor extreme")
    desk.run("zone add 7010 7013 --id R1")
    desk.run("zone add 6972 6976 --id S1")
    result = desk.at("10:14").check(stop="7012.25")
    assert result.headline == "TRADE VALID — SHORT 1 MES"
    assert result.record["sizing"]["reward_ticks"] == 111


def test_stop_anchor_trigger_allows_the_tightest_stop(ready):
    assert ready.check(stop="7008.25").grades[5] == "FAIL"
    ready.at("08:30").run("config set stop_anchor trigger")
    ready.at("10:14")
    assert ready.check(stop="7008.25").record["verdict"] == "TRADE"
    assert ready.check(stop="7008").grades[5] == "FAIL"
    # Without the candle's far side the stop cannot be checked.
    blind = ready.check(stop="7008.25", trigger="7004", trigger_high=None, trigger_low=None)
    assert blind.grades[5] == "UNCLEAR"


# --- criterion 5: the target ---------------------------------------------------


def test_the_target_is_derived_not_accepted(ready):
    result = ready.check(target="6970")
    assert no_trade(result)
    assert "beyond the first zone in the way (S1 at 6980.00)" in result.detail(5)


def test_a_nearer_stated_target_is_used(ready):
    result = ready.check(target="6985")
    assert result.record["verdict"] == "TRADE"
    assert result.record["sizing"]["target"] == "6985.00"
    assert result.record["target_from"] == "stated target, inside S1 at 6980.00"
    assert ready.check(target="6995").grades[5] == "FAIL"   # 8.75 pts against 4.75 is 1:1.84
    assert ready.check(target="7004").grades[5] == "FAIL"   # wrong side


def test_no_zone_in_the_path_is_unclear(desk):
    desk.at("08:00")
    desk.run("config set max_risk 50")
    desk.run("zone add 7010 7013 --id R1")
    result = desk.at("10:14").check()
    assert no_trade(result) and result.grades[5] == "UNCLEAR"
    assert "no zone is marked beyond the entry" in result.detail(5)


def test_a_zone_added_after_the_open_is_still_in_the_way(ready):
    ready.at("09:50").run("zone add 6990 6992 --id MID")
    result = ready.at("10:14").check()
    assert no_trade(result)
    assert "1:2.47 to first zone in the way: MID at 6992.00" in result.detail(5)


def test_removing_a_zone_during_the_session_does_not_move_the_target(ready):
    ready.at("08:10").run("zone add 6990 6992 --id MID")
    removed = ready.at("09:50").run("zone remove --id MID")
    assert "still counts as a level in the path" in removed.text
    assert no_trade(ready.at("10:14").check())


def test_a_zone_removed_before_the_open_is_gone(ready):
    ready.at("08:10").run("zone add 6990 6992 --id MID")
    ready.at("08:20").run("zone remove --id MID")
    assert ready.at("10:14").check().record["verdict"] == "TRADE"


def test_one_to_three_exactly_passes_and_one_tick_less_fails(desk):
    desk.at("08:00")
    desk.run("config set max_risk 50")
    desk.run("zone add 7010 7013 --id R1")
    desk.run("zone add 6985 6989.50 --id S1")   # 57 ticks below the entry: exactly 3 x 19
    exact = desk.at("10:14").check()
    assert exact.record["verdict"] == "TRADE" and exact.record["sizing"]["reward_ticks"] == 57
    assert "(1:3.00)" in exact.text
    desk.at("10:16").run("zone add 6989.50 6989.75 --id S2")   # its edge is one tick nearer: 56 ticks
    short = desk.at("10:20").check()
    assert no_trade(short) and "1:2.94 to first zone in the way: S2 at 6989.75" in short.detail(5)


# --- criterion 5: size ---------------------------------------------------------


def test_stop_too_wide_for_the_risk_cap(desk):
    result = desk.prepare(cap="20").at("10:14").check()
    assert result.headline == "NO TRADE — STOP TOO WIDE FOR RISK CAP"
    assert "4.75 pts is $23.75 per contract against a $20.00 cap" in result.detail(5)
    assert result.text.splitlines()[0] == "**NO TRADE — STOP TOO WIDE FOR RISK CAP**"


def test_no_cap_no_trade(desk):
    desk.at("08:00")
    desk.run("zone add 7010 7013 --id R1")
    desk.run("zone add 6976 6980 --id S1")
    result = desk.at("10:14").check()
    assert result.headline == "NO TRADE — RISK CAP NOT SET"
    assert result.grades[5] == "UNCLEAR"


def test_es_is_locked_until_the_last_phase(ready):
    assert ready.check(instrument="ES").headline == "NO TRADE — ES LOCKED"


def test_es_cannot_be_sized_under_the_plans_cap(desk):
    desk.at("08:00").run("config set phase LIVE_EMINI")
    result = desk.prepare().at("10:14").check(instrument="ES")
    assert result.headline == "NO TRADE — STOP TOO WIDE FOR RISK CAP"
    assert "$237.50 per contract" in result.detail(5)


def test_sizing_can_include_estimated_costs(ready):
    ready.at("08:30").run("config set size_includes_costs on")
    result = ready.at("10:14").check()
    assert result.headline == "TRADE VALID — SHORT 1 MES"   # $23.75 + $5.00 fits once in $50


def test_min_stop_and_max_contracts_options(ready):
    ready.at("08:30").run("config set max_contracts 1")
    held = ready.at("10:14").check()
    assert held.headline == "TRADE VALID — SHORT 1 MES"
    assert "size held to 1 by max_contracts" in held.detail(5)
    ready.at("10:15").run("config set min_stop_ticks 20")   # tightening applies at once
    tight = ready.at("10:16").check()
    assert no_trade(tight) and "the stop is 19 ticks; the minimum set is 20" in tight.detail(5)


# --- the window ----------------------------------------------------------------


@pytest.mark.parametrize("day, clock, headline", [
    ("2026-12-21", "09:29", "NO TRADE — OUTSIDE THE TRADING WINDOW"),
    ("2026-12-21", "11:30", "NO TRADE — OUTSIDE THE TRADING WINDOW"),
    ("2026-12-21", "13:00", "NO TRADE — OUTSIDE THE TRADING WINDOW"),
    ("2026-12-26", "10:00", "NO TRADE — NO SESSION TODAY"),
    ("2026-12-25", "10:00", "NO TRADE — NO SESSION TODAY"),
])
def test_outside_the_window_is_no_trade(desk, day, clock, headline):
    desk.prepare()
    result = desk.at(clock, day).check()
    assert result.headline == headline


def test_after_the_close_the_trader_is_told_to_stop(ready):
    result = ready.at("11:45").check()
    assert "Stop trading" in result.text


def test_the_first_and_last_minute_of_the_window_are_open(ready):
    assert ready.at("09:30").check().record["verdict"] == "TRADE"
    last = ready.at("11:29").check()
    assert last.record["verdict"] == "TRADE"
    assert "1 min left in the window" in last.advisories


# --- advisories ------------------------------------------------------------------


def test_costs_are_reported_against_the_risk(ready):
    result = ready.check()
    assert "estimated costs on a losing trade are $5.00 per contract, 21% of 1R" in result.advisories
    assert "after costs the ratio is about 1:4.00" in result.advisories


def test_a_tiny_stop_is_flagged_for_slippage(desk):
    desk.at("08:00")
    desk.run("config set max_risk 50")
    desk.run("zone add 7004 7006 --id R1")
    desk.run("zone add 6990 6994 --id S1")
    result = desk.at("10:14").check(
        impulse_to="7005", break_level="7003.50", shift_extreme="7002.50", swing="7003.25",
        trigger_open="7003.25", trigger_high="7003.25", trigger_low="7003", trigger_close="7003",
        entry="7002.75", stop="7003.50")
    # A three-tick stop sizes to 13 contracts under a $50 cap, and costs outweigh the risk.
    assert result.headline == "TRADE VALID — SHORT 13 MES"
    assert "one tick of slippage is 33% of the risk" in result.advisories
    assert "133% of 1R" in result.advisories


def test_the_cap_is_compared_with_the_balance(ready):
    ready.at("08:30").run("config set balance 2000")
    assert "the risk cap is 2.5% of the stated balance" in ready.at("10:14").check().advisories


def test_the_third_check_on_one_zone_is_flagged(ready):
    ready.check(c3="unclear")
    second = ready.at("10:16").check(c3="unclear")
    assert "rarely needs re-submitting" not in second.advisories
    third = ready.at("10:18").check()
    assert "this is check 3 for a short at R1 today" in third.advisories


def test_an_early_close_day_is_flagged(desk):
    desk.at("08:00", "2026-12-24")
    desk.run("config set max_risk 50")
    desk.run("zone add 7010 7013 --id R1")
    desk.run("zone add 6976 6980 --id S1")
    result = desk.at("10:14", "2026-12-24").check()
    assert result.record["verdict"] == "TRADE"
    assert "NYSE closes early today (Christmas Eve)" in result.advisories


# --- the market-hours form: bullets only, inside the word budget ---------------------


def words(text: str) -> int:
    return len(text.split())


def test_the_brief_verdict_carries_the_whole_trade_in_bullets(ready):
    valid = ready.check()
    lines = valid.brief.splitlines()
    assert lines[:7] == [
        "**TRADE VALID — SHORT 2 MES**",
        "- Checklist: 5 of 5 PASS, 1:5.00 to the target",
        "- Entry 7003.75 | Stop 7008.50 (4.75 pts) | Target 6980.00",
        "- Size 2 MES: $47.50 at risk, limit $50.00",
        "- Skip any fill past 7003.50",
        "- Place the hard stop with the entry order. No stop, no trade.",
        "- At +1R (6999.00): move the stop to entry",
    ]
    assert lines[-1] == f"- Check {valid.record['id']} | 0 of 2 trades taken today"
    assert all(line.startswith("- ") for line in lines[1:])
    assert words(valid.brief) <= BRIEF_WORD_BUDGET < MARKET_HOURS_WORD_LIMIT


def test_a_brief_refusal_names_what_failed(ready):
    refused = ready.check(c3="fail", c3_note="no lower high yet")
    assert refused.brief.splitlines()[:4] == [
        "**NO TRADE**",
        "- 3. Structure shift (1m): FAIL - no lower high yet",
        "- PASS: 1, 2, 4, 5",
        "- Do not take this trade.",
    ]
    late = ready.at("11:40").check()
    assert late.brief.splitlines()[:2] == [
        "**NO TRADE — OUTSIDE THE TRADING WINDOW**",
        "- BLOCKED: the window closed at 11:30 ET. Stop trading.",
    ]


def test_the_brief_stays_inside_the_budget_whatever_is_typed(ready):
    ready.at("08:05").run("config set balance 1000")
    ready.run('event add 10:20 "ISM Manufacturing"')
    ready.at("10:14")
    essay = " ".join(["because"] * 70)
    for _ in range(3):
        result = ready.check(c1="unclear", c1_note=essay, c2="unclear", c2_note=essay,
                             c3="fail", c3_note=essay, c4="unclear", c4_note=essay)
    lines = result.brief.splitlines()
    assert lines[0] == "**NO TRADE**" and "- Do not take this trade." in lines
    assert all(line.startswith("- ") for line in lines[1:])
    assert words(result.brief) <= BRIEF_WORD_BUDGET
    assert "more note(s) in the detail." in result.brief
    assert len(result.record["advisories"]) >= 3  # nothing is lost: the detail and the journal keep it all


def test_every_block_at_once_still_fits(ready):
    ready.at("08:05").run("config set contract MESH7")
    ready.run("config set weekly_trade_cap 2")
    ready.lose("10:14", "10:20")
    ready.lose("10:30", "10:40")
    ready.at("10:45").run("enter --unapproved --direction long --fill 6985.25 --contracts 1 --stop 6980.50")
    essay = " ".join(["because"] * 70)
    blocked = ready.at("10:00", day="2027-03-19").check(
        instrument="ES", c1="fail", c1_note=essay, c2="fail", c2_note=essay, c3="fail", c3_note=essay,
        c4="fail", c4_note=essay)
    assert len(blocked.record["blocks"]) >= 3
    assert words(blocked.brief) <= BRIEF_WORD_BUDGET
    lines = blocked.brief.splitlines()
    assert lines[0].startswith("**NO TRADE — ") and lines[1].startswith("- BLOCKED: ")
    assert "- Do not take this trade." in lines


def test_plain_output_leads_with_the_brief_then_the_detail(ready):
    out = io.StringIO()
    main(shlex.split(check_cmd(SHORT)) + ["--home", str(ready.home)], now=ready.now, out=out)
    brief, detail = out.getvalue().split("\n" + DETAIL_MARKER + "\n")
    assert brief.startswith("**TRADE VALID — SHORT 2 MES**\n- Checklist: 5 of 5 PASS")
    assert words(brief) <= BRIEF_WORD_BUDGET
    assert detail.startswith("**TRADE VALID — SHORT 2 MES**\n1. Extended morning move: PASS")
    assert "[journal +1: C-" in detail

    out = io.StringIO()
    main(["status", "--home", str(ready.home)], now=ready.now, out=out)
    assert DETAIL_MARKER not in out.getvalue()  # only a verdict has a brief form


def test_a_replay_brief_says_it_is_practice(ready):
    practice = ready.run(check_cmd(SHORT) + ' --replay --at "2026-12-18 10:14"')
    assert practice.brief.splitlines()[-1].startswith("- REPLAY practice, not a live approval | Check C-")


def test_the_brief_always_finishes_whatever_the_length_of_the_reasons():
    # A reason of nine words cannot be cut (eight words and "..." are nine), so
    # the cutting loop has to stop there instead of trying again for ever.
    from futures_copilot.checklist import Criterion, Decision, render_brief

    for length in range(1, 31):
        for block_count in range(0, 6):
            criteria = [Criterion(n, "UNCLEAR", " ".join(["word"] * length)) for n in range(1, 6)]
            decision = Decision(
                verdict="NO_TRADE", headline="NO TRADE", criteria=criteria, sizing=None, costs=None,
                blocks=[" ".join(["blocked"] * 12)] * block_count, target_from="",
                advisories=["a note of several words"] * 4, max_risk_cents=5000, phase="DEMO")
            with deadline(5):
                brief = render_brief(decision, "Check C-000000 | 2 of 2 trades taken today")
            assert brief.startswith("**NO TRADE**")
            assert "- Do not take this trade." in brief.splitlines()
            if block_count <= 1:
                assert words(brief) <= BRIEF_WORD_BUDGET


def test_a_check_after_a_locked_day_answers(desk):
    # The reviewer's case: two stopped trades, a third logged unapproved, then
    # a question about ES after the close. Every standing block is on, and five
    # nine-word reasons are left to fit.
    desk.prepare()
    for enter_at, exit_at in (("10:14", "10:20"), ("10:30", "10:40")):
        checked = desk.at(enter_at).check()
        desk.run(f"enter --check {checked.record['id']} --fill 7003.75")
        desk.at(exit_at).run("exit --price 7010.25 --reason stop --fees 2.48")
    desk.at("11:20").run("enter --unapproved --direction long --fill 6985.25 --contracts 1 --stop 6980.50")
    with deadline(10):
        asked = desk.at("11:45").run(check_cmd(SHORT, c1=None, c2=None, c3=None, c4=None) + " --instrument ES")
    assert asked.headline == "NO TRADE — OUTSIDE THE TRADING WINDOW"
    assert words(asked.brief) <= MARKET_HOURS_WORD_LIMIT
