# Pre-registered hypotheses

Claims written down **before** the data that will judge them exists.

Why this file exists: the project has spent every clean historical
sample it had. 2021–2026 chose the thresholds. 2025–2026 was consulted
across six rounds. 2006–2020 was spent on the H20 holdout. Nothing
historical is virgin any more, so the only honest test left is
**forward** — results from paper trading and live sessions that have
not happened yet.

Entries come in two kinds. **FWD-*** await data that does not exist
yet. **H-*** can run on history the moment they are written — they live
here because writing the parameters down BEFORE the first run is what
makes a test on already-glimpsed data honest. For those, the commit
that registers the entry must land BEFORE the commit that implements
the study; git history is the timestamp.

A hypothesis recorded here is frozen. The threshold, the direction, the
success criterion, and the minimum sample are all fixed now, in
advance, so that a later reader cannot mistake a reshaped claim for a
confirmed one. If the forward data disagrees, the entry is marked
FAILED and stays in the file.

---

## FWD-1 — Score-8 setups underperform

**Registered:** 2026-08-23, after the H20 holdout.

**Claim.** Among RS-02 signals that pass full doctrine, those with a §32
opportunity score of exactly **8** have negative expectancy, while
scores of 9 and 10 are positive.

**Where it came from.** The §32 score FAILED its pre-registered holdout
test — it did not rise monotonically across all four buckets, because
the `<=7` bucket sits above the `8` bucket. That failure stands and is
not being relitigated. But one sub-pattern repeated in all three
samples measured:

| Sample | score <=7 | score 8 | score 9 | score 10 |
|---|---|---|---|---|
| Guarded train (2006–2024, n=478) | −0.040R | **−0.133R** | +0.143R | +0.226R |
| Guarded test (2025–2026, n=48) | −0.097R¹ | **−0.335R**¹ | −0.200R | +0.723R |
| Virgin holdout (2006–2020, n=376) | +0.028R | **−0.152R** | +0.115R | +0.165R |

¹ n=1 and n=4 — reported for completeness, worth nothing on their own.

Score 8 is negative in every sample. **This is an observation, not a
finding**: it was noticed after the fact, the samples overlap (the
holdout is a subset of guarded train), and no clean historical data
remains to test it. Hence forward registration.

**Success criterion, fixed now.** Over forward paper/live RS-02 trades:

- **CONFIRMED** if, at **n ≥ 40 score-8 trades**, score-8 expectancy is
  negative AND at least 0.15R below the expectancy of score 9–10 trades
  over the same period.
- **FAILED** if at that sample size score-8 expectancy is positive, or
  within 0.05R of the 9–10 group.
- **INCONCLUSIVE** below n = 40. No verdict before then, regardless of
  how the numbers look. At roughly 25 signals a year across the
  universe with maybe a third scoring 8, this needs several years — it
  is a slow test and that is the honest cost of having spent the
  historical samples.

**What may NOT be done with it.** Nothing acts on the score until
CONFIRMED. `OpenPosition.score` is recorded so the pairing accumulates;
no code reads it to size, gate, rank, or skip. If it is ever confirmed,
the permitted use is **sizing** (weight down score-8 risk), never
gating — the holdout showed that gating to high scores raises the
average while cutting total return, which is the H5 failure.

**Status:** OPEN — awaiting forward data.

---

## FWD-2 — The 2% gap cliff persists forward

**Registered:** 2026-08-23, alongside the H15a adoption recommendation.

**Claim.** RS-02 fills whose open gaps **more than 2%** above the signal
close have negative expectancy, while fills gapping 0–2% do not.

**Where it came from.** H15a passed the H20 holdout on data disjoint
from the window that chose its 2% threshold (2006–2020 vs 2021–2026):
expectancy +0.021R and total +6.84R over 9 cancelled fills. The 2%+
bucket was negative in every window measured:

| Window | n | expectancy |
|---|---|---|
| Guarded train 2006–2024 | 25 | −0.248R |
| Guarded test 2025–2026 | 7 | −0.023R |
| Virgin holdout 2006–2020 | 21 | −0.209R |

**The caveat that travels with it.** The registered shape was a
**steady decline** across gap buckets. What appears is a **cliff**:
moderate gaps (0–1%, 1–2%) are fine or better, and only the 2%+ bucket
is negative. A threshold effect is a different claim from the one
registered. H15a is recommended on the strength of the direction, the
disjoint-sample confirmation, and the execution-cost mechanism — not on
the shape, which did not match.

**Success criterion, fixed now.** Over forward sessions, at **n ≥ 25
cancelled orders**: CONFIRMED if the cancelled set would have averaged
below −0.10R; FAILED if it would have averaged above +0.05R. Cancelled
orders must be logged with the R they would have produced, or this
cannot be judged.

**Status:** OPEN — awaiting forward data. Adoption of the cancellation
rule itself is the operator's decision and does not depend on this
entry; this entry checks whether the rule keeps earning its place.

---

## FWD-3 — Fundamental quality and long-call outcomes

**Registered:** 2026-08-26, after the operator asked for options entries
that combine momentum, trend, and fundamentals with "institutional
sensibility."

**Claim.** Among autonomous paper long-call entries (`run_option_cycle`),
positions opened on an underlying that is **trailing-profitable**
(`mve.fundamentals.trailing_net_income` positive over the last four
quarters known as of entry, point-in-time safe on the SEC `filed` date)
realize a higher option-level R multiple (realized P&L / premium paid)
than positions opened on an underlying that is not profitable, or whose
profitability is unknown.

**Where it came from, and why it is not H10 again.** H10 (2026-08-23
combination study, `RESEARCH_LOG.md`) tested a similar-sounding idea —
gating RS-02 STOCK entries on the same trailing-profitability check —
and it FAILED clearly: it removed 163 profitable stock trades worth
+20.58R, one of the two worst filters in that round. **That result
stands and is not being relitigated (LAW 20).** But it measured the
underlying's bounded, stop-defined R. A long call has a different
payoff: it can lose its entire premium to time decay or an underwhelming
move even when the stock's own stop never triggers, and an unconvincing
("story", not earnings) breakout can see its IV contract on top of that
— a failure mode invisible to stock-only R math. Whether the
underlying's fundamental quality discriminates between OPTION outcomes
specifically is a different mechanism on different data, not a rerun of
a closed hypothesis.

**No parameter is fitted.** The profitability test reuses
`is_profitable`/`trailing_net_income` exactly as H10 coded them — no new
threshold tuned to make this presentable.

**No historical test is possible.** Historical option chains are paid
data this project does not have (`paper/option_costs.py`, 2026-08-23).
This can only accumulate forward, one real paper fill at a time — the
same reason FWD-1 and FWD-2 exist.

**Recording mechanism, live today.** Every autonomous paper option entry
tags its ledger record with `fundamental_net_income` — the raw trailing
four-quarter sum, or `null` when unknown (`paper/daily.py ::
run_option_cycle`). Nothing reads this tag to gate, size, or rank
anything; it exists only so the pairing accumulates, exactly like
`OpenPosition.score` under FWD-1.

**Success criterion, fixed now.** Judged only once at least **15 CLOSED
autonomous option trades** exist in EACH of the profitable and
not-profitable/unknown buckets (lower than FWD-1's 40, because option
entries are rarer than stock signals — they must also clear DTE/delta/
spread/open-interest eligibility on top of the RS-02 signal itself):

- **CONFIRMED** if the profitable bucket's mean option R (realized P&L /
  premium paid) is positive AND at least 0.25R above the
  not-profitable/unknown bucket.
- **FAILED** if the two buckets are within 0.10R of each other, or the
  not-profitable bucket is higher.
- **INCONCLUSIVE** below 15 trades in either bucket, regardless of how
  the numbers look.

**What may NOT be done with it.** Nothing gates or sizes on this tag
until CONFIRMED. If confirmed, the only permitted use is **sizing**
(e.g. trimming `contracts_to_buy` on unprofitable-underlying entries),
never an outright entry gate — H10's own failure mode was gating, and
the stock-side lesson (H-22, H5: concentrating on "better" setups can
cut total edge even while raising the average) is exactly the trap a
hard gate would repeat here.

**Status:** OPEN — recording began 2026-08-26, awaiting forward fills.

---

## FWD-4 — LLM panel ratings discriminate forward outcomes

**Registered:** 2026-09-26, after the operator supplied a summary of the
"Trading Agents" framework (`TauricResearch/TradingAgents`, via a Miles
Deutscher video of 2026-09-21): a twelve-agent LLM pipeline — analysts,
researchers, a trader, risk management, a portfolio manager — that emits
a Buy / Hold / Sell rating per ticker.

**What is registered, and what is not.** The framework is an
*architecture*, not a strategy: it has no threshold to freeze, no entry
trigger, no stop, no target. An architecture makes no falsifiable
prediction, so there is nothing in it to test directly. What IS testable
is the only claim it implicitly makes — **that its ratings carry
information.** That claim, and nothing else here, is what this entry
registers.

**Claim.** Among live-`UNIVERSE` tickers rated by the panel, forward
20-trading-day return measured as **excess over SPY** orders
**BUY > HOLD > SELL**, and the BUY bucket's mean excess is positive.

Excess-over-SPY rather than raw return, deliberately: in a rising tape
every bucket is positive and a raw-return criterion would confirm a
panel that only discriminates market direction — which the benchmark
already gives away for free.

**Why this is FWD and not H-\*, for two reasons that no sample size
fixes.**

First, **training-data look-ahead, which is fatal to any historical
test.** Judging the panel on history means asking a model about past
dates whose outcomes are already in its weights. Ask about a ticker on a
date before its earnings gap and the model knows what the gap did. This
is LAW 11 contamination located in the *parameters*, not the data
pipeline — so no point-in-time discipline removes it, and unlike a
vendor's restated field it cannot be audited. Every historical backtest
of an LLM analyst inside its training cutoff is worthless at any sample
size and any API spend. The H-* kind is therefore unavailable here, for
the same reason FWD-3 exists: the data that could judge it does not
exist yet.

Second, **non-determinism.** Every H-* study in this file is a
deterministic function of bars — rerun H-28 and the trades are
identical. Rerun a twelve-agent panel and they are not. A criterion
cannot be applied to a quantity that changes when it is measured twice,
which is what Gate 0 exists to establish.

### Gate 0 — rating reproducibility, measured BEFORE any outcome

No outcome may be scored until this is measured, because a criterion on
an unstable rating is arithmetic on noise:

- Each rated ticker-date is run **k = 5** times on identical inputs.
- A ticker-date is **unstable** if the modal rating holds in fewer than
  4 of 5 runs.
- If **more than 20%** of ticker-dates are unstable, the panel is not a
  rule set. The entry then closes **INCONCLUSIVE on reproducibility** —
  not FAILED, because an unmeasurable claim has not been disproven.
- Every run records the **model ID and temperature**. A model change
  mid-accrual changes the instrument: it is disclosed, and buckets are
  never pooled across a change without saying so.

### Recording mechanism

Ratings are logged **at issue time** — timestamp, model ID, temperature,
the inputs supplied, and the rating — before the outcome window opens.
Nothing reads a rating to gate, size, rank, or skip anything. It exists
only so the pairing accumulates, exactly as `OpenPosition.score` does
under FWD-1 and `fundamental_net_income` under FWD-3.

The 20-trading-day horizon is frozen now so it cannot later be chosen to
suit the results.

**Success criterion, fixed now.** Judged only once at least **30 CLOSED
rating-windows** exist in EACH of the BUY and SELL buckets (HOLD takes
whatever it takes), and only after Gate 0 is satisfied:

- **CONFIRMED** if mean SPY-excess return orders BUY > HOLD > SELL, AND
  the BUY bucket's mean excess is positive, AND the BUY − SELL spread is
  **>= 2.0 percentage points**.
- **FAILED** if the ordering is violated, or BUY's mean excess is <= 0,
  or the BUY − SELL spread is **< 1.0 percentage point**.
- **INCONCLUSIVE** below 30 closed windows in either bucket, or with
  Gate 0 unmet, regardless of how the numbers look.

The deliberate no-verdict band between 1.0 and 2.0 points mirrors
FWD-1's structure: a result that is neither clearly informative nor
clearly empty earns no verdict rather than a convenient one.

This is a slow test and that is its honest cost. At roughly $1–2 per
panel run and a 20-day horizon, 30 closed BUY windows is months of
accrual, not weeks.

**What may NOT be done with it — and one part of this is permanent.**
Nothing acts on a panel rating until CONFIRMED: no gating, no sizing,
no ranking, no skipping.

**The autonomous-execution tier is not a roadmap item, now or after a
CONFIRMED verdict.** LAW 17 — *the learning engine may propose; it may
not silently alter production* — describes an LLM panel exactly: it is a
proposer by construction. So even confirmed, the only permitted use is a
**recorded proposal the operator reads**, never an execution path. §67
(Production Release Gate) and §65 (human acknowledgment to re-arm live
transmission) apply on top, and `CLAUDE.md`'s co-pilot rule already
requires the operator's explicit word per trade session.

Recorded so it cannot be quietly inherited: the framework's suggested
"maximum 10% cash per position" is **looser** than HoneyDrip's hard 5%
position cap and the 1% risk budget this program sizes against. The
tighter constraint governs. A new component may not relax an existing
guardrail by arriving with its own.

The framework's Level 1 (manual morning read) and Level 2 (scheduled
report pushed to a phone) need no registration at all — no capital is at
risk and neither makes an edge claim. Level 2 substantially duplicates
the HoneyDrip daily brief already on `main`.

**Status:** OPEN — awaiting forward data. Recording is NOT yet wired;
accrual begins when it is, and the start date is recorded here then.

---

## H-32 — A stop no closer than two ATRs: fewer stop-outs, more per trade?

**Registered:** 2026-12-12, BEFORE any stop-floor code or run exists.
H-30, H-31 and H-32 are registered in one commit, which precedes the
implementation commit; git history is the timestamp. H-30 defines the
terms this entry uses (live population, fixed test years, CR1 standard
error, paired trades, the time-adjusted difference, judged windows);
H-31 defines the continuous window design.

