"""The documents are part of the product.

The plan block in PLAYBOOK.md is canon and must not drift. Every command the
documents show must be one the command line accepts, and the sample answers
must be the engine's real answers.
"""

import hashlib
import re
import shlex
from pathlib import Path

import pytest

from futures_copilot import config
from futures_copilot.cli import COMMANDS, DETAIL_MARKER, build_parser
from futures_copilot.tools import expectancy_sim

from .conftest import SHORT, Desk

PACKAGE = Path(__file__).resolve().parents[1]
REPO = PACKAGE.parent
PLAYBOOK = PACKAGE / "PLAYBOOK.md"
README = PACKAGE / "README.md"
SKILL = REPO / ".claude" / "skills" / "futures-copilot" / "SKILL.md"
DOCS = (PLAYBOOK, README, SKILL)

# The trader's plan, exactly as written. A change to the plan is a deliberate
# act: edit the block in PLAYBOOK.md and this fingerprint together.
PLAN_SHA256 = "c4c3d756b2c383e4bdde32b7320db88d21695fb3f52c20b1414b69dd203ed858"

PREFIX = "python3 -m futures_copilot "


def plan_block() -> str:
    text = PLAYBOOK.read_text(encoding="utf-8")
    match = re.search(r"## 1\. The plan\n.*?```text\n(.*?)\n```", text, re.S)
    assert match, "PLAYBOOK.md has lost its plan block"
    return match.group(1)


def shown_commands(path: Path):
    """Every engine command a document shows: lines of code blocks that start
    with the full command, and inline code that starts with a command name
    and has arguments."""
    text = path.read_text(encoding="utf-8")
    found = []
    for line in text.splitlines():
        stripped = line.strip()
        if stripped.startswith(PREFIX):
            found.append(stripped[len(PREFIX):])
    prose = re.sub(r"```.*?```", "", text, flags=re.S)
    for span in re.findall(r"`([^`\n]+)`", prose):
        if span.startswith(PREFIX):
            span = span[len(PREFIX):]
        words = span.split()
        if len(words) > 1 and words[0] in COMMANDS:
            found.append(span)
    return found


# --- canon ------------------------------------------------------------------


def test_the_plan_block_is_word_for_word():
    assert hashlib.sha256(plan_block().encode("utf-8")).hexdigest() == PLAN_SHA256


def test_the_engines_numbers_are_the_plans_numbers():
    plan = plan_block()
    assert "9:30 AM - 11:30 AM EST" in plan
    assert (config.WINDOW_OPEN.hour, config.WINDOW_OPEN.minute) == (9, 30)
    assert (config.WINDOW_CLOSE.hour, config.WINDOW_CLOSE.minute) == (11, 30)
    assert "Minimum Risk-to-Reward: 1:3" in plan and config.MIN_REWARD_TO_RISK == 3
    assert "Max 2 trades per day" in plan and config.MAX_TRADES_PER_DAY == 2
    assert "2 consecutive losses" in plan and config.MAX_CONSECUTIVE_LOSSES == 2
    assert "-$[2x RISK]" in plan and config.DAILY_LOSS_MULTIPLE == 2
    assert "MES = $5 per point ($1.25 per tick)" in plan
    assert config.INSTRUMENTS["MES"].point_value_cents == 500
    assert config.INSTRUMENTS["MES"].tick_value_cents == 125
    assert "ES = $50 per point ($12.50 per tick)" in plan
    assert config.INSTRUMENTS["ES"].point_value_cents == 5000
    assert config.INSTRUMENTS["ES"].tick_value_cents == 1250
    assert "Move stop to entry once price reaches +1R" in plan and config.BREAKEVEN_TRIGGER_R == 1
    assert "under 150 words" in plan and config.MARKET_HOURS_WORD_LIMIT == 150
    assert "1 to 3 A+ setups per week" in plan and config.WEEKLY_SETUPS_EXPECTED == (1, 3)
    assert "default $20-$50" in plan and config.RISK_RANGE_HINT_CENTS == (2000, 5000)
    assert "REVERSALS ONLY" in plan and config.ALLOWED_SETUP == "reversal"


# --- commands ---------------------------------------------------------------


