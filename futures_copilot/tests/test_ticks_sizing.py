"""Exact arithmetic: prices in ticks, money in cents, the plan's sizing formula."""

from fractions import Fraction

import pytest

from futures_copilot.config import INSTRUMENTS
from futures_copilot.sizing import compute, estimate_costs, favour
from futures_copilot.ticks import PriceError, price_str, r_str, ratio_floor, to_ticks, usd_str, usd_to_cents

MES, ES = INSTRUMENTS["MES"], INSTRUMENTS["ES"]


def test_contract_values_match_the_plan():
    # "MES = $5 per point ($1.25 per tick). ES = $50 per point ($12.50 per tick)."
    assert (MES.point_value_cents, MES.tick_value_cents) == (500, 125)
    assert (ES.point_value_cents, ES.tick_value_cents) == (5000, 1250)
    assert MES.ticks_per_point == ES.ticks_per_point == 4


@pytest.mark.parametrize("text, ticks", [("7003.75", 28015), ("7,003.75", 28015), (7004, 28016), ("0.25", 1)])
def test_prices_on_the_grid(text, ticks):
    assert to_ticks(text, MES) == ticks
    assert price_str(ticks, MES) == f"{ticks / 4:.2f}"


@pytest.mark.parametrize("bad", ["7003.80", "7003.1", "0", "-7003", "abc", "", "nan", "inf"])
def test_prices_off_the_grid_are_refused(bad):
    with pytest.raises(PriceError):
        to_ticks(bad, MES)


def test_money_is_whole_cents():
    assert usd_to_cents("50") == 5000
    assert usd_to_cents("$1,250.50") == 125050
    with pytest.raises(PriceError):
        usd_to_cents("0.005")
    assert usd_str(-4000) == "-$40.00"
    assert usd_str(125000) == "$1,250.00"


def test_a_ratio_is_cut_down_never_rounded_up():
    assert ratio_floor(Fraction(2999, 1000)) == "2.99"
    assert ratio_floor(Fraction(3)) == "3.00"
    assert ratio_floor(Fraction(101, 34)) == "2.97"


def test_r_multiples_carry_a_sign():
    assert r_str(Fraction(3, 2)) == "+1.50R"
    assert r_str(Fraction(-1)) == "-1.00R"
    assert r_str(Fraction(0)) == "+0.00R"
    assert r_str(Fraction(-1, 1000)) == "+0.00R"  # rounds to nothing: no minus sign on zero


# Contracts = floor(Max_Dollar_Risk / (Stop_Distance_Points * Point_Value))
@pytest.mark.parametrize("inst, cap, stop_ticks, contracts", [
    (MES, 2000, 16, 1), (MES, 2000, 17, 0),
    (MES, 5000, 40, 1), (MES, 5000, 41, 0), (MES, 5000, 13, 3), (MES, 5000, 19, 2),
    (ES, 5000, 4, 1), (ES, 5000, 5, 0),
    (ES, 2000, 1, 1), (ES, 2000, 2, 0),
])
def test_contract_count_at_the_boundaries(inst, cap, stop_ticks, contracts):
    entry = to_ticks("7000", inst)
    short = compute(inst, "short", entry, entry + stop_ticks, None, cap)
    long = compute(inst, "long", entry, entry - stop_ticks, None, cap)
    assert short.contracts == long.contracts == contracts
    assert short.total_risk_cents == contracts * stop_ticks * inst.tick_value_cents
    assert short.total_risk_cents <= cap


@pytest.mark.parametrize("reward, stop, meets", [(101, 34, False), (102, 34, True), (57, 19, True), (56, 19, False)])
def test_one_to_three_is_exact(reward, stop, meets):
    entry = to_ticks("7000", MES)
    short = compute(MES, "short", entry, entry + stop, entry - reward, 5000)
    long = compute(MES, "long", entry, entry - stop, entry + reward, 5000)
    assert short.meets_minimum is meets and long.meets_minimum is meets
    assert short.reward_to_risk == Fraction(reward, stop)


def test_the_stop_must_be_on_the_losing_side():
    entry = to_ticks("7000", MES)
    with pytest.raises(ValueError):
        compute(MES, "short", entry, entry - 4, None, 5000)
    with pytest.raises(ValueError):
        compute(MES, "long", entry, entry, None, 5000)


def test_r_levels():
    entry = to_ticks("7003.75", MES)
    short = compute(MES, "short", entry, to_ticks("7008.50", MES), None, 5000)
    assert [price_str(short.level(n), MES) for n in (1, 2, 3)] == ["6999.00", "6994.25", "6989.50"]
    long = compute(MES, "long", entry, to_ticks("6999.00", MES), None, 5000)
    assert price_str(long.level(3), MES) == "7018.00"


def test_no_cap_means_no_contracts():
    entry = to_ticks("7000", MES)
    assert compute(MES, "short", entry, entry + 8, None, None).contracts == 0
    assert compute(MES, "short", entry, entry + 8, None, 0).contracts == 0


def test_costs_inside_the_risk_shrink_the_size():
    entry = to_ticks("7003.75", MES)
    stop = to_ticks("7008.50", MES)
    assert compute(MES, "short", entry, stop, None, 5000).contracts == 2
    assert compute(MES, "short", entry, stop, None, 5000, cost_in_risk_cents=500).contracts == 1


def test_cost_estimate():
    entry = to_ticks("7003.75", MES)
    sizing = compute(MES, "short", entry, to_ticks("7008.50", MES), to_ticks("6980", MES), 5000)
    costs = estimate_costs(MES, sizing, commission_side_cents=125, slippage_ticks=1)
    assert costs.win_cents == 375  # two sides of commission, one slipped stop-entry fill
    assert costs.loss_cents == 500  # two sides, and both fills are stop orders
    assert costs.share_of_r == Fraction(500, 2375)
    assert costs.net_reward_to_risk == Fraction(95 * 125 - 375, 2375 + 500)


def test_favour_axis():
    assert favour("long", 10) == 10
    assert favour("short", 10) == -10