**Provenance.** The operator asked for trading "without stops being hit
all the time". In the first 24 paper trades the stops were not being
hit. On the evidence so far they were not there after the entry day:
RESEARCH_LOG 2026-12-10 infers this from prices and hold lengths, and
the order audit that would confirm it has not yet been committed. The
stops are live now, and the doctrine places them close. The stop is the
lower of the 5-bar swing low and 0.99 x the signal close, so it can sit
as little as 1% under the price; in the backtest a fill within 0.5% of
it is skipped as a suspected bad bar (`MIN_R_DENOM_FRAC`; live has no
such guard). On a stock whose ordinary day moves 2-3%, a 1% stop sits
inside the noise. A wider stop has never been tested here. The
2026-08-15 exit study's `atr_trail` used 2 x ATR as a TRAILING exit from
the close, a different mechanism (it moves, this does not); it was
watch-listed and never adopted, and is disclosed so this test is not
read as blind to ATR.

**Claim.** On the same entries, a stop no closer than 2 x ATR(14) below
the signal close earns more net return per trade, in percent, than the
doctrine's stop, beyond what its longer holds would earn anyway, and
does not earn less per position-day.

### Frozen rules

**Entries: unchanged.** H-30's primary population exactly: the live
scanner's path, `detect_all` with `active=None` at this commit
(`ACTIVE_SETUPS` = RS-02 + H-25, RS-02 under H2b + H4b), next-open fill
under the H15a 2% cap, one position per ticker.

**The one change: the protective stop.** Stop = the lower of the
signal's invalidation price and (signal close - 2.0 x ATR14). ATR14 is
the simple mean of true range over the 14 bars ending on the signal
bar, the same Cutler ATR `mve/exit_study.py` computes. It is known at
the signal close, so there is no look-ahead (LAW 11). A ticker with
fewer than 15 bars of history keeps its invalidation stop. The stop is
never closer than the invalidation. 2.0 is a common practitioner choice
and the multiplier of the watch-listed `atr_trail`; it is taken as
given and may not be varied.

**Entry checks stay on the invalidation, in BOTH arms.** A fill at or
below the signal's invalidation price, or within 0.5% of it
(`MIN_R_DENOM_FRAC`), is skipped by both arms. The doctrine calls such
an entry invalidated, and the guard exists to catch corrupt bars, which
are corrupt whichever stop follows. The variant therefore takes exactly
the fills the control takes; only the protective stop, and with it R and
the target, differ.

**Consequences accepted, not tuned.** R is redefined by the wider stop,
so the target, entry + 3 x (entry - stop), moves out with it. The
15-bar time exit is unchanged. The entry day is managed as H-30 freezes
it.

**Why the arms still trade different sets, and why pairing.** A paired
trade is identical in both arms until the price either falls between the
two stops or reaches the control's nearer target. From then on the
variant exits no earlier than the control, so one position per ticker
can let the control take a later signal on that ticker that the
variant, still holding, cannot. The precision clauses are therefore
judged on paired trades, and each arm's unpaired count is reported.

**Quarantine.** The |R| > 50 (`SUSPECT_R`) quarantine marks a corrupt
bar, not a result, but it is measured in each arm's own R, so one print
could be quarantined in the control's tighter unit and kept in the
variant as a percent loss. A trade quarantined in either arm removes
its pair (same ticker, same signal date) from both arms' figures. Each
arm's quarantined and removed trades are counted and named in the
verdict line, and none is restored by hand.

**Windows.** H-31's continuous design over H-30's fixed test years.

**Control.** H-31's control arm, unchanged: the doctrine's stop, +3R,
15 bars, entry day managed. Same run, same pull, same windows.

**Why percent, not R.** R cannot compare two different stops, because a
wider stop changes the unit. The live account is sized at 1% of equity
at risk, capped at 5% of equity in notional, and the cap bound on 23 of
the first 24 orders. A 2-ATR stop is expected to sit several percent
away (an estimate; the report gives the average stop distance), far
short of the 20% beyond which the cap stops binding. A trade therefore
earns about 5% of equity times its percent move, whatever its R. The
comparison is in **net percent per trade**, `(exit / entry - 1) x 100`,
with the 5 bp per side (`REALISTIC_BPS`) that `run_backtest` charges
when given `cost_bps` built into both prices.

### Success criterion, fixed now

Definitions are H-30's: paired trades, the time-adjusted difference (in
percent here), judged windows (both arms hold >= 10 trades in the
window), and the CR1 standard error with the test window as the unit.
**Position-days** are the sessions a position was held, the entry day
counted as one (bars held + 1).

- **CONFIRMED (adoption-eligible)** requires ALL of:
  1. variant net average return per trade **>= control + 0.20
     percentage points**;
  2. variant **total net percent**, summed over every test-window trade,
     **>= the control's**;
  3. variant **net percent per position-day** (total net percent /
     total position-days) **>= the control's**;
  4. on paired trades, the mean **time-adjusted difference** variant -
     control has **t >= 2.0** (`T_SIGNIFICANT`, CR1, window as unit);
  5. that time-adjusted difference is **positive in >= half of judged
     windows**;
  6. **n >= 300** variant trades.
- **FAILED** if n >= 300 and any clause is missed.
- **INCONCLUSIVE** below n = 300, or if no window can be judged.

**Why these clauses.** +0.20 percentage points is H-31's +0.05R in
money: at the forward record's median stop, about 3.8% below the close
(0.19% of equity at risk under the 5% cap, RESEARCH_LOG 2026-12-10),
0.05R is about 0.19 percentage points. For scale, the doctrine's return
per trade is +0.12R gross on the unfiltered H-26 baseline, about +0.09R
after 5 bp per side (`docs/reports/setup_study.txt`,
`robustness.txt`), roughly +0.3% to +0.45% on stops 3-5% away. It is the
smallest gain worth changing how every stop is placed. A wider stop
makes the target farther and the hold longer, so clause 3 stops a
variant from winning per trade while earning less per slot: the live
book holds at most 8 stocks (`MAX_OPEN`) and the backtest has no cap.
Clause 4 is the precision clause, time-adjusted because the wider stop
holds trades longer, and a longer hold earns the sample's drift whether
or not the stop is better placed. Clause 6 only guards against a broken
run.

**Reported as context, never criteria (LAW 19, LAW 20):**
- the share of trades that exit at the stop under each policy (reasons
  `stop`, `gap_stop`, `stop_day1`), which answers the operator's "stops
  hit" question directly;
- win rate, mean and median winner and loser in percent, the worst
  trade, and the share of trades ending at or above +10%;
- average stop distance in percent, expectancy in each policy's own R,
  and average bars held;
- the raw (not time-adjusted) paired difference with its t;
- the time-adjusted paired difference over 2009-2020 and 2021-2026
  separately;
- the count of unpaired trades in each arm, `end_of_data` exits, and
  quarantined and removed trades.

No percent return (a gain, a loss, or a difference between arms, in
percent) is quoted in a report, digest or verdict line without that
arm's average net percent per trade and its win rate on the same line.
Shares of trades and stop distances are not returns and are exempt.

**What the wider stop costs, stated now.** Under notional sizing a wider
stop puts more dollars at risk per trade. A 6% stop on a 5% position
risks 0.3% of equity where a 3% stop risks 0.15%. That stays far inside
the 1% per-trade limit, but each losing trade costs more even as fewer
trades lose. The criterion measures the net of both effects. It does
not measure a worse worst case, so the largest loss in percent under
each policy is reported beside the verdict.

**Multiple comparisons.** H-30, H-31 and H-32 run in one study. Each is
judged only on its own frozen criterion, and none may be adopted
because another failed. If both H-31 and H-32 confirm, they are separate
decisions. Their combination has not been tested and may not be
assumed. **If H-30's primary line reads FAILS, CONFIRMED here licenses
nothing:** a different stop on entries whose validation has failed is a
new doctrine, not a rescue of the old one.

**What the backtest does not model.** Everything H-30 lists under that
heading applies here except its item 6, which the continuous windows
replace: no position is dropped at a year end.

**CONFIRMED licenses** eligibility for an operator decision to change
how stops are placed, and nothing automatic: paper first, tracked under
its own label.

**What may NOT be done before the verdict.** No change to
`INVALIDATION_LOOKBACK`, the 0.99 floor, or any live stop.

**Run.** As H-30 states it.

**Status:** OPEN — registered, implementation and study to follow.

**Provenance note (2026-12-12, recorded after registration; changes no
rule).** The order audit the provenance calls uncommitted had landed at
03:24 UTC the same day (commit 93526dfd,
`docs/reports/order_audit.txt`), minutes before this entry's
registration commit, unseen by its author. It CONFIRMS the inference:
all 24 filled bracket entries were sent as `day` orders, and 22 of 24
stop legs ended unfilled on the day the entry filled. The other two
(AAPL 2026-10-01, UNH 2026-11-17) were real stop-outs. The frozen text
above is not rewritten.

**Verdict (2026-12-20). FAILED by the registered criterion.** One
continuous run, fixed test years 2009-2026, net at 5 bp (Actions run 50186807282 (2026-12-17 23:50 to 2026-12-18 00:03 UTC), report committed by the bot as d3068a8, `docs/reports/realism_study.txt`):

    variant (2-ATR floor)    n=2,489  +0.720%/trade  total +1,791.9%  win rate 49%
    control (doctrine stop)  n=2,575  +0.701%/trade  total +1,804.3%  win rate 47%

Clause 1 missed: +0.720% against the required control +0.20pp (+0.901%).
Clause 2 missed: total +1,791.9% against +1,804.3%. Clause 3 missed: per
position-day +0.0570% against +0.0589%. Clause 4 missed: time-adjusted
paired difference -0.034% on 2,460 pairs, t = -0.82. Clause 5 met
(positive in 9 of 18 judged windows). Clause 6 met. No trade was
quarantined and no pair removed. The wider stop was hit a little less
often (36% of trades against 40%) and earned no more per trade. Stop
placement stays as it is (context, never criteria: average stop
distance 6.42% against 5.99%; worst trade -23.6% in both arms).

---

## H-31 — Letting winners run: a 10-bar-low trailing exit

**Registered:** 2026-12-12, BEFORE any exit-policy parameter, harness or
backtest for this variant exists. It is registered with H-30 and H-32
in one commit that precedes the implementation commit; git history is
the timestamp. H-30 defines the live population, the fixed test years,
the CR1 standard error, paired trades, the time-adjusted difference and
judged windows.

**Provenance.** The operator asked for research into strategies that
"get 10-15% per trade". On this doctrine's own numbers the average trade
is about +0.12R gross, and with stops 3-5% below entry that is roughly
half a percent. Only a trade that reaches the +3R target makes 9-15%,
and the target caps it there. The per-trade size a strategy can reach is
set by its EXIT. The exit-policy study of 2026-08-15 chose "wide" (+3R
target, 15 bars) from four policies on about 150 RS-02 signals from
2021-2026. An anchored-VWAP trail was run the same day and rejected, and
two partial-exit variants (H12) were added to the same module on
2026-08-17 with no verdict recorded. Every one of the seven policies now
in `exit_study.POLICIES` ends within 20 bars, and two of them are
trailing exits with no target. One, `atr_trail` (a 2 x ATR trail with a
20-bar cap), scored best on that study's 2025-2026 test (+0.198R on 52
trades) and was watch-listed for re-test on new out-of-sample data. No
exit that can hold a winner past four weeks has been tested. **This
test is not blind:** the 2021-2026 windows both chose the control and
glimpsed a trailing exit doing well. No exit-study run on the test
windows before 2021 is recorded, and clause 5 below requires the
advantage to hold there.

**Claim.** On the live doctrine's entries, replacing the +3R target and
15-bar time exit with a 10-bar-low trailing stop raises net expectancy
per trade beyond what its longer holds would earn anyway, without
lowering the total net R the book earns or the net R it earns per
position-day.

### Frozen rules

**Entries: unchanged.** H-30's primary population exactly: `detect_all`
with `active=None` at this commit (`ACTIVE_SETUPS` = RS-02 + H-25, RS-02
under H2b + H4b), next-open fill, H15a 2% entry cap, one position per
ticker. A study that passes `active` explicitly gets unfiltered RS-02
and is not this population.

**Initial stop: unchanged.** The signal's invalidation price. R is
measured against the initial stop throughout.

**Entry day.** Managed as H-30 freezes it: after the fill at the open,
the entry day's own bar can stop the trade at the initial stop. There
is no target, so nothing else can end it on the entry day.

**Trailing stop.** From the first bar AFTER the entry day, before that
bar is examined, the stop is raised to the lowest LOW of that ticker's
10 bars immediately before it in the pull, if that is higher than the
current stop. The stop never moves down. The 10 bars may include the
entry day and bars from before the entry. Because the level comes from
completed bars only, the bar being examined never sets its own stop
(LAW 11). Live, the level can be computed after each close and re-armed
before the next open, the cadence the evening run already keeps.

**Exit.** On each bar after the entry day, in this order:
1. a bar that opens at or below the stop exits at the open;
2. a bar whose low is at or below the stop exits at the stop;
3. on the 60th session after the entry day, counted as `MAX_HOLD_BARS`
   counts its 15 (the entry day not counted), the trade exits at that
   bar's close.

There is no profit target.

**Why these numbers.** A 10-bar low is the textbook short-term
trend-following exit (the Donchian channel exit of the Turtle rules),
and 60 sessions is one quarter. Both are taken as given. Neither is
chosen on this data, and neither may be varied after the run.

**Control.** The adopted wide exit (+3R, 15 bars) with the same
entry-day management, in the same continuous run on the same pull.

**Windows, and positions open at the end.** Both policies run as ONE
continuous backtest over H-30's fixed test years. It starts at the first
session of 2009 and takes no new signal after 2026-12-31. Signals, fills
and the one-position-per-ticker rule carry across year ends. Each trade
belongs to the calendar year of its signal date, and those years, 2009
through 2026, are the test windows the criterion judges (so a signal on
a year's last session counts in that year, whenever it fills). A
position still open after the benchmark's last session in the pull exits
at the close of its ticker's last bar on or before that session, is
counted, and is labelled `end_of_data`, its bars held being the sessions
managed until then; each arm's count is reported. (A signal on that last
session has no next open and is not taken.) This departs on purpose from
the per-year runs of H-24 to H-26 and of H-30. `run_backtest` drops a
position still open on a window's last day without recording it. A
60-session hold entered in a year's last quarter would then vanish while
it was still running, which removes the runner's surviving trades, its
winners, far more often than the 15-bar control's. Nothing is fitted on
a training span in this study, so one continuous pass is the same out-
of-sample evidence without that bias. The control here therefore differs
slightly from H-30's managed arm.

