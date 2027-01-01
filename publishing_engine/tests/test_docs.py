"""The documents are part of the product: every command they show must be one
the command line accepts, and what they promise must match the constants."""

import json
import re
import shlex
from pathlib import Path

import pytest

from publishing_engine import config, roles
from publishing_engine.__main__ import build_parser

PKG = Path(__file__).resolve().parents[1]
DOCS = [PKG / "README.md", PKG / "SPEC.md", PKG / "operator" / "OPERATOR.md"]


def _commands():
    out = []
    for doc in DOCS:
        for block in re.findall(r"```bash\n(.*?)```", doc.read_text("utf-8"), re.S):
            for line in block.splitlines():
                line = line.strip()
                if line.startswith("engine "):
                    out.append((doc.name, line[len("engine "):]))
    return out


@pytest.mark.parametrize("doc, command", _commands())
def test_every_documented_command_parses(doc, command):
    build_parser().parse_args(shlex.split(command))


def test_the_readme_shows_commands():
    assert len(_commands()) >= 25


def test_templates_are_valid():
    for name in ("trends.json", "analytics_tiktok.json", "receipt.json"):
        json.loads((PKG / "templates" / name).read_text("utf-8"))
    head = (PKG / "templates" / "claims.csv").read_text("utf-8").splitlines()[0]
    assert head == "property,claim,source,source_url,status"


def test_the_analytics_template_is_readable_by_the_engine(con):
    from publishing_engine import measure
    data = json.loads((PKG / "templates" / "analytics_tiktok.json").read_text())
    posts, days = measure.from_table(data)
    assert posts[0]["views"] == 1200 and posts[0]["full_watch_rate"] == 0.41
    assert days[0]["day"] == "2026-12-28" and days[0]["followers"] == 86


def test_the_spec_lists_every_role_and_job():
    spec = (PKG / "SPEC.md").read_text("utf-8")
    for r in roles.all_roles():
        assert r["name"] in spec, r["name"]
        for kind in r["owns"]:
            assert "`%s`" % kind in spec, kind


def test_the_documents_quote_the_real_numbers():
    spec = (PKG / "SPEC.md").read_text("utf-8")
    readme = (PKG / "README.md").read_text("utf-8")
    assert "threshold %d" % config.PUBLISH_THRESHOLD in spec
    assert "%d jobs" % config.TICK_MAX_JOBS in spec
    assert "%d minutes" % (config.TICK_BUDGET_SEC // 60) in spec
    assert "default 20" in spec and "CAP=20" in readme
    assert "needs %d measured videos" % config.MIN_POSTS_PER_ARM in spec
    assert "four attempts" in spec and config.JOB_MAX_ATTEMPTS == 4
    assert "more than %d%% from" % (config.NARRATOR_PACE_TOLERANCE * 100) in spec
    assert "waits up to %d seconds" % config.VOICESTUDIO_START_WAIT_SEC in spec
    assert config.VOICESTUDIO_DEFAULT_URL in spec
    assert "at most %d times" % config.NARRATOR_TUNE_ROUNDS in spec
    assert "within %d%% of the target" % (
        config.NARRATOR_TUNE_TOLERANCE * 100) in spec
    assert "between %.1f and %.1f" % config.VOICE_SPEED_RANGE in spec
    assert "newest %d" % config.REVIEW_KEEP in spec
    assert "newest %d" % config.REVIEW_KEEP in readme


def test_the_settings_example_holds_no_value_for_any_key():
    for line in (PKG / "engine.env.example").read_text("utf-8").splitlines():
        if re.match(r"^[A-Z_]*(KEY|TOKEN|USER_ID|BLOG_ID)=", line):
            assert line.endswith("="), line


def test_documents_avoid_machine_writing_tells():
    for doc in DOCS:
        low = doc.read_text("utf-8").lower()
        for tell in config.AI_TELLS:
            assert tell not in low, (doc.name, tell)
