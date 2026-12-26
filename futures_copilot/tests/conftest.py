"""Shared test tools.

Every test drives the real command line through `main()` with a temporary
journal folder and a clock the test controls, so the suite checks what the
operator actually gets.

The prices are made up. The standard short is the reversal used all through
the suite: resistance zone R1 7010-7013, price runs 6990 -> 7012, the prior
higher low 7006 breaks to a lower low 7003.50, a lower high forms at 7008.25,
and the trigger candle (7007.50 / 7008.00 / 7004.00 / 7004.25) breaks at
7003.75. Support zone S1 6976-6980 is the opposing zone.
"""

import contextlib
import io
import json
import shlex
import signal
from datetime import datetime, timezone
from zoneinfo import ZoneInfo

import pytest

from futures_copilot.cli import main

NY = ZoneInfo("America/New_York")


def et(text: str) -> datetime:
    """'2026-12-21 10:14' in New York time, as an aware UTC datetime."""
    return datetime.strptime(text, "%Y-%m-%d %H:%M").replace(tzinfo=NY).astimezone(timezone.utc)


class Result:
    def __init__(self, code: int, payload: dict):
        self.code = code
        self.text = payload["text"]
        self.written = payload["written"]
        self.brief = payload.get("brief", "")

    @property
    def record(self) -> dict:
        return self.written[-1]

    @property
    def headline(self) -> str:
        return self.record["headline"]

    @property
    def grades(self) -> dict:
        return {row["n"]: row["grade"] for row in self.record["criteria"]}

    def detail(self, number: int) -> str:
        return next(row["detail"] for row in self.record["criteria"] if row["n"] == number)

    @property
    def advisories(self) -> str:
        return " | ".join(self.record["advisories"])


class Desk:
    """A trader's desk: one journal folder and a clock."""

    DAY = "2026-12-21"  # a Monday with a normal session

    def __init__(self, home):
        self.home = home
        self.now = et(f"{self.DAY} 08:00")

    def at(self, clock: str, day: str = None) -> "Desk":
        self.now = et(f"{day or self.DAY} {clock}")
        return self

    def run(self, command: str, code: int = 0) -> Result:
        out = io.StringIO()
        rc = main(shlex.split(command) + ["--json"], now=self.now, out=out, home=self.home)
        raw = out.getvalue()
        payload = json.loads(raw) if raw.strip() else {"text": "", "written": []}
        assert rc == code, f"exit {rc}, wanted {code}: {payload['text']}"
        return Result(rc, payload)

    # the standard day -----------------------------------------------------

    def prepare(self, cap: str = "50") -> "Desk":
        """Before the open: set the cap and mark the two zones."""
        self.at("08:00")
        self.run(f"config set max_risk {cap}")
        self.run("zone add 7010 7013 --id R1 --label resistance")
        self.run("zone add 6976 6980 --id S1 --label support")
        return self

    def check(self, base: dict = None, **changes) -> Result:
        return self.run(check_cmd(base or SHORT, **changes))

    def take(self, clock: str = "10:14", base: dict = None, fill: str = None, **changes):
        """Run a check that must pass, and enter it. Returns (check, entry)."""
        self.at(clock)
        checked = self.check(base, **changes)
        assert checked.record["verdict"] == "TRADE", checked.text
        price = fill or checked.record["sizing"]["entry"]
        entered = self.run(f"enter --check {checked.record['id']} --fill {price}")
        return checked, entered

    def lose(self, clock: str = "10:14", exit_clock: str = "10:20", price: str = "7008.50", fees: str = None):
        """Take the standard short and stop it out."""
        _, entered = self.take(clock)
        self.at(exit_clock)
        extra = f" --fees {fees}" if fees else ""
        self.run(f"exit --price {price} --reason stop{extra}")
        return entered.record["trade_id"]


SHORT = dict(
    direction="short", zone="R1", impulse_from="6990", impulse_to="7012",
    break_level="7006", shift_extreme="7003.50", swing="7008.25",
    trigger_open="7007.50", trigger_high="7008", trigger_low="7004", trigger_close="7004.25",
    entry="7003.75", stop="7008.50", c1="pass", c2="pass", c3="pass", c4="pass",
)

# The mirror image: price falls 7000 -> 6977 into S1, the prior lower high 6983
# breaks to a higher high 6985.50, a higher low forms at 6980.75.
LONG = dict(
    direction="long", zone="S1", impulse_from="7000", impulse_to="6977",
    break_level="6983", shift_extreme="6985.50", swing="6980.75",
    trigger_open="6981.50", trigger_high="6985", trigger_low="6981", trigger_close="6984.75",
    entry="6985.25", stop="6980.50", c1="pass", c2="pass", c3="pass", c4="pass",
)


def check_cmd(base: dict, **changes) -> str:
    """The `check` command for a setup. A value of None drops that argument."""
    args = dict(base)
    args.update(changes)
    parts = ["check"]
    for key, value in args.items():
        if value is None:
            continue
        parts += ["--" + key.replace("_", "-"), str(value)]
    return shlex.join(parts)


@pytest.fixture
def desk(tmp_path) -> Desk:
    return Desk(tmp_path / "home")


@pytest.fixture
def ready(desk) -> Desk:
    """The standard day, prepared before the open, clock at 10:14."""
    return desk.prepare().at("10:14")


@contextlib.contextmanager
def deadline(seconds: int = 10):
    """Fail, rather than hang, when the code inside does not finish in time.
    Where the system has no alarm signal the code simply runs."""
    alarm = getattr(signal, "SIGALRM", None)
    if alarm is None:
        yield
        return

    def stuck(signum, frame):
        raise AssertionError(f"did not finish within {seconds} s")

    previous = signal.signal(alarm, stuck)
    signal.alarm(seconds)
    try:
        yield
    finally:
        signal.alarm(0)
        signal.signal(alarm, previous)