**Instruments and data.** The 38-name tradeable `UNIVERSE` at this
commit, from the pull H-30 describes. The corrupt-bar guards apply to
both arms exactly as in `run_backtest`, including the |R| > 50
(`SUSPECT_R`) quarantine. Without a target a real trade can reach that
level, so quarantined trades are counted and summed per arm in the
report and named in the verdict line. None is restored by hand after
the run.

**Friction.** Judged NET at 5 bp per side (`REALISTIC_BPS`), charged the
way `run_backtest` charges it, in both arms.

### Success criterion, fixed now

Definitions are H-30's: paired trades (both arms took them: same
ticker, same signal date), the time-adjusted difference (in R here),
judged windows (both arms hold >= 10 trades in the window), and the CR1
standard error with the test window as the unit. **Position-days** are
the sessions a position was held, the entry day counted as one (bars
held + 1).

- **CONFIRMED (adoption-eligible)** requires ALL of:
  1. runner net expectancy per trade **>= 0R** and **>= control net
     expectancy + 0.05R**;
  2. runner **total net R**, summed over all test windows, **>= the
     control's**;
  3. runner **net R per position-day** (total net R / total
     position-days) **>= the control's**;
  4. on paired trades, the mean **time-adjusted difference** runner -
     control has **t >= 2.0** (`T_SIGNIFICANT`, CR1, window as unit);
  5. that time-adjusted difference is **positive in >= half of judged
     windows** AND **positive pooled over all paired trades signalled
     in 2009 through 2020**;
  6. **n >= 300** runner trades.
- **FAILED** if n >= 300 and any clause is missed.
- **INCONCLUSIVE** below n = 300, or if no window can be judged.

**Why these clauses.** +0.05R is H-26's tolerance, used here as the
smallest gain worth a doctrine change. Holding three to four times
longer means each ticker takes fewer trades, since one position per
ticker is the rule, so expectancy per trade can rise while the book
earns less: clause 2. The backtest has no cap on open positions, while
the live book holds at most 8 stocks (`MAX_OPEN`). On the unfiltered
H-26 baseline's rate (2,968 trades over 18 test years) and RS-02's
12.3-bar average hold in the committed 20-year backtest
(`docs/reports/backtest.txt`), a control like this one averages roughly
8 positions open (an estimate from a related population), so an
uncapped total can rise only on capacity the live book does not have.
Once slots are full, what the book earns is what each slot-day earns:
clause 3, in R like every clause here. Under the binding 5% notional
cap the money unit is percent (H-32, "Why percent, not R"), so net
percent per position-day is reported beside it. Clause 4 is the
precision clause, and it is time-adjusted. A hold that runs longer earns
the sample's upward drift whatever the exit does, so the margin of
clause 1, the total of clause 2 and the raw paired difference can all
be met by an exit with no skill, and clause 3 by fewer round trips per
day. The runner must earn more than its extra days would have earned at
the control's own rate. The window is the unit because 38 names trade
the same tape and trend years cluster: in the committed H-25 study the
per-window means spread 0.23R, against roughly 0.12-0.15R that
per-trade noise alone would give at a per-trade spread of 1.2-1.5R (an
estimate: the committed report gives no per-trade spread). Pairing
removes the noise the arms share, because they are identical until the
trailing level first rises or the control's target or time exit fires.
Clause 5 applies the house rule that one lucky year must not carry a
verdict to the quantity being claimed, and its 2009-2020 half answers
the disclosure in the provenance. This is the program's eighth exit
policy, and the 2026-08-17 multiple-comparisons guard requires the bar
to rise with the number of questions asked. **Why n >= 300 is not the
precision clause:** the runner will take far more than 300 trades, so
the floor only guards against a broken run.

**If H-30's primary line reads FAILS, CONFIRMED here licenses
nothing.** A runner that clears this bar on entries whose validation has
failed is a new doctrine, not a rescue of the old one. H-31 and H-32
are separate decisions. Their combination has not been tested and may
not be assumed.

**Reported as context, never criteria (LAW 19, LAW 20):**
- net percent per trade for both arms side by side, with the mean and
  median winner and loser, the win rate, and the share of trades ending
  at or above +10% (the operator's question, answered as a frequency);
- net percent per position-day for both arms;
- average bars held, and the share of total R carried by the best 5% of
  trades;
- the average and 95th-percentile number of positions open at once in
  each arm;
- the raw (not time-adjusted) paired difference with its t;
- the time-adjusted paired difference over 2009-2020 and 2021-2026
  separately;
- `end_of_data` exits, quarantined trades, and unpaired trades in each
  arm.

No percent return (a gain, a loss, or a difference between arms, in
percent) is quoted in a report, digest or verdict line without that
arm's average net percent per trade and its win rate on the same line.
Shares of trades are not returns and are exempt. The percentages are
reported because the operator asked in percent. They are not evidence
of edge: a wider exit makes winners larger by construction.

**What the backtest does not model, stated so the result is not
over-read.** Everything H-30 lists under that heading applies except its
item 6: here no position is dropped at a year end, and one still open
at the end of the pull closes as `end_of_data`. In addition, the
backtest has no cap on simultaneous positions; clause 3 is the
criterion's answer to that, and a replay capped at 8 slots is not built
here. Nor does it model the options overlay. A 60-session hold runs
about twelve weeks, past the 21-60 DTE contracts the doctrine buys
(`chain_select.DTE_RANGE`), so CONFIRMED speaks to the stock exit only.
An options version would need its own entry.

**CONFIRMED licenses** eligibility for an operator decision to change
the exit doctrine, and nothing automatic. A new exit is a doctrine
change: paper first, forward-tracked under its own label.

**What may NOT be done before the verdict.** No change to `TARGET_R`,
`MAX_HOLD_BARS`, the bracket's target, or any live exit. The work exists
as study code and nothing else. The study adds its rules as opt-in
parameters of `run_backtest` whose defaults reproduce today's loop, so
`TARGET_R`, `MAX_HOLD_BARS` and every existing backtest test stay as
they are.

**Run.** As H-30 states it.

**Status:** OPEN — registered, implementation and study to follow.

**Verdict (2026-12-20). FAILED by the registered criterion.** One
continuous run, fixed test years 2009-2026, net at 5 bp (Actions run 50186807282 (2026-12-17 23:50 to 2026-12-18 00:03 UTC), report committed by the bot as d3068a8, `docs/reports/realism_study.txt`):

    runner (10-bar trail)     n=2,247  +0.147R  total +330.6R  per position-day +0.0089R
    control (+3R / 15 bars)   n=2,575  +0.099R  total +254.3R  per position-day +0.0083R

Clause 1 missed: +0.147R against the required control +0.05R (+0.149R).
Clauses 2 and 3 met. Clause 4 missed: time-adjusted paired difference
-0.018R on 2,142 pairs, t = -0.64. Clause 5 missed: positive in 7 of 18
judged windows; pooled 2009-2020 -0.066R. Clause 6 met. No trade was
quarantined. The raw paired difference was +0.037R (t = +1.37): what the
runner gained over the control is what its longer holds earned from the
market's drift, the case the time adjustment exists for. The exit
doctrine stays +3R / 15 bars. Context, never criteria: trades ending at
or above +10% were 9.3% of the runner's and 8.3% of the control's; the
runner's win rate was 40% against 47%, and it held 8.2 positions open on
average against the live book's 8.

---

## H-30 — The doctrine's edge survives a stop that is live on the entry day

**Registered:** 2026-12-12, BEFORE the backtester can manage the entry
day and before any run that does. It is registered with H-31 and H-32 in
one commit that precedes the implementation commit; git history is the
timestamp.

**Provenance.** Found from the forward record on 2026-12-10. Two of the
24 trades in the paper account's forward record (AAPL filled 2026-10-01,
UNH filled 2026-11-17; the ledger dates them by signal, 2026-09-30 and
2026-11-16) were stopped out on the day they were filled. In
`mve/backtest.py` no trade can end that way. The position loop skips
the entry day (`d == pos.entry_date: continue`), so after the fill at
the open the rest of that session is never examined. A trade that dips
through its stop on day one and recovers is carried at whatever it
later becomes, where a live stop sells it for about -1R. Every verdict
behind the live doctrine's entries was produced by that loop: RS-02's
walk-forward, the H2b, H4b and H15a adoptions, H-23, H-24, H-25, H-26,
and the +0.12R baseline. The exception is the 2026-08-15 exit-policy
study that chose the +3R / 15-bar exit. `exit_study.simulate` replays
each path from the entry bar, so there day one could stop a trade and
counted as the first of the 15 bars. The stop sits as little as 1% under
the signal close, so this is not a rare path. UNH is also a trade the
backtest would never have taken. It opened 3.3% below its signal close,
0.34% above its stop, inside the 0.5% thin-stop guard, and its stop
filled 0.27% below the stop price for -1.81R (a paper fill). Half of the
motivating evidence therefore comes from the guard and from slippage,
which this entry leaves in place.

**Claim.** With the entry-day bar managed, the live doctrine's pooled
out-of-sample expectancy is still non-negative after costs.

### Frozen rules

**The one change.** On the entry day, after the fill at the open, that
day's bar is examined once. If its low is at or below the stop, the
trade exits at the stop. Otherwise, if its high is at or above the
target, it exits at the target. The stop is checked first, so a bar that
touches both is a loss, the same conservative ordering `manage_position`
already uses (LAW 14). There is no gap-stop on the entry day, because
the entry IS the open, and no time exit. A trade that ends on the entry
day is labelled `stop_day1` or `target_day1` and recorded with 0 bars
held.

**Everything else is exactly as it was.** Entry at the next open under
the H15a 2% cap; stop at the signal's invalidation; +3R target; time exit
at the close of the 15th session after the entry day, the entry day not
one of the 15. One position per ticker, and the corrupt-bar guards stay.
A trade stopped on day one frees its ticker from its entry day, up to 15
sessions sooner than the control's copy of it, so later signals on that
ticker may now be taken. That is how the live book would behave, and it
is intended. The check enters `run_backtest` as an opt-in parameter
whose default is today's loop. The control is that default, and the
existing backtest tests pass unchanged, including the one that pins
every exit after its entry date.

**The test years, fixed now: 2009 through 2026.** They are the years
`yearly_splits` (`MIN_TRAIN_YEARS` = 3) gives for a 20-year pull taken
in 2026. The study passes them explicitly, because a pull taken on or
after 2027-01-01 would start later and `yearly_splits` would then drop
2009 and add a 2027 stub. The 2026 window ends at 2026-12-31 or at the
pull's last bar if that is earlier, and no signal after 2026-12-31 is
taken. The pull must begin on or before 2007-01-31, giving at least two
years of history before 2009 as the 2026 pull does; a pull that starts
later aborts the study (LAW 18) and the backfill is re-run deeper. H-31
and H-32 use the same years.

**Control.** The unmodified loop, in the same run on the same pull, so
the report states how much of the previously reported expectancy came
from the unexamined entry day. Window boundaries are as in H-24, H-25
and H-26: each test year runs on its own, and a position still open on
its last bar is dropped, in both arms. Each arm's count of dropped
positions is reported.

**Judged populations, each with its own verdict line.**
- **Primary — the live doctrine:** the signals the live scanner trades,
  i.e. `detect_all` called with `active=None` at this commit:
  `ACTIVE_SETUPS` (RS-02, H-25) with `ENTRY_FILTERS` applied (H2b + H4b
  on RS-02; H-25 carries its filters inside its detector), every fill
  under the H15a cap (`MAX_ENTRY_GAP`).
- **Secondary — H-24 alone,** run as the H-24/H-25 setup study ran it
  (`mve/setup_study.py`, run 2026-08-29, verdict recorded 2026-09-02):
  `active=("H-24",)`, its own positions, H2b inside its detector, no H4b,
  H15a cap, net, entry day managed. H-24 is CONFIRMED but inactive, and
  this bears directly on whether it should ever be activated. It is
  judged by the same criterion. It cannot change the primary verdict,
  and its SURVIVES cannot license activation while the primary reads
  FAILS.

**The unfiltered pool, run beside as context only.** The same setups
without `ENTRY_FILTERS` (`active=tuple(ACTIVE_SETUPS)`), the population
behind the committed 2,968-trade, +0.123R gross baseline in
`docs/reports/h26_study.txt`, through both arms, gross and net. Its
control, gross, is reported beside that baseline. It cannot match it
exactly: that report was produced on 2026-09-15, so this run's 2026 test
window is about three months longer and comes from a fresh pull. The
difference is reported, never adjusted, and no window is cut to make the
two agree. The H-23 and H-26 studies ran RS-02 without H2b/H4b (H-23
without H15a as well), so the primary control will not reproduce their
+0.123R (H-26) to +0.136R (H-23, `docs/reports/expansion_study.txt`);
this line makes the comparison like for like. It cannot change any
verdict.

**The H-26 cohort is not judged here.** Its committed candidates-only
edge is +0.039R gross at n = 880, roughly +0.01R after costs, the
thinnest in the program, and it rests on the loop this entry tests. A
primary SURVIVES does not lift the block on adopting it. That needs its
own registration and a run with the entry day managed.

**Instruments and data.** The 38-name tradeable `UNIVERSE` at this
commit, from a single 20-year daily pull, TEST windows only. A coverage
problem aborts the study (LAW 18).

**Friction.** Judged NET at 5 bp per side (`REALISTIC_BPS`), charged as
`run_backtest` charges it, in BOTH arms. Earlier verdicts were judged
gross; H-24 and H-25 reported net beside them
(`docs/reports/setup_study.txt`), while the committed H-23 and H-26
reports carry no net figure. Judging net here is a deliberate departure,
required by LAW 5 and LAW 14, and it cuts against the claim: on the
committed numbers it costs about 0.03R per trade.

### Success criterion, fixed now

For each judged population, with the entry day managed:

- **SURVIVES** requires net expectancy **>= 0R** at **n >= 50** closed
  trades AND net expectancy positive in **>= half of judged test
  windows** (a window is judged at >= 10 trades).
- **FAILS** if n >= 50 and either clause is missed.
- **INCONCLUSIVE** below n = 50, or if no window can be judged.

The threshold is the house's own from H-24 and H-25. Applying it net
raises the bar by the cost of trading, about 0.03R per trade, and in no
other way. The question is whether the validation those entries
received still stands once the stop is live and costs are paid, not
whether a higher bar can be cleared.

