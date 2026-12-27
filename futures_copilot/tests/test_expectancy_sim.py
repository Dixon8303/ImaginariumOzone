"""The evidence tool: the model behind the milestone numbers in PLAYBOOK.md."""

import io
import random
from contextlib import redirect_stdout

import pytest

from futures_copilot.tools import expectancy_sim as sim


def test_a_trader_with_no_edge_is_a_coin_flip_at_every_step():
    win, scratch, loss = sim.mix(0.0)
    assert win == pytest.approx(1 / 6)
    assert scratch == pytest.approx(1 / 3)
    assert loss == pytest.approx(1 / 2)


@pytest.mark.parametrize("edge", [0.0, 0.2, 0.3, 0.5])
def test_the_mix_adds_up_and_carries_the_stated_edge(edge):
    win, scratch, loss = sim.mix(edge)
    assert win + scratch + loss == pytest.approx(1)
    assert sim.WIN_R * win + sim.LOSS_R * loss == pytest.approx(edge)


def test_an_edge_the_payoff_shape_cannot_hold_is_refused():
    with pytest.raises(ValueError):
        sim.mix(2.5)
    with pytest.raises(ValueError):
        sim.mix(-1.0)


def test_spread_of_one_trade():
    # zero edge: 9/6 + 1/2 = 2.0 R squared
    assert sim.spread(0.0) == pytest.approx(2.0 ** 0.5)


def test_trades_needed_for_a_fifth_of_an_r():
    assert sim.trades_needed(0.2, 0.5) == 160
    assert sim.trades_needed(0.2, 0.8) == 365
    assert sim.trades_needed(0.5, 0.5) < sim.trades_needed(0.3, 0.5) < sim.trades_needed(0.2, 0.5)


def test_weeks_round_up():
    assert sim.weeks_at(160, 2) == 80
    assert sim.weeks_at(161, 2) == 81


def test_one_run_counts_drawdown_and_losing_runs():
    class Scripted:
        def __init__(self, draws):
            self.draws = iter(draws)

        def random(self):
            return next(self.draws)

    # win, loss, loss, scratch, loss with win 0.2, scratch 0.3
    total, drawdown, longest, squares = sim.one_run(5, 0.2, 0.3, Scripted([0.1, 0.9, 0.9, 0.3, 0.9]))
    assert total == 3 - 1 - 1 - 1
    assert drawdown == 3
    assert longest == 2  # the scratch ends the run
    assert squares == 9 + 1 + 1 + 1


def test_the_sample_table_is_repeatable_and_sane():
    rows = sim.sample_table((0.0, 0.2), (30,), 2000, random.Random(7))
    again = sim.sample_table((0.0, 0.2), (30,), 2000, random.Random(7))
    assert rows == again
    flat, edged = rows
    assert 0.35 < flat["ahead"] < 0.55  # no edge: ahead a little under half the time
    assert edged["ahead"] > flat["ahead"]
    assert edged["dd_median"] <= flat["dd_median"]
    assert flat["dd_p95"] >= flat["dd_p90"] >= flat["dd_median"]


def test_measured_power_agrees_with_the_formula():
    needed = sim.trades_needed(0.5, 0.5)
    power = sim.measured_power(0.5, needed, 3000, random.Random(11))
    assert 0.40 < power < 0.60


def test_no_drift_is_a_fair_walk():
    assert sim.hit_before(3, 1, 0.0) == pytest.approx(0.25)
    plain, with_rule = sim.breakeven_cost(0.0)
    assert plain == pytest.approx(0.0)
    assert with_rule == pytest.approx(0.0)


def test_the_breakeven_rule_keeps_about_two_thirds_under_constant_drift():
    for drift in (0.05, 0.1, 0.2):
        plain, with_rule = sim.breakeven_cost(drift)
        assert plain > with_rule > 0
        assert 0.6 < with_rule / plain < 0.72


def test_the_report_runs_and_names_its_three_sections():
    text = sim.report(200, 3)
    assert "1. What luck alone does" in text
    assert "2. Trades needed" in text
    assert "3. What the break-even rule costs" in text
    assert "160 trades for a 50% chance" in text
    assert "365 trades for an 80% chance" in text


def test_main_prints_the_report():
    out = io.StringIO()
    with redirect_stdout(out):
        assert sim.main(["--trials", "100", "--seed", "1"]) == 0
    assert "Payoff shape" in out.getvalue()


def test_main_refuses_a_sample_too_small_to_mean_anything(capsys):
    with pytest.raises(SystemExit):
        sim.main(["--trials", "5"])
    assert "--trials must be 100 or more" in capsys.readouterr().err
