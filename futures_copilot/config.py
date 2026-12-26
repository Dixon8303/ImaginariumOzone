"""Every number the engine enforces, in one place.

Three kinds of constant live here, and the difference matters:

PLAN         The trader's plan, verbatim. Change these only when the trader
             changes the plan.
RESOLUTION   The engine's reading where the plan is silent or ambiguous. The
             stricter reading unless the entry says otherwise, and then it
             says why. Each one is listed in PLAYBOOK.md so the trader can
             overrule it.
OPTION       A rule the plan does not contain. Off until the trader switches
             it on; until then it can only produce an advisory.
ASSUMPTION   A placeholder to calibrate against real statements (costs,
             slippage). Assumptions never decide a verdict under the default
             settings; they only feed advisories.

Never write one of these numbers inline in another module.
"""

from __future__ import annotations

from dataclasses import dataclass
from datetime import time
from decimal import Decimal
from fractions import Fraction

SCHEMA_VERSION = 1


@dataclass(frozen=True)
class Instrument:
    symbol: str
    name: str
    tick_size: Decimal  # index points per tick
    tick_value_cents: int  # dollars per tick per contract, in cents

    @property
    def ticks_per_point(self) -> int:
        return int(Decimal(1) / self.tick_size)

    @property
    def point_value_cents(self) -> int:
        return self.tick_value_cents * self.ticks_per_point


# --- PLAN -------------------------------------------------------------------

# "MES = $5 per point ($1.25 per tick). ES = $50 per point ($12.50 per tick)."
INSTRUMENTS = {
    "MES": Instrument("MES", "Micro E-mini S&P 500", Decimal("0.25"), 125),
    "ES": Instrument("ES", "E-mini S&P 500", Decimal("0.25"), 1250),
}
DEFAULT_INSTRUMENT = "MES"

# "MES during Phase 1-2; ES only after scaling milestones are met."
PHASES = ("DEMO", "LIVE_MICRO", "LIVE_EMINI")
DEFAULT_PHASE = "DEMO"
PHASE_INSTRUMENTS = {
    "DEMO": ("MES",),
    "LIVE_MICRO": ("MES",),
    "LIVE_EMINI": ("MES", "ES"),
}

# "Trading Window: 9:30 AM - 11:30 AM EST (6:30 AM - 8:30 AM PST) maximum."
# Held in the named zones so daylight saving is handled; the plan's "EST" and
# "PST" are read as New York time and Pacific time all year.
SESSION_TZ = "America/New_York"
OPERATOR_TZ = "America/Los_Angeles"
WINDOW_OPEN = time(9, 30)
WINDOW_CLOSE = time(11, 30)

# "REVERSALS ONLY. Reject all breakout and continuation trade ideas."
ALLOWED_SETUP = "reversal"
REJECTED_SETUPS = ("breakout", "continuation")

# "Minimum Risk-to-Reward: 1:3."
MIN_REWARD_TO_RISK = 3

# "Max 2 trades per day; hard stop for the day after 2 consecutive losses or
#  hitting -$[2x RISK]."
MAX_TRADES_PER_DAY = 2
MAX_CONSECUTIVE_LOSSES = 2
DAILY_LOSS_MULTIPLE = 2

# "Break-even rule: Move stop to entry once price reaches +1R."
BREAKEVEN_TRIGGER_R = 1

# "Frequency Expectation: 1 to 3 A+ setups per week."
WEEKLY_SETUPS_EXPECTED = (1, 3)

# "Be blunt, concise, and mechanical during market hours (bullet points only,
#  under 150 words)." The engine's own verdict stays well inside the limit, so
# the co-pilot can relay it whole and still have room for a line of its own.
MARKET_HOURS_WORD_LIMIT = 150
BRIEF_WORD_BUDGET = 120

# "Max Risk Per Trade: $[INSERT] (default $20-$50)." A range is not a value, so
# the engine holds no default: until the cap is set, nothing can be sized.
RISK_RANGE_HINT_CENTS = (2000, 5000)

# The first time the cap is written down during an open session it applies at
# once only if it sits inside the plan's own range. A first cap above that
# range, set while the market is moving, waits for the next session.
FIRST_CAP_IN_SESSION_MAX_CENTS = RISK_RANGE_HINT_CENTS[1]

# --- RESOLUTION -------------------------------------------------------------

# The plan says "exact stop distance" but not where the stop goes. The stop
# must sit beyond a piece of structure, by at least STOP_BUFFER_TICKS:
#   extreme  the high of the move (short) or its low (long): the widest stop
#   swing    the lower high (short) or higher low (long) that defines the shift
#   trigger  the far side of the trigger candle: the tightest stop
# Listed widest first; moving down the list relaxes the rule. The default is
# NOT the strictest reading: a $20-$50 cap on one MES contract is a 4 to 10
# point stop, which a stop beyond the extreme of the move rarely fits, so that
# reading would turn most setups into "stop too wide". Under `swing`, a stop
# inside the swing is a stop shrunk to fit the risk cap, and is refused.
STOP_ANCHORS = ("extreme", "swing", "trigger")
DEFAULT_STOP_ANCHOR = "swing"
STOP_BUFFER_TICKS = 1

# "Hard stop for the day after ... hitting -$[2x RISK]" is read as a ceiling,
# not a tripwire: the second trade of a day is sized against what is left of
# the daily limit, so a first loss that cost more than 1R (slippage, fees)
# shrinks the second trade rather than letting the day end beyond -2R.
DEFAULT_SIZE_TO_DAILY_LIMIT = True