**Uncertainty, fixed now and printed on every verdict line.** Trades on
38 names over the same years are not independent: in the committed H-25
study the per-window means spread 0.23R, against roughly 0.12-0.15R
that per-trade noise alone would give at a per-trade spread of 1.2-1.5R
(an estimate: the committed report gives no per-trade spread). Each
verdict line therefore carries the pooled net expectancy's standard
error with the test window as the unit (CR1):

  SE = sqrt( G/(G-1) x sum over windows g of ( sum over trades i in g
  of (r_i - r_bar) )^2 ) / N,

over the N trades the expectancy is computed on, r_bar being that
expectancy, and the G test windows that hold at least one of them, and
t = expectancy / SE. A window too small to be judged still counts as a
cluster; the >= 10-trade rule applies only to the breadth clauses. With
fewer than two such windows t is not computed: H-30's line then reads
"not distinguishable from zero", and clause 4 of H-31 and H-32 is not
met. If |t| < 2.0 (`T_SIGNIFICANT`), the line reads "SURVIVES — not
distinguishable from zero" or "FAILS — not distinguishable from zero".
The thresholds above decide the verdict; t decides only how it may be
described.

**Terms H-31 and H-32 share.**
- **Paired trades** are the trades both arms took: same ticker, same
  signal date. Each pair belongs to the window of its signal date.
  Trades only one arm took are counted and reported, never dropped
  silently.
- **The time-adjusted difference** of a paired trade in window g is
  (variant result - control result) - rho_g x (variant position-days -
  control position-days). rho_g is the control arm's net result summed
  over all its trades in window g, divided by their position-days (bars
  held + 1), in the entry's own unit (R in H-31, percent in H-32). It is
  what the variant earned beyond what its extra days would have earned
  at the control's own rate that year. A hold that runs longer earns the
  sample's drift whatever the exit or stop does, so the raw difference
  is positive with no skill at all; the time-adjusted one is not.
- **A paired comparison** is the mean of the per-trade (time-adjusted)
  differences over ALL paired trades, with its CR1 standard error from
  the formula above, the difference in place of r_i and their mean in
  place of r_bar, each window holding a paired trade a cluster.
- **Judged windows** for a paired comparison are those in which both
  arms hold >= 10 trades.

**Reported as context, never criteria (LAW 20):**
- for the primary and the secondary population alike, the gross
  expectancy of both arms and the control's net expectancy;
- the managed - control difference on paired trades (raw), with its t
  and the count of trades only one arm has;
- the count and share of trades that ended on the entry day, and their
  average R;
- per-setup and per-window splits;
- the pooled net expectancy with the one window removed whose removal
  lowers it most;
- per arm, the count of thin-stop skips (`thin_stop_signals`), positions
  dropped at a window's end, and quarantined trades.

**What the backtest still does not model, stated so a SURVIVES is not
over-read.** The live bracket differs from this loop in six ways this
entry does not change:
1. The live target is set from the signal close, close + 3 x
   (close - stop), not +3R from the fill. After a gap up it sits nearer
   than 3R of the fill, and after a gap down farther.
2. The live 15-day count starts at the signal date and counts weekdays
   (`bdays_between`), and the time-exit sell is a market order at the
   next open. Live therefore exits at the open of the session the
   backtest exits at the close, and a session earlier for each market
   holiday in the hold.
3. The live entry is a limit at the H15a cap that keeps working through
   its session. An open that gaps through the cap can still fill later
   that day, a trade the backtest cancels.
4. The backtest skips a fill within 0.5% of its stop as a suspected bad
   bar (`MIN_R_DENOM_FRAC`); live has no such guard.
5. Stops fill here at the stop less 5 bp. A live stop is a market order
   that can fill lower.
6. As in every earlier verdict produced by `run_backtest`, a position
   still open on a test window's last session is dropped unrecorded, in
   both arms.

Any of these may be registered as its own entry. None is a reason to
reread this one.

**What each verdict means.**
- **SURVIVES** — the earlier verdicts are not overturned. From the
  verdict date, the managed net expectancy and its t, not the earlier
  gross figures, are the doctrine's planning number wherever an
  expectancy is quoted (reports, digest, forward-track comparisons). It
  is the best backtest figure available, and the six differences above
  travel with it. If t < 2.0, no earlier gross figure may be quoted as
  evidence of an edge without this line beside it.
- **FAILS (primary)** — the doctrine's validation does not hold once
  the stop is live on day one and realistic costs are paid. The verdict
  line states the control's net expectancy beside the managed figure,
  so a reader can see whether the entry day or the cost crossed zero.
  No setup may be activated and no universe expansion adopted, whatever
  the secondary line shows. Whether the paper track continues is the
  operator's decision, taken with this result in hand. The earlier
  entries are not rewritten; a dated note pointing here is added to
  each.
- **FAILS (secondary only)** — H-24 is no longer adoption-eligible.
- **H-30 is read on the wide exit only.** No result from H-31, H-32 or
  any other exit or stop variant can reverse or soften this verdict. If
  the primary FAILS, a better exit or stop is a new doctrine that needs
  its own registration and forward evidence.

**What may NOT be done before the verdict.** H-24 may not be activated
and the H-26 cohort may not be adopted. Both rest on the loop this entry
tests. The live doctrine itself is not suspended by registration. It
keeps paper-trading under its existing limits, now with stops that are
actually live, which is the forward version of this same question.

**Run (H-30, H-31 and H-32).** One study, on GitHub Actions after the
standard 20-year backfill, in a job of its own whose timeout fits it. A
run that does not finish produces no verdict and is re-run whole, never
assembled from partial output, and no registered figure is dropped to
fit a timer.

**Status:** OPEN — registered, implementation and study to follow.

**Verdict (2026-12-20). PRIMARY: SURVIVES — not distinguishable from
zero. SECONDARY (H-24): SURVIVES — not distinguishable from zero.**
House per-year windows, fixed test years 2009-2026, net at 5 bp (Actions run 50186807282 (2026-12-17 23:50 to 2026-12-18 00:03 UTC), report committed by the bot as d3068a8, `docs/reports/realism_study.txt`):

    primary, entry day managed   n=2,483  +0.090R net  SE 0.048  t=+1.87  positive 12/18
    primary, control             n=2,476  +0.075R net  SE 0.050  t=+1.52
    H-24, entry day managed      n=  625  +0.114R net  SE 0.069  t=+1.65  positive 11/18
    H-24, control                n=  623  +0.080R net  SE 0.073  t=+1.09

Both populations clear >= 0R at n >= 50 and are positive in at least half
of the judged windows, so both SURVIVE; with |t| < 2.0 both read "not
distinguishable from zero". Managing the entry day RAISED expectancy
(managed - control +0.015R on 2,473 pairs): 2.9% of trades now end on the
entry day at -0.81R on average, but day-one targets count too, and a
day-one stop frees the ticker for a later signal.

What this means under the registration: the earlier verdicts are not
overturned. From today the doctrine's planning number is **+0.090R net
per trade, t = 1.87**, not the earlier +0.12R gross. Because t < 2.0, no
earlier gross figure may be quoted as evidence of an edge without this
line beside it. H-24's block is lifted (whether to activate it remains
the operator's decision). The H-26 cohort stays blocked until its own
registration. Context, never criteria: with the window whose removal
lowers the figure most (2013) taken out, +0.070R; losing windows 2011,
2014-2016, 2022 and 2026; unfiltered pool control gross +0.114R at
n=3,005 beside the committed +0.123R at n=2,968 (+37 trades, -0.009R).

---

## H-29 — Opening-range breakout on single stocks, 5-minute trigger, 2R

**Registered:** 2026-11-18, BEFORE any detector, harness, data pull or
backtest for this variant exists. The commit carrying this entry
precedes any implementation commit; git history is the timestamp.

**Provenance.** The operator supplied a dossier, "Claude Code Day Trader
Dossier: The 11-Skill Integration Guide", summarising a video about the
third-party `day-trader-skill` pack. Its Entry Timer builds "the high and
low of the first 15 minutes" and "waits for a trigger event — such as a
5-minute bar closing above the range high"; its scanner looks for
opening-range breakouts; the operator's own sequence asked for a minimum
reward-to-risk of 2.0. The operator approved registering it the same
day. Registration is the pack's "Time Machine" idea done on this
program's terms: decide whether the setup has an edge before anything
trades it.

**Relationship to H7, stated so the result cannot be misread.** H7
(RESEARCH_LOG 2026-08-15) tested a 15-minute ORB on SPY and QQQ with a
1-minute-close trigger, both directions, the stop at the opposite bound
and the exit at stop or session close, with no target. Both tickers
scored NOISE: slightly positive in-sample, negative out of sample, with
a breakout almost every session. H-29 changes exactly four things: a
**5-minute** trigger, **long only**, a **fixed 2R target**, and **single
stocks** instead of index ETFs. H7 is the prior. Nothing here reopens
H7, and SPY/QQQ results cannot be imported into this verdict in either
direction.

**Claim.** On liquid single stocks, the first 5-minute close above the
15-minute opening range, held to a 2R target or the opposite-bound
stop, has positive expectancy net of friction.

### Frozen rules

**Opening range.** High and low of the RTH bars from 09:30:00 to
09:44:59 ET. A session with any missing minute in that window is
skipped, not interpolated.

**Trigger.** The first 5-minute bar from 09:45 ET onward (bars aligned
to :45, :50, :55 …) whose CLOSE is strictly above the range high. One
trigger per ticker per session; later breakouts that session are
ignored, whatever happens to the first.

**Entry.** The open of the next 1-minute bar after the trigger bar
closes. Never the trigger bar's own close, which nobody can trade at.

**Stop.** The range LOW, the opposite bound, as in H7. Keeping H7's stop
means the variant differs from H7 only in the four stated ways. A gap
through the stop fills at that bar's open.

**Target.** Entry + 2.0 x (entry − stop). The 2.0 is the operator's
stated minimum reward-to-risk, taken as given and not tuned.

**Direction.** Long only. The source describes only the upside trigger,
and this program trades long only. A short-side mirror is reported as
context and cannot change the verdict.

**Session completion.** No entries after 15:00 ET. A position still open
at 16:00 ET closes at the session's last price and is booked at that R.

**Intrabar resolution.** Exits are resolved on 1-minute bars. If one
bar contains both stop and target, the **stop** fills first, the same
conservative rule as H7 and H-28. Ties never resolve in the strategy's
favour.

**No ranking.** The source ranks setups "by likelihood of
profitability" but gives no formula for it, and this program's last
ranking score failed its holdout (FWD-1). Inventing a ranking now would
be a free parameter chosen blind. The study therefore takes **every**
qualifying trigger. A "top 3 per session" variant, ranked by trigger-bar
relative volume, is reported as context only.

**Instruments: the 36 single stocks in `UNIVERSE` at this commit.**
AAL AAPL ABBV AMD AMZN BA BAC COIN CRM CVX DAL DIS F GOOGL HOOD JPM KO
META MSFT MU NFLX NVDA ORCL PFE PLTR PYPL RTX SBUX SOFI T TSLA UNH V VZ
WMT XOM. IWM, QQQ, SPY and the sector ETFs are excluded: index products
are H7's ground. The dossier's "nearly 6,000 tickers" is out of scope.
A universe that wide cannot be pulled from one consistent source here,
and the scan would choose its own winners after the fact.

**Window, fixed now.** The 500 complete RTH sessions ending
**2026-11-13**, the last full week before registration. Later sessions
are not added if the study runs late. Half-days are skipped by the
existing `MIN_SESSION_BARS` rule.

**Friction.** A **5 bp round trip** per trade (CALIBRATE), charged in R
as `0.0005 x entry / (entry − stop)`. Large-cap single stocks are
costlier to trade than the index ETFs H7 charged 2 bp for. A narrow
range makes 1R small and the friction large in R, and that is real, so
it is charged in full.

**Data requirement.** Consolidated (SIP) 1-minute bars for every ticker,
from one consistent vendor and one pull. A missing ticker-day aborts the
study rather than silently shrinking the sample (LAW 18). The free IEX
feed carries a small share of each stock's volume. Its bar highs and
lows are not the consolidated tape, and the direction of the resulting
bias is unknown. **A run on IEX bars may report numbers but returns
INCONCLUSIVE (data), whatever they show.** The 2026-10-12 census cannot
settle SIP access: both of its runs were invalid.

**Nothing in this registration is fitted.** Every rule comes from the
source, from H7's conventions, or from the operator's 2.0. No parameter
is chosen on this data, so every trade is out of sample.

### Success criterion, fixed now

Same-day trades across tickers are not independent: one market move
lifts or sinks all 36 together. The unit of inference is therefore the
**session**. Each session's trades are averaged into one session mean,
and the statistics run over session means.

- **CONFIRMED (study-eligible)** requires ALL of:
  - net expectancy (per trade, after friction) **>= +0.10R**;
  - over session means, a one-sided 95% lower bound **> 0** (t > 1.645,
    sessions as the unit);
  - **>= 250 sessions** containing at least one trade;
  - positive net expectancy in **>= half of judged calendar quarters**
    (a quarter is judged at >= 100 trades);
  - **no single ticker contributing more than 20%** of total net R;
  - **break-even friction >= 10 bp** round trip, twice the baseline.
- **FAILED** if the sample is reached on SIP data and any clause is
  missed.
- **INCONCLUSIVE** below 250 trading sessions, or on IEX-only data.

**Why +0.10R and not "> 0".** At a 2R target the break-even win rate is
33%. A strategy sitting at +0.02R loses money once real costs drift above
the 5 bp assumption. The live doctrine this would sit beside measured
+0.18R to +0.32R out of sample. A day-trading setup that cannot clear
+0.10R net is not worth the slot, the PDT exposure or the operator's
attention.

**Why session clustering.** About 36 tickers can fire on each of 500
sessions, and H7's ORB fired almost every day, so the trade count will
run to thousands. Counted as independent trades, they would manufacture
significance out of correlation. Session means cannot.

Per-ticker, per-quarter, per-hour-of-trigger, short-mirror and top-3
splits are computed and reported as **context, never criteria** (LAW 20).

**What CONFIRMED does NOT license.** It makes H-29 eligible for a
decision, nothing more. Before any execution path exists:
- the §38 edge half-life must be measured on the actual execution path,
  as for H-27;
- the macro calendar must be current, because 8:30 ET releases land just
  before the opening range;
- the one-new-setup-at-a-time rule applies, and H-24 and H-28 are queued
  ahead.

The real small account cannot run it at all: a cash account under
$25,000 hits good-faith-violation and pattern-day-trader limits on daily
round trips (RESEARCH_LOG 2026-08-28).