@pytest.mark.parametrize("path", DOCS, ids=lambda path: path.name)
def test_every_command_a_document_shows_is_accepted(path):
    commands = shown_commands(path)
    assert len(commands) >= 10, f"{path.name} shows almost no commands: has the format changed?"
    parser = build_parser()
    for command in commands:
        try:
            parser.parse_args(shlex.split(command))
        except SystemExit:
            pytest.fail(f"{path.name} shows a command the engine rejects: {command}")


def test_the_settings_the_documents_name_exist():
    from futures_copilot.state import SETTING_FIELDS

    for path in DOCS:
        for command in shown_commands(path):
            words = shlex.split(command)
            if words[:2] == ["config", "set"] and len(words) > 2:
                assert words[2] in SETTING_FIELDS, f"{path.name}: unknown setting in {command}"


def test_each_document_uses_the_marker_the_engine_prints():
    for path in (PLAYBOOK, SKILL):
        assert DETAIL_MARKER in path.read_text(encoding="utf-8"), path.name


# --- sample answers ---------------------------------------------------------


def sample_blocks():
    text = README.read_text(encoding="utf-8")
    return [block for block in re.findall(r"```text\n(.*?)\n```", text, re.S) if block.startswith("**")]


def lines_without_ids(block: str):
    return [line for line in block.splitlines() if not line.startswith("- Check C-")]


def test_the_readme_shows_the_engines_real_answers(tmp_path):
    valid, refused = sample_blocks()
    desk = Desk(tmp_path).prepare("40").at("10:14")  # the cap the README's first step sets
    assert lines_without_ids(desk.check().brief) == lines_without_ids(valid)
    assert lines_without_ids(desk.check(stop="7016").brief) == lines_without_ids(refused)


def test_the_readme_setup_message_is_the_standard_short():
    text = README.read_text(encoding="utf-8")
    for price in (SHORT["impulse_from"], SHORT["impulse_to"], SHORT["break_level"], SHORT["shift_extreme"],
                  SHORT["swing"], SHORT["entry"], SHORT["stop"]):
        assert price in text


# --- the skill --------------------------------------------------------------


def test_the_skill_file_is_loadable_and_points_at_the_playbook():
    text = SKILL.read_text(encoding="utf-8")
    assert text.startswith("---\n")
    header = text.split("---\n")[1]
    assert re.search(r"^name: futures-copilot$", header, re.M)
    description = re.search(r"^description: (.+)$", header, re.M)
    assert description and len(description.group(1)) > 60
    assert "futures_copilot/PLAYBOOK.md" in text
    assert len(text.splitlines()) < 500


# --- the evidence -----------------------------------------------------------


def test_the_playbook_quotes_the_sample_sizes_the_tool_computes():
    text = PLAYBOOK.read_text(encoding="utf-8")
    assert f"{expectancy_sim.trades_needed(0.2, 0.5)} for an even chance" in text
    assert f"{expectancy_sim.trades_needed(0.2, 0.8)} for four chances in five" in text
    assert f"{expectancy_sim.trades_needed(0.5, 0.5)} trades for an even chance" in text
    assert f"{expectancy_sim.trades_needed(0.5, 0.8)} for four in five" in text


def test_the_playbook_states_the_milestones_the_engine_applies():
    text = PLAYBOOK.read_text(encoding="utf-8")
    demo, micro = config.PROPOSED_MILESTONES["DEMO"], config.PROPOSED_MILESTONES["LIVE_MICRO"]
    assert f"{demo['min_replay_trades']} replay trades" in text
    assert f"{demo['min_trades']} demo trades" in text
    assert f"no drawdown past {demo['max_drawdown_r']}R" in text
    assert f"{micro['min_trades']} live trades" in text
    assert f"no drawdown past {micro['max_drawdown_r']}R" in text
    assert f"{int(demo['min_adherence'] * 100)}% or better" in text
    assert f"{int(micro['min_adherence'] * 100)}% or better" in text


def test_the_cost_table_in_the_playbook_is_the_engines_arithmetic(tmp_path):
    text = PLAYBOOK.read_text(encoding="utf-8")
    desk = Desk(tmp_path)
    for points, share in ((2, 50), (4, 25), (6, 16), (8, 12), (10, 10)):
        shown = desk.run(f"size --entry 7000 --stop {7000 + points} --target {7000 - 3 * points} --risk 50").text
        assert f"$5.00 on a loss ({share}% of 1R)" in shown
        assert re.search(rf"\| {points} points \| \${points * 5} \| \$5\.00 \| {share}% \|", text), points