# After 11:30 no new entry is allowed. An open trade is managed to its stop or
# target (the stop only tightens). Not the strictest reading: the stricter one,
# flat at 11:30, is the `flat_at_close` option. Minutes of grace before an exit
# after the close counts as held past it.
FLAT_AT_CLOSE_GRACE_MINUTES = 2

# "A break of its low (short) or high (long)": the entry is at least this many
# ticks beyond the trigger candle's extreme.
TRIGGER_BREAK_TICKS = 1

# A fill logged this many minutes after its check is flagged: the market the
# check approved may no longer be the market the trade was taken in.
CHECK_STALE_MINUTES = 10

# --- ADVISORY THRESHOLDS (never decide a verdict) ---------------------------

LATE_ENTRY_TICKS = 4  # entry this far past the trigger break
COST_DRAG_WARN = Fraction(1, 10)  # estimated round-trip cost above 10% of 1R
SLIPPAGE_SHARE_WARN = Fraction(1, 4)  # one tick is more than 25% of the stop
ZONE_COUNT_WARN = 6  # more active zones than this and price is always "at a zone"
ZONE_WIDTH_WARN_TICKS = 32  # a zone taller than 8 points is hard to call a level
RESUBMIT_WARN = 3  # this many checks on one zone and side in one session
PARABOLIC_HINT_R = 2  # open profit at which the trailing-stop reminder appears
WINDOW_ENDING_MINUTES = 15  # little time left for a 3R trade to work
RISK_OF_BALANCE_WARN = Fraction(2, 100)  # cap above 2% of the stated balance

# --- OPTION (off until switched on) -----------------------------------------

# PROPOSED news rule. The plan has none. Minutes before and after a registered
# release, by tier, in which a new entry is discouraged (advisory) or, with
# `news_blackout` on, refused. Tier 3 is listed and nothing more.
EVENT_WINDOWS = {1: (10, 15), 2: (5, 5), 3: (0, 0)}

# --- CONTRACTS ---------------------------------------------------------------

# Quarterly contract months and their exchange letter codes. A contract stops
# trading at 09:30 New York time on the third Friday of its month (the
# business day before, when that Friday is an exchange holiday).
CONTRACT_MONTH_CODES = {3: "H", 6: "M", 9: "U", 12: "Z"}
EXPIRY_TIME = time(9, 30)
# Days before the last trading day in which volume moves to the next contract.
# Covers both roll conventions (the Thursday eight days before, and the Monday
# of expiration week).
ROLL_WINDOW_DAYS = 8

# --- ASSUMPTION (calibrate against real statements) -------------------------

# Commission plus exchange, clearing and regulatory fees, per side, per
# contract. Deliberately on the high side of the retail range.
DEFAULT_COMMISSION_SIDE_CENTS = {"MES": 125, "ES": 300}
# Ticks lost on each stop-order fill (stop entries and stop-loss exits). Broker
# material puts ordinary conditions at 0 to 2 ticks; `stats` reports what the
# journal actually measured, and that number should replace this one.
DEFAULT_SLIPPAGE_TICKS = 1

# --- REVIEW -----------------------------------------------------------------

# Below the first number the statistics say nothing at all. Below the second, a
# positive average is still compatible with having no edge.
MIN_SAMPLE_FOR_READ = 30
MIN_SAMPLE_FOR_EDGE = 100
BOOTSTRAP_RESAMPLES = 4000
BOOTSTRAP_SEED = 20260101

# PROPOSED scaling milestones. The plan names "scaling milestones" without
# defining them, so these are a proposal, not canon.
#
# DEMO -> LIVE_MICRO asks for two samples, because thirty trades cannot show an
# edge (a trader with none is ahead after thirty about 46 times in 100):
#   replay   the tested sample: enough bar-replay trades for the lower bound
#            on expectancy to clear zero
#   forward  the real-clock demo trades: the rules followed, live, on data the
#            trader had not seen
# LIVE_MICRO -> LIVE_EMINI asks for the same statistics on real-money trades.
#
# The drawdown limits sit where a trader with a real +0.20R edge would reach
# them about one time in twenty (simulated with the break-even rule and no
# costs by tools/expectancy_sim.py: a 12R drawdown inside 30 trades about 5
# times in 100, a 20R drawdown inside 100 trades about 4 times in 100). A
# limit of 10R over 100 trades would fail that trader about half the time.
PROPOSED_MILESTONES = {
    "DEMO": {
        "next": "LIVE_MICRO",
        "min_trades": 30,
        "min_adherence": Fraction(9, 10),
        "max_drawdown_r": 12,
        "require_lower_bound_above_zero": False,
        "min_replay_trades": 100,
    },
    "LIVE_MICRO": {
        "next": "LIVE_EMINI",
        "min_trades": 100,
        "min_adherence": Fraction(95, 100),
        "max_drawdown_r": 20,
        "require_lower_bound_above_zero": True,
        "min_replay_trades": 0,
    },
}

GRADES = ("A", "B", "C")

# --- INPUT LIMITS (what the engine will read; not trading rules) -------------

# A clock time outside these years is refused. Nothing in the plan happens
# outside them, and date arithmetic near the ends of the calendar overflows.
CLOCK_YEARS = (1990, 2100)
# A price or an amount of money with this many digits or more before the point
# is a typing mistake, not a number to compute with.
MAX_NUMBER_DIGITS = 10