**What may NOT be done before the verdict.** No execution path, no
capital, no paper or live wiring, no entry into the live scan or into a
chat "RUN SEQUENCE". The work exists as study code and nothing else.
Partial results do not license a test position.

**Status:** OPEN — registered, implementation and study to follow.

---

## H-28 — Liquidity rejection at range extremes, ATR-gated

**Registered:** 2026-09-25, BEFORE any detector, harness or backtest for
this strategy exists. The commit carrying this entry precedes the
implementation commit; git history is the timestamp.

**Provenance.** The operator supplied a written specification of "The
Probability Factor / The 3R Rule" (The Rumers, YouTube), including a
Python skeleton. Daily 50-SMA trend bias, prior-session range and swing
levels as liquidity bounds, a 14-period ATR exhaustion gate, and M5
rejection-candle entries targeting the opposite end of the prior
session's range at >= 3:1. Unlike H-27 this is a latency-taker strategy
on liquid index instruments, which is the class this program is built
for — so it is registered on the ordinary H-* terms rather than under a
structural exemption.

**Claim.** After the macro bias and the ATR-exhaustion gate, an M5
rejection at the prior session's range extreme has non-negative
out-of-sample expectancy on liquid index ETFs, and the edge survives at
several times measured friction.

### The supplied skeleton is NOT the registered strategy

Recorded in advance because the differences are material and would
otherwise look like post-hoc tuning:

1. **Look-ahead bias, LAW 11.** The skeleton reads
   `daily_context['close']` and `daily_context['SMA_50']` for the
   session being traded. Today's daily close is not knowable at 10:00
   this morning. **Frozen fix: the macro bias uses the PRIOR completed
   session's close against the PRIOR completed session's 50-SMA**, and
   likewise the 14-ATR is the prior completed session's. Any result
   produced with same-day daily values is inadmissible, not merely
   optimistic.
2. **The ATR exhaustion gate is absent from the skeleton.** §4 lists
   "cumulative move from day low >= 0.70 x ATR" as a pre-condition;
   `evaluate_m5_bar` never checks it. The gate is the strategy's
   distinguishing filter and IS registered — its absence from the
   skeleton is a skeleton bug, not a rule change.
3. **Only the short setup is implemented.** Setup 2 (long) is
   registered on the symmetric terms §4 states.
4. **Sizing ignores `Point_Value`** despite §5A defining it. Irrelevant
   to R-multiple expectancy, and the study is judged in R.
5. **`min(rh, sh)`** makes the swing level inert whenever it sits above
   the range level. The expression is frozen AS WRITTEN — first level
   touched, not the farther one — because that is what the source
   supplied, and substituting a "better" reading before any data is a
   design choice made blind.

### Frozen rules

**Bias (prior session only).** BULLISH if prior daily close > prior
daily 50-SMA; BEARISH if below. Counter-trend entries are **DISABLED**
for the study. §3 offers "reduced size / scalps only / or disabled";
disabled is chosen because it is the only one of the three that adds no
free parameter. The half-size counter-trend variant is reported as
context and cannot change the verdict (LAW 20).

**Levels,** all from completed RTH sessions: Range High / Low = prior
session high / low. Swing High = `high.shift(2).rolling(10).max()`,
Swing Low = `low.shift(2).rolling(10).min()`, frozen exactly as
supplied. ATR_14 = simple rolling mean of True Range (Cutler's, as the
skeleton computes it), NOT Wilder's smoothing — the choice is recorded
so it cannot be swapped later for the one that scores better.

**ATR exhaustion gate.** Session extension measured on RTH bars to the
current M5 bar. Shorts require `(price - session_low) >= 0.70 x ATR`;
longs require `(session_high - price) >= 0.70 x ATR`.

**Entry triggers.** SHORT: bar high >= `min(Range_High, Swing_High)`,
bar closes below that level, `close < open`, and the upper wick
`(high - max(open, close))` is **>= the body** `abs(close - open)`.
LONG: bar low <= `max(Range_Low, Swing_Low)`, bar closes above that
level, and `close > open`.

The asymmetry is the source's — §4 asks for wick rejection on the short
and only `Close > Open` on the long. It is frozen faithfully rather
than tidied, because imposing symmetry before evidence is an invented
rule. The symmetric-long variant is a reported context configuration
that cannot change the verdict.

**Stops, targets, filter.** Short stop = rejection high + 1 tick
($0.01); long stop = local low - 1 tick. Short target = Range Low;
long target = Range High. Entry rejected unless computed R:R >= 3.0.

**Session completion, resolved now because the source leaves it
undefined.** No new entries after 15:00 ET. Any position still open at
16:00 ET is closed at the session close and booked at that R, win or
lose. Without this rule an unfilled target has no defined outcome and
the strategy's expectancy is unmeasurable.

**Intrabar resolution.** If one M5 bar contains both stop and target,
the **stop** is assumed to fill first — the conservative assumption
already used by `mve/intraday_study.py`. Never resolved in the
strategy's favour.

**Instruments: SPY, QQQ, IWM only.** ES / NQ / YM are **OUT OF SCOPE**:
Alpaca provides no futures data and no futures execution, so there is
neither a study path nor a trade path for them. TSLL and leveraged ETPs
are **EXCLUDED** — the program already declined VXX (banned ETP) and
GLD (ETP), and a 2x daily-rebalanced product is a different instrument
whose decay is not what this rule set measures. All three registered
tickers are already in `UNIVERSE`; this registration adds no name.

**Excluded from the criterion entirely: the "Wall Street Raise"
protocol** (§5B). A sizing schedule cannot change per-trade expectancy
— it only reshapes the equity path — so admitting it would let
compounding masquerade as edge (LAW 19). Its consistency gate ("3 green
days of 5, two weeks running") is a discretionary sizing rule, not a
signal rule. Both are reported separately, never as evidence of edge.

**Nothing in this registration is fitted.** Every threshold arrives
from the source; no parameter is selected on this data. Every trade is
therefore out-of-sample by construction, and the walk-forward below
exists to expose regime breadth, not to choose parameters.

**Data requirement.** RTH 5-minute bars plus completed daily bars for
all three tickers, one consistent vendor and pull, corrupt-bar guards
active, half and broken sessions skipped by the existing
`MIN_SESSION_BARS` rule. A missing symbol-day aborts the study rather
than silently shrinking the sample (LAW 18).

**§38 latency gate.** H-27 exists because scalping trips
`EDGE_FASTER_THAN_PIPE`. This strategy should clear it comfortably —
entry is an M5 close and the target is the opposite end of the prior
session's range, so edge half-life is hours against a 10x envelope of
seconds. "Should" is not "does": the half-life is **measured and
reported** on the same terms as H-27, never assumed from the timeframe.

### Success criterion, fixed now

Yearly expanding-window walk-forward, test windows only, judged GROSS
with break-even friction reported — the house convention from H-24 and
H-25, which applies here because index-ETF friction is genuinely small
(the ~2bp round trip `intraday_study.py` already calibrates).

- **CONFIRMED (adoption-eligible)** requires ALL of:
  - gross expectancy **>= 0R**;
  - **n >= 300** closed trades spanning **>= 150 distinct
    session-days**;
  - positive expectancy in **>= half** of judged calendar years (a year
    is judged at >= 20 trades);
  - **break-even friction >= 3x** the 2bp baseline, i.e. the edge still
    survives at >= 6bp round trip.
- **FAILED** if the sample is reached and any clause is missed.
- **INCONCLUSIVE** below n = 300 or below 150 session-days.

**Why n >= 300 and not the house's n >= 50.** The >= 3:1 filter makes
this a low-win-rate payoff: break-even sits near 25%, and at a 30% win
rate the per-trade standard deviation is roughly 1.8R. At n = 50 the
standard error is about 0.26R — wider than the entire edge a working
version of this strategy would produce, so n = 50 could not
distinguish +0.20R from zero. n = 300 brings the standard error near
0.10R, which can. The bar is raised for a stated distributional
reason, not taste, and per house rule it may only be tightened further.

**Why >= 150 session-days.** Two setups can fire on one session and
they are one read of one day's structure, not two independent samples.
Trade count alone is the easiest way to manufacture significance here.

**Why a friction margin instead of a positive-R floor.** At 3:1 a
strategy sitting at exactly 0R gross is a net loser once costs are
paid. Rather than invent an R threshold, the margin is expressed in the
units that actually decide it: the edge must survive 3x real cost
(LAW 14).

Per-ticker, per-year, per-direction, per-setup and counter-trend splits
are computed and reported as **context, never criteria** (LAW 20).

**Adoption is a separate decision.** CONFIRMED means adoption-ELIGIBLE
only. The philosophy's one-new-live-setup-at-a-time sequencing still
applies, and H-24 remains CONFIRMED-but-inactive ahead of it.

**What may NOT be done before the verdict.** No execution path, no
capital, no paper or live wiring, no entry into the live scan. The work
exists as study code and nothing else. Partial results do not license a
test position.

**Status:** OPEN — registered, implementation and study to follow.

---

## H-27 — Momentum scalping survives the retail latency class

**Registered:** 2026-09-25, BEFORE any scanner, state machine, harness
or backtest for this strategy exists. The commit carrying this entry
precedes the implementation commit; git history is the timestamp.

**Provenance.** The operator supplied a written specification of Ross
Cameron's (Warrior Trading) momentum scalping method, sourced from a
"$2k to $100k in 46 Days" challenge account: 5-pillar small-cap
selection, pullback / crossing-candle entry, 1:1 reward:risk, claimed
~70% win rate over 113 trades, claimed +0.40R per trade. The claim is
recorded here verbatim as the thing under test. It is not adopted, and
its provenance — a marketed challenge result — is itself a reason for
the bar below to be set where it is.

**The null, stated plainly so a later reader cannot soften it.** The
null hypothesis is that small-cap momentum scalping has zero or
negative NET edge at retail latency, and that the source's results are
explained by selection and survivorship — one publicized account out of
a population whose losers are not published. This entry does not
presume the method works. It presumes the null and asks what evidence
would overturn it.

**Scope and placement.** If this survives, it is component #10 under
the repo's independence rule — its own tree, its own execution path.
It is NOT wired into RS Options or HoneyDrip: different instrument
class (sub-$20 low-float small caps), different timeframe (10s/1m),
different data tier. It is registered *here* because the H-* discipline
and §38 both live here, and because §38 is what makes this hypothesis
worth registering at all.

### Gate 0 — §38 EDGE_FASTER_THAN_PIPE (structural, evaluated FIRST)

The spec already answers this question by assertion: §38 states "this
system is a latency-taker, not a latency-competitor" and lists
"scalping and 0DTE gamma harvesting are out of scope at this latency
class." The hard rule rejects any setup whose modeled edge half-life is
shorter than a default 10x the measured end-to-end latency envelope,
**regardless of backtest performance.**

Registering H-27 converts that assertion into a measured proposition.
If the gate trips, §38 is vindicated with evidence instead of assumed;
that is a real result and it closes this entry FAILED.

Frozen measurement, so neither side of it can be reshaped later:

- **Latency envelope L** = p95(data age) + p95(order round-trip),
  measured on the actual execution path over >= 500 samples spanning
  both the 07:00-09:30 pre-market window and regular hours. Measured,
  never assumed, never theoretical zero.
- **Edge half-life T-half** = the smallest execution delay d for which
  net expectancy E(d) <= E(0)/2, with d drawn from
  {0, 100ms, 250ms, 500ms, 1s, 2s, 5s, 10s}. E(d) fills the entry from
  the actual tick tape at (trigger_time + d) at the then-prevailing
  offer; stop and target logic are unchanged.
- **Gate:** if T-half < 10 x L, the hypothesis is **REJECTED —
  structurally, regardless of E(0) and regardless of every criterion
  below.** No expectancy number may override it. That is the spec's
  own rule and this entry does not get an exemption from it.

The spec's §6 routing note compounds this and is adopted verbatim:
on zero-commission / wholesaler PFOF routing (Schwab, Webull,
Robinhood, Alpaca), breakout *anticipation* entries are disallowed;
only validated micro-pullback resting orders are admissible.

### Gate 1 — Fill realism (LAW 14), and why bars are inadmissible

The claimed 1:1 uses a cent-level stop at the pullback low against a
target measured in cents. At that resolution a 1-minute bar **cannot
tell you whether the `Prior_Candle_High + $0.01` trigger printed before
or after the low that stops you out.** That intrabar sequencing
ambiguity is larger than the entire claimed edge, and resolving it by
assumption in either direction decides the result before the data does.

Frozen consequence: **a bar-only study is not admissible evidence for
this entry.** The study runs on trades-and-quotes tick data, with:

- intrabar sequencing taken from the actual tick sequence, never assumed;
- entry filled at the prevailing offer or worse (the trigger is
  marketable by construction), never at the trigger price;
- stop filled at the prevailing bid with slippage, gap-through filling
  at the next available print;
- spread carried as measured, not modeled — on $2-$20 low-float names
  at RVOL >= 5 it runs 1-5 cents and widens in the squeeze, which is
  40bp+ round trip on a $5 stock, roughly 8x the swing book's cost;
- LULD halt and resume handled explicitly; a halt is not a silent skip.

The spec's own admission — "expect to capture < 50% of the visual
move" — is an acknowledgement that visible moves overstate achievable
ones. The study therefore reports realized capture rate against the
visually available move as a standing number.

### Frozen rules — the strategy as registered

Thresholds are the operator's specification, taken verbatim and frozen:

1. **Pillar 1 — Price:** $2.00 <= P <= $20.00 (A-quality $5-$10).
2. **Pillar 2 — Gain:** change >= +10.0% (A-setup >= +30.0%).
3. **Pillar 3 — RVOL:** >= 5.0x vs. 50-day SMA volume, compared at the
   same time-of-day (a cumulative-vs-full-day comparison would
   manufacture 5x every morning). Preferred confirmation: day volume
   > 25M shares. Low-volume anticipation entries forbidden.
4. **Pillar 4 — Float:** < 20M shares (high conviction < 10M).
5. **Pillar 5 — Catalyst:** breaking headline in AH or pre-market;
   the no-news sympathy/squeeze exception only when the ticker is the
   #1 leading gainer, at reduced size.
6. **Windows:** optimal 07:00-09:30 ET, secondary 09:30-10:00 ET, hard
   cutoff on new entries at 10:00 ET. All times America/New_York,
   DST-aware.
7. **Entry state machine:** impulse to new HOD on elevated volume ->
   pullback -> buy at `Prior_Candle_High + $0.01`. Stop = pullback low.
8. **1:1 validation gate:** abort unless
   `(Prior_HOD - Entry) >= (Entry - Stop)`. Suppress entirely when
   theoretical upside to prior HOD < $0.10.
9. **Exits:** 50% at prior-HOD retest, trail the runner; hard stop at
   the pullback low; topping tail; doji; volume divergence.
10. **Circuit breakers:** give-back rule (liquidate and halt for the
    day if daily P&L falls to <= 50% of intraday peak P&L); daily max
    loss halt; regime filter (suspend the session after the first two
    leading-gainer breakout setups fail in succession).
11. **Sizing:** 1% of equity risked per trade, consistent with the
    program's existing risk budget. Not specified by the source, so
    frozen here rather than chosen later against results.

**Two of the seven exits cannot be built, and this changes what is
under test.** Exit 3 (abnormally large ask block) and exit 4 (hidden
seller absorption) require Level 2 depth-of-book. Alpaca does not
provide a montage; the Robinhood MCP does not either; both need a
TotalView / DAS-class feed the program does not have. Exit 5 (tape
aggression) is approximated by Lee-Ready trade-side classification
against the prevailing quote, and that approximation is disclosed
rather than presented as the rule it stands in for.

Therefore **what is registered is the bar-and-tape variant, not the
source's method**, and it **may not inherit the source's 70% / 1:1 /
+0.40R figures.** Those figures appear in this entry only as the claim
being tested. If the variant fails, that is not evidence the full
method fails, and the converse is equally barred.

**Ambiguities resolved now, in advance, because each one is an
opportunity to tune against results later:** a pullback is 1-3
consecutive lower-closing 1-minute candles; "tight basing" is <= 3
bars whose combined range <= 50% of the impulse bar's range;
"volume contracts" means mean pullback-bar volume < impulse-bar
volume; a topping tail is an upper wick >= 2x the candle body; a doji
is a body <= 10% of the bar's range; volume divergence is a higher
high on volume below the prior bar's; float is approximated as SEC
`dei:EntityPublicFloat` / price from the most recent filing, with
staleness bounded and disclosed (this is public float in dollars, NOT
true share float, and the substitution is recorded rather than hidden);
catalyst presence is evaluated over [16:00 prior session, 09:30]; the
give-back peak tracks realized plus unrealized P&L intraday; "first two
setups fail" means the session's first two entries both reach their
stop.

**Data requirement.** Trades and quotes tick data for every scanned
candidate across the study period, from one consistent vendor and pull,
with corrupt-tick guards active. A missing or partial symbol-day aborts
the study rather than silently shrinking the sample (LAW 18). Minute
bars alone do not satisfy this requirement — see Gate 1.

**Regulatory constraint, recorded now.** Pattern Day Trader rules cap a
sub-$25,000 margin account at three day trades per five business days.
The strategy is unrunnable as specified below that equity. The paper
account (~$98k) is unaffected for testing; any live decision must state
the account it applies to.

### Success criterion, fixed now

Evaluated in order. Gate 0 and Gate 1 are prerequisites, not tradeable
against performance.

0. **Gate 0 (§38):** T-half >= 10 x L, else REJECTED outright.
1. **Gate 1 (LAW 14):** results produced on tick data under the fill
   model above, else INADMISSIBLE.
2. **CONFIRMED (adoption-eligible)** requires ALL of:
   - **net** expectancy >= **+0.10R**, costs and measured slippage
     deducted — not gross;
   - **n >= 200** closed trades spanning **>= 60 distinct ticker-days**;
   - positive net expectancy in **>= half** of judged calendar months
     (a month is judged at >= 10 trades);
   - **no single ticker-day contributes > 20%** of total net R.
3. **FAILED** if the sample is reached and any clause above is missed.
4. **INCONCLUSIVE** below n = 200 or below 60 ticker-days, however the
   numbers look.

**Why these numbers, written down before the result so the reasoning
cannot be retrofitted:**

- **NET, not gross.** Every other entry in this file judges gross and
  reports break-even, because swing-trading friction is ~5bp against
  expectancies near +0.12R. Scalping inverts that: spread alone is
  40bp+ round trip. A gross criterion here would confirm strategies
  that lose money, so the house convention is deliberately broken and
  the break-even friction level is still reported alongside.
- **+0.10R, not >= 0R.** The claim under test is +0.40R. A zero bar
  would "confirm" a strategy delivering none of its claim while
  consuming more operator attention — pre-market hours, halt risk, live
  tape — than everything else in the program combined. +0.10R is a
  deliberate 4x haircut on the claim: generous to the hypothesis, still
  a real edge, and above the noise floor once scalping costs are paid.
- **60 ticker-days, not just n >= 200.** Scalp trades cluster: ten
  entries on one squeeze are one bet, not ten. Raw trade count alone is
  the easiest way to manufacture significance here, so independence is
  required explicitly.
- **The 20% concentration clause** exists because one 2021-style
  parabolic day can carry an entire result. If it does, that is a
  finding about that day, not about the strategy.
- **Breadth across months** because small-cap momentum is violently
  regime-dependent; a 2021-only edge is a regime artifact.

Per-ticker, per-day, per-window and per-setup-quality (A-setup vs.
baseline) splits are computed and reported as **context, never as
criteria** (LAW 20). Net expectancy is reported beside the live book's
for scale — also context, not a criterion. The thresholds above may be
**tightened** before results and never loosened; that is the only
direction any of them may move.

**Adoption is a separate decision.** CONFIRMED means adoption-ELIGIBLE
only. No activation follows automatically, the philosophy's one-new-
setup-at-a-time sequencing still applies, and because this is a new
component it additionally requires its own execution path, its own
ARMED interlock, and an explicit operator decision naming the account.

**What may NOT be done before the verdict.** No execution path, no
capital, no paper or live wiring, no scanner running against the live
book, and no entry into any tradeable universe. The work exists as
study code in its own tree and nothing else. Partial results do not
license a "small test position" — that is adoption without the verdict.

**Status:** OPEN — registered, implementation and study to follow.

**Source-detail note (2026-09-26, added after the fact — the frozen text
above is NOT edited).** The operator supplied a fuller, transcript-linked
version of the same source ("How I Turned $2,000 into $105,951.28 in 46
Days", `spaw93SAySQ`). It is the same strategy, not a new one: the five
pillars and their A-setup tiers, the execution windows, the pullback /
crossing-candle state machine, the $0.01 trigger, the pullback-low stop,
the 1:1 suppression rule, all seven exits and all four circuit breakers
match what is frozen above. What it confirms, adds, and does not change:

**It confirms a fill model this entry had to choose blind.** Gate 1
assumes the entry is marketable and therefore fills at the offer or
worse. The fuller source says "market/marketable limit buy" outright — so
that fill model is the source's own, not a pessimistic assumption imposed
on it from outside.

**It strengthens Gate 0 in the source's own words.** The fuller document
states that commission-free PFOF routing introduces latency that makes
breakout anticipation dangerous, and that direct-access routing is
"necessary for high-frequency sub-minute executions once capital scales."
That is `EDGE_FASTER_THAN_PIPE` arrived at from the other direction: the
method's own author holds that it needs an execution class this program
does not have and that §38 declines to compete in. Gate 0 is unchanged —
it is now measuring a proposition the source itself doubts at retail
routing.

**It adds an "aggressive" variant that is NOT registered and may not be
used.** Beside the conservative 50%-at-HOD scale, the fuller source
offers holding the full position through the HOD breakout, or ADDING size
into the break in "hot" conditions. The conservative rule stays the
registered one. Adding into a breakout is a different exit-and-sizing
policy; it contradicts the same document's own instruction not to chase
green candles in extended squeezes; and "hot market conditions" has no
measurable definition. Testing it would require its own registration,
never an inherited widening of this one.

**One discrepancy, resolved toward the tighter frozen rule.** The
original specification's regime filter — "if the first two leading-gainer
breakout setups fail in succession, suspend trading for the session" — is
what is frozen. The fuller source is vaguer: "curtail trading and widen
entry thresholds." Widening thresholds after losses is the opposite of a
circuit breaker, so the frozen version stands.

**Detail recorded but not promoted to a rule:** pullbacks may print
bottoming tails or wicks as well as lower closes; the Level 2 ask block
tends to sit at round numbers; the sympathy heuristic is more specific
than registered (a >1,000% runner, then same-structure names hitting
scanners up >100% on extreme early volume); and the source claims ten
years of its own statistics behind the RVOL floor. None of this moves a
frozen threshold, and the source's own statistics are not evidence in
this program (LAW 19, LAW 20).

---

## H-26 — Second expansion: sector coverage the universe has never held

**Registered:** 2026-09-12, BEFORE the candidate set or any study code
exists. The commit carrying this entry precedes the implementation
commit; git history is the timestamp.

**Provenance.** The operator asked whether seven names (TSLA, OUST,
ISRG, AMBA, CGNX, AME, COPR) should be added, supplying analyst
consensus ratings and 12-month price targets for each. The ratings are
NOT an input here and were not used: this program selects universe
members on market structure — options depth, cluster coverage, price
structure able to carry a doctrine contract — and measures edge
cross-sectionally. A "Buy / $535 target" changes nothing about whether
a detector fires. Six of the seven were declined on structure (below);
the useful question underneath was the general one — which names would
add genuine coverage — and this entry is the structurally-selected
answer to it.

**Claim.** The live doctrine as it stands today — ACTIVE_SETUPS =
(RS-02, H-25), with the adopted filters H2b / H4b / H15a — has
non-negative out-of-sample expectancy on the candidate names below, and
adding them does not degrade the combined universe's edge.

**What is different from H-23, stated in advance.** H-23 measured a
single setup (RS-02). The live book now runs two. This study therefore
pools the candidate trades from BOTH active setups and judges the
criterion on the pooled population — that is what the live scanner
will actually trade on these names. Per-setup splits are reported as
context, not as criteria (LAW 20): a cohort that passes pooled but
fails on one setup alone is still a PASS, and the reverse is still a
FAIL. No per-setup cherry-picking.

**The candidates, fixed now — selected on STRUCTURE only**, with live
measurements recorded at registration. Chain depth is the expiration
count and total listed contracts; the spread is measured on the CALL
whose delta is nearest 0.60 in the 2026-10-16 expiry, the doctrine's
21–60 DTE window:

| Ticker | Cluster | Sector ETF | Price | Mkt cap | Avg vol | Chain (exp/contracts) | 0.60δ strike | Bid/Ask | Spread |
|---|---|---|---|---|---|---|---|---|---|
| FCX | materials (new) | XLB | $72.73 | $104B | 7.3M | 17 / 1,094 | 70 (δ0.63) | 5.90 / 6.10 | **3.3%** |
| NEM | materials (new) | XLB | $128.09 | $135B | 5.7M | 16 / 1,580 | 125 (δ0.60) | 8.65 / 9.30 | **7.2%** |
| CCJ | energy (3rd) | XLE | $100.74 | $44B | 1.6M | 13 / 1,066 | 100 (δ0.55) | 6.65 / 6.90 | **3.7%** |
| NEE | utilities (new) | XLU | $83.43 | $174B | 10.8M | 16 / 1,022 | 82.5 (δ0.56) | 2.91 / 3.15 | **7.9%** |
| SO | utilities (new) | XLU | $87.17 | $101B | 7.2M | 16 / 1,002 | 87.5 (δ0.52) | 1.60 / 2.70 | 51.2% |
| DHI | homebuilders (new) | XLY | $142.75 | $40B | 1.7M | 16 / 1,108 | 140 (δ0.60) | 7.40 / 9.30 | 22.8% |
| LEN | homebuilders (new) | XLY | $79.60 | $20B | 2.3M | 16 / 978 | 80 (δ0.51) | 2.40 / 4.70 | 64.8% |
| UNP | rail (new) | XLI | $289.62 | $172B | 1.3M | 17 / 1,776 | 285 (δ0.60) | 11.50 / 13.30 | 14.5% |
| PLD | real_estate (new) | XLRE | $137.34 | $133B | 2.3M | 10 / 552 | 135 (δ0.60) | 5.20 / 6.40 | 20.7% |
| ISRG | health_devices (new) | XLV | $366.70 | $130B | 2.1M | 18 / 2,468 | 355 (δ0.64) | 21.80 / 25.60 | 16.0% |

Measurement provenance, recorded so the numbers can be audited: all
rows measured post-close via the TradingView feed — FCX, NEM, CCJ,
NEE, DHI, UNP, PLD, ISRG and every chain-depth figure on 2026-09-05
(41 DTE); SO and LEN prices and spreads on 2026-09-12 (34 DTE), which
is why their prices differ from the same-day snapshot of the others.
**Open interest is not in this feed and was therefore NOT verified** —
the registered MIN_OPEN_INTEREST = 100 floor is enforced live and
fail-closed inside `select_contract`, so an OI-thin contract is
refused at trade time rather than screened here. Stating that gap
rather than implying a check that did not happen.

**The spread bar is an OPTIONS-track criterion, not a study gate.**
This distinction is frozen now because it would otherwise be tempting
to blur later. The study measures the STOCK doctrine, which needs only
daily bars; a wide options chain cannot make a stock's breakout edge
better or worse. What a wide chain does mean is that the name cannot
carry the options overlay economically. So: a candidate that fails the
spread bar stays in the STUDY (its stock trades are measured like any
other) and, if the cohort is CONFIRMED and adopted, is tradeable as
stock while the options cycle's existing MAX_SPREAD_PCT check declines
its contracts on its own. No name is silently dropped from the study
for a reason the study does not measure.

**Pre-specified exclusion rule, fixed now.** Post-close marks are
systematically wider than intraday ones, so the table above is
suggestive, not conclusive. On the first OPEN-MARKET measurement taken
after this registration, any candidate whose 0.60-delta spread exceeds
MAX_SPREAD_PCT (10%) is recorded in a dated implementation note as
options-ineligible — and STAYS IN the study per the paragraph above.
On the evidence in hand, SO (51.2%) and LEN (64.8%) are the likely
ineligibles, with DHI, PLD, ISRG, UNP borderline; FCX, NEM, CCJ and
NEE already pass even on post-close marks. Naming the expected outcome
in advance is the point: it cannot be quietly revised after results.

**Cluster assignments, frozen, with the reasoning.** FCX (copper) and
NEM (gold) are both GICS Materials and share one `materials` cluster
even though their drivers differ — when in doubt, group, because the
§78 cluster cap is a risk control and the tighter reading is the safe
one. CCJ is GICS Energy (uranium) and joins `energy` beside XOM/CVX;
XLE is an imperfect RS_sector benchmark for a uranium miner and that
imperfection is recorded here rather than solved by inventing a
benchmark. UNP takes its own `rail` cluster: a railroad is not the
aerospace pair (BA/RTX) and not the airlines (AAL/DAL), and a
single-name cluster is honest here because nothing else in the
universe co-moves with it. ISRG takes `health_devices` rather than
joining `healthcare`: this is the argument JNJ lacked when it was
rejected at H-23 — an insurer (UNH) and two pharma names (ABBV, PFE)
do not share a device/robotics business's drivers. The risk in that
call is that a 4th healthcare name effectively widens healthcare
exposure past what one cluster cap would allow, and that risk is
stated here, in advance, as the cost of the choice.

**Evaluated and REJECTED at registration**, so the rejections cannot
be quietly revisited after results exist:

- **TSLA** — already in UNIVERSE since 2026-08-16. Not a candidate.
- **CPPMF** (Coppernico Metals, $0.29, $57M cap) — OTC, no listed US
  options, penny price. The PLUG rejection reasons compounded; Alpaca
  cannot trade it.
- **OUST** ($2.6B) and **AMBA** ($2.8B) — small caps, and semis is
  already 3-deep (NVDA/AMD/MU). The AVGO/INTC/QCOM rejection
  (concentration, not coverage) applies, plus every name in the
  universe to date is large or mega cap: the measured edge has never
  been tested on small caps, so adding them is a bet, not an extension.
- **CGNX** (4 expiries / 124 contracts, 15.4% at δ0.63) and **AME**
  (5 / 308, 21.3% at δ0.68) — the two thinnest chains screened by a
  wide margin; both would also sit in industrials beside BA/RTX.
- **FSLR** — GICS semiconductors, which makes it the 4th semi.
- **LIN** ($478) and **GLD** ($407) — a doctrine call on an underlying
  this expensive costs several times the 1% risk budget at current
  equity (the LLY/CAT precedent); GLD is additionally an ETP whose
  exposure NEM already covers.
- **NUE** (776K shares/day) — thinnest equity liquidity screened.
- **GM** — ev_auto 3rd (TSLA, F). **CRWD** — software 4th (PLTR, ORCL,
  CRM). **RCL / CCL** — cruise lines move on the same travel-demand
  story as the airlines cluster: correlation, not coverage.

**Data requirement.** One consistent daily-bar pull for BOTH arms —
every incumbent, every candidate, benchmark and all sector ETFs
(including the three new ones, XLB / XLU / XLRE) from the same vendor
in the same backfill, corrupt-bar guards active. A missing ticker
aborts the study (LAW 18); it never silently shrinks an arm. All ten
candidates are long-established listings, so unlike H-23 this cohort
has no young-listing caveat.

**Success criterion, fixed now.** Yearly expanding-window walk-forward
(`yearly_splits`, MIN_TRAIN_YEARS=3), test windows only, pooled across
ACTIVE_SETUPS as of registration, judged GROSS with the break-even
cost reported:

- **CONFIRMED (adoption-eligible)** if candidate-only pooled
  expectancy ≥ 0R at **n ≥ 50** closed candidate trades, AND
  combined-universe expectancy ≥ baseline − 0.05R (both arms from the
  same pull).
- **FAILED** if candidate-only pooled expectancy < 0R at n ≥ 50, OR
  the combined universe drags more than 0.05R below baseline.
- **INCONCLUSIVE** below n = 50, regardless of how the numbers look.

The n ≥ 50 bar is deliberately stricter than H-23's n ≥ 30: two pooled
setups over ten names will clear it easily, and it matches the bar the
two most recent registrations (H-24, H-25) already use. Tightening a
threshold before seeing results is the only direction it may move.

**Adoption is ALL candidates or NONE.** Per-ticker cherry-picking
after seeing results is prohibited — keeping only the names that
backtested well is selection bias wearing a lab coat. If the list
fails, a narrower list may be registered later as a NEW entry with a
written structural rationale, never by editing this one.

**What may NOT be done before the verdict.** The candidates do not
enter the tradeable `UNIVERSE`, the live scan, or the paper trader.
They exist only in `H26_CANDIDATE_UNIVERSE` (a fetch/study set), and
the study reads them only through its own runner. H-23's
`CANDIDATE_UNIVERSE` is NOT reused or mutated — it stays frozen for
that study's reproducibility.

**Status:** OPEN — registered, implementation and study to follow.

---

## H-23 — Universe expansion holds the RS-02 edge

**Registered:** 2026-08-27, BEFORE the study module or any backtest on
the candidate names existed. The commit carrying this entry precedes the
commit implementing `mve.expansion_study`; git history is the timestamp.

**Why an expansion at all.** The operator asked how to grow the account
faster. The honest levers are expectancy and trade frequency; the 22-name
universe produces ~25 RS-02 signals a year. A structurally-selected
expansion raises frequency at (if this hypothesis holds) the same
per-trade edge, and accelerates every forward test in this file
(FWD-1/2/3 all wait on sample size). It also widens the set of
micro-affordable names for the sub-$500 override account.

**Claim.** RS-02, with the adopted filters exactly as they stand today
(H2b 200-day regime, H4b 12-1 momentum ≥10%, H15a 2% gap cap), has
non-negative out-of-sample expectancy on the candidate names below, and
adding them does not degrade the combined universe's edge.

**The candidates, fixed now — selected on STRUCTURE only** (options
depth, cluster coverage, price structure able to carry doctrine
contracts), with live prices recorded at registration (2026-08-27):

| Ticker | Cluster | Sector ETF | Price | Micro-affordable |
|---|---|---|---|---|
| UNH | healthcare (new) | XLV | $395 | no |
| ABBV | healthcare (new) | XLV | $258 | no |
| PFE | healthcare (new) | XLV | $28 | yes |
| BA | industrials (new) | XLI | $210 | no |
| RTX | industrials (new) | XLI | $212 | no |
| T | telecom (new) | XLC | $25 | yes |
| VZ | telecom (new) | XLC | $49 | yes |
| V | payments (new) | XLF | $380 | no |
| PYPL | payments (new) | XLF | $61 | yes |
| COIN | crypto_fin (new) | XLF | $191 | no |
| HOOD | crypto_fin (new) | XLF | $110 | yes |
| SOFI | financials | XLF | $19 | yes |
| ORCL | software | XLK | $152 | no |
| CRM | software | XLK | $252 | no |
| CVX | energy | XLE | $200 | no |
| F | ev_auto | XLY | $14 | yes |

Evaluated and REJECTED at registration, so the rejections cannot be
quietly revisited after results exist: MSTR (leveraged single-asset
proxy whose premium-to-holdings can compress structurally — the
mechanism standard behind the VXX/UVXY ban extends to it), AVGO, INTC,
QCOM (semis already 3-deep; concentration, not coverage), COST, HD
(consumer already 3-deep), LLY, CAT (a doctrine call on a ~$800-1,200
underlying costs several times the 1% risk budget at current equity —
equity-only names add cluster weight without serving the options
track), JNJ (healthcare 4th, no distinct structure over the three
kept), GE (aerospace already covered by BA+RTX).

**Data requirement.** One consistent daily-bar pull for BOTH arms —
every incumbent, every candidate, benchmark and sector ETFs from the
same vendor in the same backfill, corrupt-bar guards active. A missing
ticker aborts the study (LAW 18); it never silently shrinks an arm.
Young listings (COIN, HOOD, SOFI — 2021; PLTR already in-universe —
2020) contribute their full real history; the H4b filter already
fail-closes their first ~13 months.

**Success criterion, fixed now.** On the yearly expanding-window
walk-forward (benchmark-span windows, MIN_TRAIN_YEARS=3), test windows
only, measured inside the combined universe:

- **CONFIRMED** if candidate-only expectancy ≥ 0R at **n ≥ 30 candidate
  trades**, AND combined-universe expectancy ≥ baseline − 0.05R (both
  arms from the same pull).
- **FAILED** if candidate-only expectancy < −0.05R at n ≥ 30, OR the
  combined universe drags more than 0.05R below baseline.
- **INCONCLUSIVE** below n = 30, regardless of how the numbers look.

**Adoption is ALL candidates or NONE.** Per-ticker cherry-picking after
seeing results is prohibited — keeping only the names that backtested
well is selection bias wearing a lab coat, the exact failure H-22's
control exposed. If the list fails, a narrower list may be registered
later as a NEW entry with a written structural rationale, never by
editing this one.

**What may NOT be done before the verdict.** The candidates do not
enter the tradeable `UNIVERSE`, the live scan, or the paper trader.
They exist only in `CANDIDATE_UNIVERSE` (a fetch/study set), and the
study reads them only through `mve.expansion_study`.

**Status:** OPEN — registered, awaiting the study run (needs a machine
that can reach the bar vendors: the operator's Mac, or the
`rs_expansion_study` GitHub Actions job).

**Verdict (2026-08-28). CONFIRMED by the registered criterion.** The
study ran on a single 20-year pull (Actions run 33140266618, report
committed as `docs/reports/expansion_study.txt`), 18 expanding-window
test years:

    baseline (22)     n=  846  +0.133R  wr 52%  total +112.2R
    candidates only   n=  420  +0.135R  wr 52%  total  +56.7R
    combined          n=1,266  +0.133R  wr 52%  total +168.9R

Candidates-only expectancy ≥ 0R at n ≥ 30: met, 14x over the minimum
sample. Combined within 0.05R of baseline: met exactly — the delta is
zero at the reported precision, with the candidates fractionally ahead.
Frequency rose ~50% at unchanged per-trade edge, which is precisely the
mechanism the registration predicted and nothing more.

Honest notes that travel with the verdict: four candidates were
individually negative (PFE −0.126R, T −0.199R, V −0.169R, VZ −0.039R)
on per-ticker samples of 18–32 trades — noise-sized, reported for
context, and NOT actionable: per-ticker cherry-picking after seeing
results is prohibited above. This pull's baseline (+0.133R) also sits
above the H20 holdout figure (+0.117R) — a different vendor and a test
span that includes the flattering 2021–2026 years; the comparison
between arms is internally consistent, which is what the criterion
measures.

**Adoption (all 16 or none) is the operator's decision and has not
been taken as of this verdict.** The candidates remain non-tradeable
until the operator gives the word.

**Adoption (2026-08-28, operator decision):** ADOPTED, all 16, the
same day the verdict was recorded. The cohort entered `UNIVERSE` with
its registered clusters and sector benchmarks; the ten at-registration
rejections stayed out; the guard tests flipped from candidates-stay-
out to cohort-stays-exactly-as-registered. Live universe: 38 names.

---

## H-24 — Failed-breakdown reclaim, long

**Registered:** 2026-08-28, BEFORE any detector or study code exists.
The commit carrying this entry precedes the implementation commit; git
history is the timestamp.

**Provenance.** The fixed-capital philosophy's "forced participation"
proxy (`docs/FIXED_CAPITAL_PHILOSOPHY.md` §13: break of a level, failed
continuation, return through the level, normal volume, market not
contradicting, entry after the retest confirms), translated to daily
bars and to the long-only side this program is allowed to trade (§87):
the tradeable version of a failed move is a failed BREAKDOWN — sellers
break support, the break attracts no follow-through, and the reclaim
strands them. This is a mean-reversion-timed entry inside an intact
trend, mechanically different from RS-02's strength-breakout: RS-02
buys a stock making new highs; H-24 buys one that just survived a trip
below support. The two cannot fire on the same bar (a close above the
prior 20-day high cannot also be a reclaim of the prior 20-day low).

**Frozen rules — daily bars; every reused number imports the existing
constant, never re-types it:**

1. **Level:** the prior 20-day low (`RS02_BREAKOUT_LOOKBACK` window,
   excluding the latest bar — the mirror of RS-02's prior-high).
2. **Break:** at least one of the last 3 bars CLOSED below that level
   (a close, not a wick — "a visible break"). The 3-bar window is the
   one genuinely new number in this registration
   (`RECLAIM_WINDOW = 3`, CALIBRATE): the document's "holds on a
   retest" reads as days, not weeks, and it is frozen here before any
   result exists.
3. **Reclaim (the signal bar):** the latest bar closes back ABOVE the
   level.
4. **Volume:** signal-bar relative volume ≥ 1.0 — the document's "at
   least normal," which is the existing RS-01 volume standard.
5. **Market context:** benchmark return ≥ `RS02_BENCH_MIN_RETURN`
   (−2%) — "the broader market is not contradicting."
6. **Trend context — frozen choice, stated in advance:** H2b applies
   (stock above its own 200-day SMA; a reclaim in a broken long-term
   trend is a falling knife, not trapped sellers). H4b does NOT apply:
   requiring +10% 12-1 momentum would collapse the population into
   near-RS-02 extension, and the mechanism under test is trend-intact
   dip-survival, not extension. Fails closed under 200 bars of history.
7. **Stop:** the standard 5-day swing-low invalidation every setup
   already uses (`INVALIDATION_LOOKBACK`) — the breakdown episode's low
   by construction. **Entry:** next open, H15a limit cap. **Exits:**
   the doctrine bracket unchanged — +3R target, stop, 15-bar time exit.
   Zero new exit machinery, so exits are not a hidden degree of
   freedom.

**Success criterion, fixed now.** Yearly expanding-window walk-forward
(`yearly_splits`), test windows only, on the tradeable UNIVERSE as of
the study run (recorded in the report), one consistent data pull,
corrupt-bar guards active, judged GROSS with the break-even cost
reported (consistent with every prior verdict):

- **CONFIRMED (adoption-eligible)** if aggregate out-of-sample
  expectancy ≥ 0R at **n ≥ 50** closed trades (the philosophy's own
  minimum initial sample), AND expectancy is positive in at least half
  of the judged test windows (a window counts when it holds ≥ 10
  trades) — one lucky year must not carry the verdict.
- **FAILED** if aggregate < 0R at n ≥ 50, or fewer than half the
  judged windows are positive.
- **INCONCLUSIVE** below n = 50, regardless of how the numbers look.

**What CONFIRMED does and does not do.** It makes the setup
adoption-ELIGIBLE. Activation into `ACTIVE_SETUPS` is a separate
operator decision (§60), one new live setup at a time per the
philosophy's own sequencing rule, sharing `MAX_OPEN` and the cluster
caps with RS-02 — never a private allocation. A FAILED verdict stays in
this file; a re-parameterized variant registers as a new entry.

**Status:** OPEN — registered, implementation and study to follow.

**Implementation notes (2026-08-28, added after the fact — the frozen
text above is NOT edited).** Two places the prose needed an exact
reading, resolved before any result existed:

1. *The level window ends before the reclaim window.* Read literally,
   "the prior 20-day low excluding the latest bar" would include the
   break bars themselves — and a bar can never CLOSE below the minimum
   LOW of a window containing itself, making rule 2 unsatisfiable. The
   only satisfiable reading, implemented: the level is the 20-day low
   of the window ending immediately before the last `RECLAIM_WINDOW`
   bars, so the level predates the break it must be broken by.
2. *"The last 3 bars"* means the 3 bars immediately preceding the
   signal bar (the signal bar itself closed above and cannot be the
   break).
3. The H2b trend condition is embedded IN the detector, so every
   research run of this setup carries it — there is no unfiltered
   variant to accidentally study.

**Verdict (2026-09-02). CONFIRMED by the registered criterion.** The
study ran on a single 20-year pull (Actions run 33236497138, report
committed as `docs/reports/setup_study.txt`), 18 expanding-window test
years on the 38-name universe, H15a entry cap applied:

    n=604   +0.123R   wr 45%   total +74.3R   (GROSS)
    net at 5bp: +0.088R    linear break-even ~18bp

Aggregate ≥ 0R at n ≥ 50: met, 12x over the minimum sample. Breadth:
positive expectancy in 10 of 18 judged windows (every window held ≥ 10
trades) — the ≥-half clause met. The committed overlap accounting:
2 of 604 filled trades (0%) share a (ticker, signal-date) with RS-02 —
the registration's mechanical-distinctness claim held; this is added
coverage, not a re-timing of RS-02's trades.

Honest notes that travel with the verdict: win rate is 45% versus
RS-02's 52% — the edge is carried by payoff, not hit rate, so losing
streaks will run longer than the live book's; and the worst window
(2014: −0.43R on 42 trades) shows the setup can lose for a full year.
Per-window numbers are context, not criteria (LAW 20).

**CONFIRMED makes H-24 adoption-ELIGIBLE only. No activation decision
has been taken as of this verdict** — entry into `ACTIVE_SETUPS` is
the operator's separate call, one live setup at a time, sharing
`MAX_OPEN` and the cluster caps with RS-02.

**Activation status (2026-09-02, operator decision):** NOT activated.
The operator took H-25 for the one-at-a-time slot; H-24 stays
CONFIRMED and adoption-eligible, activatable only by a later separate
decision.

---

## H-25 — Pullback-and-reclaim, long

**Registered:** 2026-08-28, same commit-order discipline as H-24.

**Provenance.** The fixed-capital philosophy's priority-1 strategy
(`docs/FIXED_CAPITAL_PHILOSOPHY.md` §5): "identify a security in an
established daily trend; wait for a controlled pullback toward a
support or moving-average zone; enter only after price reclaims the
level with acceptable volume and market context; define invalidation
below the recent swing low." Buying strength on a discount inside a
trend, versus RS-02's buying strength at new highs — entry timing is
the difference under test.

**Frozen rules — this registration introduces NO new numeric
parameter; every threshold is an existing constant reused:**

1. **Established trend:** H2b AND H4b, both adopted filters verbatim —
   close above the 200-day SMA and 12-1 momentum ≥ +10%. "Established
   daily trend" is exactly what they already measure. Fails closed
   under ~13 months of history.
2. **Controlled pullback:** at least one of the last 5 bars
   (`INVALIDATION_LOOKBACK` window) CLOSED below the 20-day SMA
   (`RS01_STRUCTURE_SMA` — the moving-average zone the codebase
   already defines).
3. **Reclaim (the signal bar):** the latest bar closes back ABOVE the
   20-day SMA.
4. **Volume:** signal-bar relative volume ≥ 1.0 ("acceptable volume,"
   the RS-01 standard).
5. **Market context:** benchmark return ≥ `RS02_BENCH_MIN_RETURN`.
6. **Stop:** the standard 5-day swing-low invalidation (the pullback
   low by construction). **Entry:** next open, H15a cap. **Exits:**
   doctrine bracket unchanged.

**Overlap accounting, committed in advance:** the study reports how
many H-25 signals coincide with an RS-02 signal on the same
ticker-date. A setup that mostly re-times RS-02's trades adds
correlation, not coverage, and the report must say which it is.

**Success criterion, fixed now:** identical machinery and thresholds to
H-24 — CONFIRMED at aggregate OOS expectancy ≥ 0R with n ≥ 50 AND
positive in ≥ half of judged (≥10-trade) windows; FAILED and
INCONCLUSIVE as in H-24; GROSS with break-even reported; universe and
data-pull rules as in H-24. Activation is a separate operator decision,
one live setup at a time.

**Status:** OPEN — registered, implementation and study to follow.

**Implementation notes (2026-08-28, added after the fact — the frozen
text is NOT edited).** The 20-day SMA is the ROLLING SMA evaluated at
each bar (a pullback bar is compared to the SMA as of that bar, not
today's); "the last 5 bars" means the 5 bars immediately preceding the
signal bar; both trend conditions (H2b and H4b) are embedded in the
detector itself. The committed overlap report is measured on FILLED
trades' (ticker, signal-date) pairs — the backtester records tickered
signal dates only for fills — a slightly narrower measure than "all
signals," disclosed here rather than silently substituted. Shared
corner case for both entries, resolved toward no verdict: n ≥ 50 with
NO single window reaching 10 trades leaves the breadth clause
unjudgeable and returns INCONCLUSIVE, never a convenient pass.

**Verdict (2026-09-02). CONFIRMED by the registered criterion.** Same
study run as H-24 (Actions run 33236497138, one consistent pull,
report `docs/reports/setup_study.txt`):

    n=2,009   +0.116R   wr 47%   total +232.4R   (GROSS)
    net at 5bp: +0.086R    linear break-even ~19bp

Aggregate ≥ 0R at n ≥ 50: met, 40x over the minimum sample. Breadth:
positive expectancy in 12 of 18 judged windows. The overlap accounting
committed in advance: 70 of 2,009 filled trades (4%) share a
(ticker, signal-date) with RS-02 — this is coverage, not correlation;
the setup is not re-timing RS-02's trades.

Honest notes that travel with the verdict: H-25 fires roughly 1.6x as
often as RS-02 itself on the same universe (2,009 vs 1,266 filled
test-window trades in the expansion study's combined arm) — by trade
count it would be the dominant setup if activated, which raises the
practical weight of its bad regimes: 2022 was −0.35R on 47 trades
(pullback-buying in a downtrend year hurts even behind H2b + H4b),
and the two most recent windows sit near zero (2025 +0.09R,
2026 −0.14R partial). Per-window numbers are context, not criteria
(LAW 20).

**CONFIRMED makes H-25 adoption-ELIGIBLE only. No activation decision
has been taken as of this verdict** — and the philosophy's own
sequencing rule (one new live setup at a time) means H-24 and H-25
cannot both activate in the same step even if the operator wants both
eventually.

**Activation (2026-09-02, operator decision):** ACTIVATED — H-25
entered `ACTIVE_SETUPS` alongside RS-02, chosen over H-24 for the
first slot (larger sample, broader window breadth, fastest forward
evidence). It shares `MAX_OPEN`, sizing, the H15a cap, and every
survival gate with RS-02 — no private allocation. H-24 remains
CONFIRMED and adoption-eligible but NOT active; per the sequencing
rule it may activate only by a later, separate operator decision,
naturally after H-25 has forward fills to judge.

---

## H-22 — Cross-sectional momentum, long only

**Registered:** 2026-08-23, before any implementation exists. The study
is deliberately NOT written yet.

**Mechanism, stated first.** Jegadeesh & Titman (1993): rank assets
against EACH OTHER and the leaders keep leading over 3-12 month
horizons. It is among the most replicated anomalies in finance —
out-of-sample across forty years, dozens of markets and several asset
classes.

This is a genuinely different claim from RS-02, not a variant of it:

| | RS-02 (adopted) | H-22 |
|---|---|---|
| basis | absolute — is THIS stock breaking out? | relative — which names are strongest? |
| trigger | event-driven (a breakout happens) | calendar-driven (monthly rebalance) |
| exposure | episodic, often flat | continuously invested while names qualify |
| exit | stop / target / 15-day cap | the next rebalance |
| bet | this breakout continues | relative strength persists across a universe |

**Every parameter is fixed here, and none is fitted to this data.**
Each comes from published literature or from already-adopted doctrine,
which is what makes the test meaningful despite the windows having been
glimpsed:

- **Universe:** the 21 non-benchmark tickers already in
  `mve/universe.py`. No additions, no substitutions.
- **Ranking metric:** 12-1 momentum via the existing `mom_12_1`
  (`MOM_LOOKBACK` 252, `MOM_SKIP` 21). Reused deliberately so the study
  introduces no new free parameter.
- **Rebalance:** first trading day of each month, ranked on the prior
  close, filled at that day's open — the same point-in-time discipline
  as every other study here.
- **Holdings:** two arms, top 3 and top 5, equal weight. Both are
  counted against multiple comparisons.
- **Eligibility:** a name must sit above its own 200-day SMA
  (`above_sma`, adopted doctrine). Fewer qualifiers means a smaller
  book; zero means fully in cash.
- **Exit:** at the next rebalance. **No stop loss** — this is the point
  of difference, not an oversight, and it is why R-multiples do not
  apply.
- **Costs:** charged, never gross. Monthly rebalancing of 3-5 names
  turns over far more than RS-02's ~25 trades a year, so a gross result
  would flatter this strategy more than anything tested so far.

**Measurement.** Portfolio-level CAGR, Sharpe, max drawdown, and
turnover. NOT R-multiples: with no stop there is no R, and quoting one
would invite a false comparison against RS-02's +0.117R.

**Benchmark: SPY buy-and-hold over the identical window, costs
included.** This is the honest bar. A long-only, near-always-invested
strategy that cannot beat the index does not justify its complexity,
however good its absolute return looks in a bull decade.

**Windows.** TRAIN <= 2020-12-31, TEST >= 2021-01-01 — stated with the
caveat that since nothing is fitted, the split is a consistency check
rather than a true holdout. Disagreement between the windows is itself
the finding.

**Success criteria, fixed now.**

- **CONFIRMED** if, in BOTH windows, Sharpe exceeds SPY buy-and-hold
  Sharpe AND max drawdown is no worse than SPY's, over at least 60
  rebalances total.
- **FAILED** if either window's Sharpe falls below SPY's.
- **INCONCLUSIVE** below 60 rebalances, regardless of how the numbers
  look.

**A handicap recorded in advance, so a failure is read correctly.** The
published effect is strongest in the LONG-SHORT spread; the short leg
is prohibited here (§87, long premium only). A long-only version keeps
the market beta and drops half the factor, so it is a weaker test than
the literature's. H-22 may fail even if cross-sectional momentum is
real — that outcome means "not capturable long-only in 21 names", not
"the factor is false".

**What confirmation would NOT license.** It is a portfolio strategy
needing 3-5 simultaneous positions rebalanced monthly — incompatible
with the current account, and awkward with long-premium options (buying
calls on five names every month, at the costs `paper/option_costs.py`
is now measuring). It does not modify RS-02 and would not replace it;
it would earn the right to be measured alongside it, and a separate
adoption decision.

**Implementation note (2026-08-23, added after the fact — the claim
above is NOT edited).** The entry says "the 21 non-benchmark tickers".
`UNIVERSE` actually holds 22, none of them the benchmark; the 21 was a
miscount here, not a different universe. The binding intent — the
existing universe, no additions or substitutions — is what
`mve.cross_sectional` uses. Recorded rather than silently reconciled,
because editing a registration to match the code is how
pre-registration stops meaning anything.

**Status:** OPEN — implemented in `mve.cross_sectional`, awaiting a run
against real bars.

**Verdict (2026-08-24).** FAILED, both arms, by the registered
criterion — train drawdown (TOP3 -55.0%, TOP5 -54.5%) worse than SPY's
-52.9%. Sharpe beat SPY in both windows for both arms; the criterion
required BOTH clauses and the drawdown clause was the one that bound.

The control added post-hoc (`universe_buy_hold`: hold every eligible
name, no ranking) makes the failure more informative than a bare FAILED
would suggest. Against the control, in EVERY window, on BOTH
risk-adjusted measures:

    TOP3 train: Sharpe 1.00 vs control 1.01 (-0.01)   DD -55.0% vs -50.5% (worse by 4.6pp)
    TOP3 test:  Sharpe 1.06 vs control 1.18 (-0.12)   DD -42.7% vs -32.6% (worse by 10.1pp)
    TOP5 train: Sharpe 1.03 vs control 1.01 (+0.02)   DD -54.5% vs -50.5% (worse by 4.0pp)
    TOP5 test:  Sharpe 0.96 vs control 1.18 (-0.22)   DD -43.0% vs -32.6% (worse by 10.4pp)

Concentrating to 3-5 names raised nominal CAGR (TOP3 test +45.6% vs
control's +26.8%) but did NOT raise Sharpe — it fell in 3 of 4 windows,
most sharply on test, the window that matters most for judging whether
this generalizes. The extra CAGR is concentration risk, not selection
skill: fewer names means more variance, which mechanically lifts CAGR
under compounding without improving return per unit of risk. The
handicap recorded above (long-only drops the literature's short leg)
remains true, but does not rescue this: even the handicapped long-only
version underperforms its own no-selection control on every
risk-adjusted measure, which a genuine long-only momentum edge would
not do.

Read together with the eligibility row (mean 12-15 names qualify per
month; the filter is a real cut, not "top 3 of 3") this is a clean
result, not an underpowered one: cross-sectional momentum ranking, on
top of the adopted trend filter, adds concentration and subtracts
risk-adjusted return, in this universe, on both measures, in both
windows.

**FAILED. Not adopted. No further work planned** — a null result this
clean does not call for retuning TOP_N or the rebalance frequency; that
would be searching for the one configuration where concentration
happens to pay, which is exactly the multiple-comparisons trap this
project's guards exist to catch.

---

## How to close an entry

Add a dated verdict line to the entry, append the reasoning to
`RESEARCH_LOG.md`, and leave the original text untouched. Editing a
registered claim to match its result destroys the only thing this file
is for.
