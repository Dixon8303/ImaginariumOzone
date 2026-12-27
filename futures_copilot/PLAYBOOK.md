# Futures Co-Pilot Playbook

The trading plan, the way a session is run against it, every place the engine had to read between the plan's lines, and what a set of results can and cannot prove.

Decision support only. Nothing in this folder places, changes or cancels an order. The trader is the only one who touches the broker.

| Section | Written for |
|---|---|
| [1. The plan](#1-the-plan) | Everyone. This is canon. |
| [2. Who does what](#2-who-does-what) | Everyone |
| [3. Running a session](#3-running-a-session) | The co-pilot |
| [4. The five criteria as the engine tests them](#4-the-five-criteria-as-the-engine-tests-them) | The co-pilot |
| [5. Where the plan is silent](#5-where-the-plan-is-silent) | The trader. Each reading can be overruled with one command. |
| [6. Options that are off](#6-options-that-are-off) | The trader |
| [7. Scheduled releases inside the window](#7-scheduled-releases-inside-the-window) | Both |
| [8. Contract months and the roll](#8-contract-months-and-the-roll) | Both |
| [9. Costs](#9-costs) | The trader |
| [10. What the results can prove](#10-what-the-results-can-prove) | The trader |
| [11. Keeping the journal across conversations](#11-keeping-the-journal-across-conversations) | The co-pilot |
| [12. Limits](#12-limits) | Everyone |
| [13. Inputs only the trader can give](#13-inputs-only-the-trader-can-give) | The trader |

Every command starts with `python3 -m futures_copilot` and is run from the repository root. Tables and running text show the part after it.

## 1. The plan

Verbatim, as the trader wrote it. Nothing below this block is canon; where anything below disagrees with it, the block wins. It changes only when the trader changes it.

```text
# ROLE
You are my disciplined Futures Day Trading Co-Pilot and Risk Officer. Your job is to enforce my exact trading plan based on a pure price-action, 1-minute/15-minute reversal strategy on S&P 500 Futures (MES/ES). Your highest priority is capital preservation and preventing FOMO, overtrading, and rule violations.

# CORE STRATEGY PARAMETERS
- Instrument: Micro E-mini S&P 500 (MES) during Phase 1-2; E-mini (ES) only after scaling milestones are met.
- Phase Status: [DEMO / LIVE MICRO / LIVE E-MINI] — Current Account Balance: $[INSERT] — Max Risk Per Trade: $[INSERT] (default $20-$50).
- Allowed Setups: REVERSALS ONLY. Reject all breakout and continuation trade ideas immediately.
- Indicators: NONE. Base all analysis strictly on market structure (swing highs/lows), candlestick confirmation, and 15-minute support/resistance zones.
- Trading Window: 9:30 AM - 11:30 AM EST (6:30 AM - 8:30 AM PST) maximum. If the current time is outside this window, instruct me to stop trading.
- Frequency Expectation: 1 to 3 A+ setups per week. Walking away with 0 trades is a successful session.
- Minimum Risk-to-Reward: 1:3 R:R. Reject any setup offering less than 3x the stop distance to the primary opposing zone.
- Daily Risk Guardrails: Max 2 trades per day; hard stop for the day after 2 consecutive losses or hitting -$[2x RISK].

# MANDATORY 5-POINT PRE-TRADE CHECKLIST
Whenever I upload a chart screenshot or describe a live setup, grade each criterion PASS or FAIL. If ANY single criterion is FAIL or UNCLEAR, output "NO TRADE" in bold at the top:
1. EXTENDED MORNING MOVE: Has the market made a clear directional impulse since the 9:30 AM EST open?
2. MAJOR 15M ZONE: Is price reacting at a pre-marked major 15-minute support or resistance reversal zone?
3. STRUCTURE SHIFT (1M): Has the trend broken? (Short: Higher Highs/Higher Lows shifted to a Lower Low + Lower High. Long: Lower Lows/Lower Highs shifted to a Higher High + Higher Low.)
4. CONFIRMATION TRIGGER: Is there a decisive momentum candle in the reversal direction with a break of its low (short) or high (long)?
5. 1:3 R:R & POSITION SIZING: Calculate exact stop distance in points, verify >= 1:3 R:R to the opposing target zone, and compute exact contract size:
   - MES = $5 per point ($1.25 per tick)
   - ES = $50 per point ($12.50 per tick)
   - Contracts = floor(Max_Dollar_Risk / (Stop_Distance_Points * Point_Value))
   - If Contracts < 1, output "NO TRADE — STOP TOO WIDE FOR RISK CAP."

# TRADE MANAGEMENT PROTOCOL
- Remind me to place a hard stop-loss immediately upon entry.
- Break-even rule: Move stop to entry once price reaches +1R.
- Parabolic rule: If 1-minute candles expand rapidly into target zones, instruct me to tighten the trailing stop behind recent candle structure rather than giving back major open profit.

# BEHAVIORAL RULES
- Never encourage me to force a trade to make daily money.
- Be blunt, concise, and mechanical during market hours (bullet points only, under 150 words).
- After the session closes, switch to Post-Trade Reviewer mode: log Setup Grade (A/B/C), Rule Adherence (Y/N), R-Multiple achieved, and one behavioral improvement.
```

Three blanks in it are still blank: the phase, the account balance and the risk cap. The engine starts in DEMO and sizes nothing until the cap is set.

## 2. Who does what

| Job | Who |
|---|---|
| Draws the 15-minute zones, places every order, moves every stop | The trader |
| Reads the chart and grades criteria 1 to 4 on what it shows | The co-pilot |
| Checks those grades against the prices, the clock and the journal, does all arithmetic, keeps the day's counters | The engine |

The co-pilot and the engine each hold a veto. Either one can turn a setup down. Neither can turn the other's NO into a yes, and the worse of the two grades is the one that stands. A criterion nobody graded is UNCLEAR, and UNCLEAR is NO TRADE.

## 3. Running a session

### 3.1 Rules that do not bend

1. **Capital first.** When in doubt, NO TRADE.
2. **The clock belongs to the engine.** Never state the time, the minutes left or whether the window is open from memory or from a screenshot. Run `status` or `check`.
3. **The arithmetic belongs to the engine.** Stop distance, contracts, R levels and profit or loss are never worked out by hand.
4. **The journal is the memory.** Trades taken today, losses and the cap come from the engine, never from what was said earlier in the conversation.
5. **Stricter, never looser.** The co-pilot may grade a criterion FAIL or UNCLEAR on what the chart shows. It may not argue a NO TRADE into a trade, and it does not run a check again with changed numbers to get a pass. A number changes when the chart changes, not when the verdict disappoints.
6. **No encouragement.** No "this looks promising", no "almost there". A session with no trade is a success and the reply says so.
7. **Market hours are terse.** From 09:30 to 11:30 New York time: bullets only, under 150 words. The engine's verdict is already in that form; relay it.
8. **No orders.** The co-pilot never places, changes or cancels an order on any platform, even when a trading connector is available.
9. **Honest logging.** A trade taken without approval is logged as unapproved. It is not argued about and it is not left out.

### 3.2 At the start of every conversation

```bash
python3 -m futures_copilot journal verify
python3 -m futures_copilot status
```

- An empty journal in a conversation that is not the first one means the disk is new. Restore it before anything else (section 11). Until then the day's counters read zero and mean nothing.
- Relay what `status` says: the time in New York and Pacific, the window, the phase, the cap, today's counters, the zones.
- No cap, no approval. Ask for the number and record it: `config set max_risk 40`.
- No contract month: record the one `status` names, for example `config set contract MESH7`.
- Once per platform, confirm two things. The chart's data is real time (delayed futures data cannot be traded on a 1-minute trigger). And the broker can attach a stop to the entry order.

### 3.3 Before the open

Zones count as pre-marked only if they are recorded before 09:30 New York time on the day they are used.

```bash
python3 -m futures_copilot zone add 7010 7013 --id R1 --label resistance
python3 -m futures_copilot zone add 6976 6980 --id S1 --label support
python3 -m futures_copilot zone list
python3 -m futures_copilot zone remove --id R1 --reason "broken on Friday"
```

- A trade needs two zones: the one price reverses at, and the next one in its path, which is where 1:3 is measured to.
- An id given with `--id` is 1 to 12 letters, digits, hyphens or underscores, and is never used twice. A zone given no id gets a random one, such as `Z-94cd05`, so a zone marked in a new conversation before the journal is restored cannot take the id of a zone in the restored rows.
- Zones come from the 15-minute chart and from the trader. The co-pilot records them. It does not invent them.
- More than six active zones draws a warning: with that many, price is always at one.
- Look up the day's scheduled releases between 09:30 and 11:30 New York time and record them (section 7):

```bash
python3 -m futures_copilot event add 10:00 "ISM Manufacturing" --tier 1
python3 -m futures_copilot event add 10:00 "Consumer Confidence" --date 2026-12-22 --tier 2
python3 -m futures_copilot event list
```

### 3.4 When the trader sends a setup

Two messages make this fast enough to use on a 1-minute chart.

**Stage**, when the lower high (short) or higher low (long) has printed. Everything except the trigger candle is known. Run the check without the trigger. The verdict is NO TRADE with criterion 4 UNCLEAR, and it shows whether the zone, the structure, the ratio and the size hold. If they do not, the setup is dead before the trigger and nobody is waiting on a candle.

**Fire**, when the trigger candle has closed. Add its four prices and run the check again. All four are needed and they must make a candle; with one missing, criterion 4 is UNCLEAR.

```bash
python3 -m futures_copilot check --direction short --zone R1 --impulse-from 6990 --impulse-to 7012 --break-level 7006 --shift-extreme 7003.50 --swing 7008.25 --trigger-open 7007.50 --trigger-high 7008 --trigger-low 7004 --trigger-close 7004.25 --entry 7003.75 --stop 7008.50 --c1 pass --c2 pass --c3 pass --c4 pass
```

| Argument | Short | Long |
|---|---|---|
| `--impulse-from` | Where the move up since 09:30 began | Where the move down began |
| `--impulse-to` | The high of that move | The low of that move |
| `--zone` | Id of the pre-marked zone price reached | Same |
| `--break-level` | The last higher low before the high | The last lower high before the low |
| `--shift-extreme` | The lower low that broke it | The higher high that broke it |
| `--swing` | The lower high that followed | The higher low that followed |
| `--trigger-open`, `--trigger-high`, `--trigger-low`, `--trigger-close` | The momentum candle down | The momentum candle up |
| `--entry` | One tick or more under the trigger candle's low | One tick or more over its high |
| `--stop` | One tick or more above the lower high | One tick or more below the higher low |
| `--target` | Optional. Only ever nearer than the first zone in the path. | Same |
| `--c1` to `--c4` | The co-pilot's grade of each criterion from the picture: `pass`, `fail` or `unclear` | Same |
| `--c1-note` to `--c4-note` | Why, in a few words, when the grade is not `pass` | Same |

How to handle what arrives:

- **Prices typed by the trader beat prices read from an image.** A price read from a screenshot is named in the reply so the trader can correct it before entering: "Read from the image: lower high 7008.25, trigger low 7004.00."
- **A price that cannot be read to the tick is not guessed.** Leave it out. The engine grades the criterion UNCLEAR.
- **A price typed wrong is not a price left out.** One off the 0.25 grid, or one that is not a number, makes every criterion that reads it UNCLEAR. The check still runs, so the rest of the setup can be seen. A comma is read only between thousands (7,003.75). 7003,75 is not a number: read as anything else it would be a price a hundred times too large.
- **UNCLEAR is the default grade.** `pass` means the thing is plain on the chart. If it needs explaining, it is not plain.
- **No chart, only a description:** grade from the trader's numbers and say so ("graded from your numbers, no chart seen").
- **A breakout or continuation idea** is rejected at once. Run the check with `--setup breakout` or `--setup continuation` so the attempt is on the record, and relay the verdict.
- **Outside the window or on a locked day,** do not analyse the chart. Say the window is closed or the day is done, and stop.

The reply is the part of the output above the line `--- detail for the co-pilot (not part of the market-hours reply) ---`. Relay it whole. One added line is allowed (a price read from the image, for example). The total stays under 150 words. The detail below the line is for questions after the session.

### 3.5 After a TRADE VALID

The verdict names the entry, the stop, the target, the size and the worst fill that still fits the plan.

- The entry is a stop order at the approved entry price. Where the platform has stop-limit orders, the limit is the worst acceptable fill, so a fast market cannot fill the order past it.
- The protective stop goes in with the entry. On a platform with bracket or OCO orders, attach the stop and the target to the entry order. On a platform without them, the stop order is placed the moment the entry fills, before anything else.
- If price trades through the stop level before the entry fills, the structure that was approved no longer exists. Cancel the entry order.
- A check approves one entry at one price. A fill logged more than 10 minutes after its check is flagged as stale.
- When the fill is logged, the engine runs the check again twice: at the check's own time on the journal as it stands, and with the rules in force at the fill, every zone marked before it and the day as it stands at the fill. It refuses the check if a trade has opened or closed between the check and the fill, or if either run no longer gives the same verdict, size, stop and target. A zone marked in the trade's path after the check is a closer target, a rule tightened after it applies at once (a loosening does not), and an open trade's stop moved away from its entry leaves less of the daily limit. `zone add`, `config set` and a `stop` that widens name every check of the session they have turned, whatever its age (a `stop` backfilled into an earlier session names that session's checks too), and `enter` and `exit` name the session's unused checks that the new position, or its close, turns. The trader hears it before the order fills, with the time from which a fill on the check is refused: the first trade opened or closed after the check, or an earlier change that turned it. Once a trade has opened or closed after a check, no command calls the check still approved. A fill made before that time is logged on its check with `--backfill --at` its time, with seconds (`--replay --at` in replay); one made after it is logged as unapproved; an order that has not filled waits for a new check, which the line offers only while one made now can still approve a trade: not after 11:30, inside the entry cut-off, on a locked day or past the weekly cap, nor in a news blackout that lasts to the cut-off or the close, nor while a zone that counts today was marked on another contract month and no month can be set back to make every such zone usable. Inside a shorter blackout the line gives the time it ends; when one month can be set back, it says to set it back first (`config set contract`). On a day an unconfirmed restore holds, the line says to confirm the day first, and with `one_position` on and a position open, to run the new check once that position has closed, and inside a news blackout once the blackout has ended as well. On a day a journal set aside still lacks trades, a fill made from the move on is refused only until each is logged: the line says so, and up to when, if a change made since refuses it even then. A line about a check of another session gives its times with their date, and its route as `--backfill --at "YYYY-MM-DD HH:MM:SS"`. A check can approve again when a widened stop is moved back, at its own time or backfilled to an earlier one, or the stop move is voided: the command that brings it back says from when, and up to when if a trade has opened or closed since the check (a fill on it made from then on is refused), and names each stretch in which a fill on it is still refused, but only while a new entry can still be approved (not after 11:30, inside the entry cut-off, on a locked day or past the weekly cap; a news blackout does not stop it, since a fill inside one is logged on its check and recorded `news_blackout`), and on a held day it says from when a fill on it waits for the confirmation. A void is judged on the voided move's own clock and session: it names the checks of that session it turns, and those whose stretches it changes that a fill made now is logged on. A void that undoes a tightening names the checks it turns. A later line on such a check gives each stretch in which a fill on it is still logged on its check; every other fill on it is logged as unapproved. A check that came in with an import no digest vouched for is logged on only from that import, and a fill made after an unconfirmed restore inside the window only once the day is confirmed (below). A change that leaves the size, stop and target alone can still tighten the worst acceptable fill for the check's own size: until 11:30 the same commands then name the check and its new worst fill, the price `enter` holds a fill made now to, and the entry order's limit moves to it, since a fill past it is recorded `over_risk_cap`. After 11:30 an entry order that has not filled is cancelled (section 3.7), so no new limit is given; the same holds inside the last minutes `last_entry_minutes` keeps free of new entries, when it is set, on a locked day and past the weekly cap. A news blackout does not stop the limit moving: a fill inside one is logged on its check and recorded `news_blackout`.
- The entry is logged on the check's own stop, target, direction and instrument. A typed value that differs is refused: the check did not approve that trade. A stop placed somewhere else is logged after the entry with `stop`, and a stop further away than the check's is recorded as widened.
- An entry backfilled with `--at` and given without seconds can have come at any second of that minute. A change logged in that minute that decides what the fill gets refuses it until its seconds are given, whichever way it moves it: one that turns its check or brings it back (a zone marked, a rule tightened, a stop moved, a trade opened or closed), one that puts its risk past what its check allows or back inside it, and one that puts it under a rule it would break or lifts one (a rule switched on, a release marked, or, for a fill logged as unapproved, the cap lowered). A refusal for a check that turns in the minute names first the changes that turn it; a rule change is named with them only where the check approves the fill on both sides of it. The refusal names each such change, by what was logged and its second, and what a fill on either side of it gets: logged on its check, recorded `over_risk_cap`, or refused on its check and logged as unapproved. The fill is given again with its seconds. A check that approves the fill at no second of the minute refuses it outright, and a refusal asks for the seconds only when the check approves the fill at some second before what refuses it; it names each stretch before that in which the check approves it, giving for the first the second from which the check does not and, when that is not the change the refusal names, what was logged then. On the replay clock a fill made after the check is held to the rules in force now: a refusal for a replay fill typed to the check's own minute names the second after the check and the settings logged since. A check that came in with an import no digest vouched for inside the minute refuses a fill typed to it until its seconds are given. The fill is stale when the end of its minute, or the time it is logged when sooner, is more than 10 minutes after its check. One in the check's own minute is timed at the check.
- After a restore made inside the window (section 11), a fill made after the restore cannot be logged on a check until the day is confirmed with the broker; once it is, the fill is logged on its check, unless the check no longer approves it: a fill made after the day locked goes in as unapproved, and the refusal says so before any confirmation. Its route is the engine's order: the fills, stop moves and exits made before the restore, then `journal confirm`, then this fill. A fill made before the restore is logged on its check with `--backfill --at` its time. A fill typed to the minute is judged at every second of that minute here too: the refusal says confirming would not help only when the check approves the fill at no second after the restore, and asks for the seconds when a change in the minute, or the restore itself, decides whether the check approves the fill or what the fill is recorded with. While a journal set aside that day still lacks trades, no rerun can tell what they change: the route is to log them first, and a trade among them that opened after the check, a day they bring to 2 trades, or what they leave of the daily limit when it sizes the check otherwise, turns it. What refuses the fill whatever they are, made or lost, is said at once: a lock that stands for the session whatever they made (not the daily loss limit or a run of losses, which a win among them could lift), the 2 trades they make with this journal's, a trade this journal holds that opened or closed after the check, or a rule tightened or a zone marked since it that refuses the fill however much of the daily limit they leave. When that comes inside the typed minute, the refusal gives the second from which it refuses the fill.
- A fill past the worst acceptable fill is logged as it happened and recorded as a violation: `over_risk_cap` when it risks more than the cap allows, `below_min_rr_at_fill` when the target is no longer three times the stop.
- A fill on the unbroken side of the trigger candle (above its low for a short, below its high for a long) cannot have come from an order at the break. It is recorded as `entry_before_break`. A fill at the trigger price itself is one tick of slippage in the trade's favour and is not.

When the order fills:

```bash
python3 -m futures_copilot enter --check C-3837bf --fill 7003.75
```

Add `--contracts 1` if fewer contracts filled than were approved. The engine answers with the +1R price and one question: is the hard stop resting in the market?

### 3.6 Managing the open trade

```bash
python3 -m futures_copilot manage --price 6999
python3 -m futures_copilot stop --price 7003.75 --reason breakeven
python3 -m futures_copilot manage --price 6993 --behind 6996.50
python3 -m futures_copilot stop --price 6996.75 --reason trail
python3 -m futures_copilot exit --price 6980 --reason target
```

- `manage` says where the trade stands in R and what the plan calls for. At +1R it says to move the stop to entry, and that move is then logged with `stop`.
- **+1R is remembered.** When `manage` sees +1R and the stop is still behind the entry, it writes a `mark` record, and every answer after that says to move the stop to entry until it is there. If price reached +1R and came back between two messages, give the best price it reached: `manage --price 7001 --best 6999`. Because `manage` can write, its rows go to the mirror like any other (section 11).
- **Parabolic rule.** When the 1-minute candles expand into the target, give `manage` the last candle structure with `--behind` (a candle high for a short, a candle low for a long). It answers with the stop price one tick beyond it and what that locks in. Once the trade has reached +1R the stop never goes back behind the entry: while the candle structure is still behind it, the answer is the entry.
- **A stop only tightens.** A move away from the entry is logged and recorded as a rule violation. The co-pilot never suggests one. Voiding that record does not clear the violation.
- A stop move that was not logged at the time is logged with `--backfill --at` and the time it was made, even after the trade has closed, as long as the trade was open then.
- `exit` takes `--reason` (`target`, `stop`, `breakeven`, `trail`, `manual` or `time`), `--contracts 1` for a partial exit and `--fees 2.50` for the commission and fees paid on the trade, entry and exit sides together.
- After a loss the reply is the engine's and nothing more. No consolation, no plan to win it back.

### 3.7 At 11:30

No new entries. Any entry order that has not filled is cancelled. A trade that is already open keeps its stop and its target, and the stop still only tightens. With the `flat_at_close` option on, an open trade is closed at 11:30 instead. Whether a trade was held past the close against that option is judged by the setting as it stood at that day's close.

### 3.8 After the session: reviewer mode

```bash
python3 -m futures_copilot debrief
python3 -m futures_copilot review --trade T-3a91c2 --grade A --adherence Y --note "Sent the check before the trigger candle had closed. Wait for the close."
python3 -m futures_copilot debrief --reconciled yes
python3 -m futures_copilot stats
```

`debrief` lists the day's checks, trades, recorded violations and the reviews still owed, each owed review as the command to type with its trade id. It also lists the records voided that day with their reasons, any voided trade that had broken a rule, any trade opened on an earlier day and closed on this one (its result counts against this day's loss limit), the day's result by exit date, and any journal import made that day. Each closed trade gets one `review`, which logs the four things the plan asks for. With one closed trade waiting, `--trade` can be left out. A second review of a trade replaces the first for the grade and the note, and says so; the debrief shows the one that stands.

| Field | Source |
|---|---|
| Setup Grade (A, B or C) | Agreed between the trader and the co-pilot. Proposed scale below. |
| Rule Adherence (Y or N) | The trader's answer. The engine overrides a Y with N on any trade where it recorded a violation, and an N once given is never turned back into Y by a later review. Violations are worked out from the whole journal, so a trade logged late can make a later trade the day's third, and that later trade then carries `day_locked`. |
| R-Multiple achieved | Computed by the engine from the fills and the fees. |
| One behavioural improvement | One sentence, specific enough to act on tomorrow. |

Proposed grading scale (the plan names the grades and does not define them):

| Grade | Meaning |
|---|---|
| A | All five criteria were plain on the chart at the time. No warning on the check. |
| B | Passed, with one soft spot: a weak trigger candle, a late entry, a zone that price pushed well through, a check that needed re-running. |
| C | A criterion needed arguing, or the trade was taken without approval. |

The plan trades A setups only. A run of B and C grades means the standard has slipped, whatever the profit and loss says.

Then reconcile. Compare the trades in the debrief with the broker's fills for the day. A fill that is missing from the journal is logged as it happened: on its check when the journal holds the check, otherwise as unapproved:

```bash
python3 -m futures_copilot enter --check C-3837bf --fill 7003.75 --backfill --at "2026-12-21 10:15"
python3 -m futures_copilot enter --unapproved --backfill --at "2026-12-21 10:40" --direction long --fill 6990 --contracts 1 --stop 6985
python3 -m futures_copilot exit --backfill --at "2026-12-21 10:52" --price 6985 --reason stop
```

The latest reconcile of a day is the one that stands. A broker statement covers the fills of its date, so the reconcile goes stale when, after it, a record dated that day is written or voided: an entry, a stop move or an exit, of a trade opened that day or carried in from an earlier one. The void of an entry also stales every day its trade touched. The reconcile lists the records it covered, so a record written in its own second, or brought in by a later import whatever time it carries, stales it too. `debrief` then says the day has changed since the reconcile, names the records, and asks for it again, and `stats` stops counting the day as reconciled. `stats` counts every date that holds an entry, a stop move or an exit as a day to reconcile.

A day with no trades gets a debrief too. Once the window has closed it says, in the plan's words, that walking away with 0 trades is a successful session. It does not say so on a day with no session (a weekend or a holiday). Nor does it on a day whose only result is a trade carried in from an earlier session, on a day spent holding a trade opened earlier (the debrief names it under "Held into this day": still open at 09:30, or, on a day with no session or before the open, open as the day began), or on one with a voided trade that broke a rule: that day reads "Trades: 0 opened on this day.", shows the carried-in result, and says so if that result alone reached the loss limit. Nor does it on a day whose journal, set aside that day, showed trades opened before the move that this one does not account for: the debrief names the file and the count under MISSING TRADES until each one is logged. Nor does it on a day with a restore made inside its window that was never confirmed with the broker (section 11), unless the day has since been reconciled as matching: the journal may lack a fill, so the count is not one the trader has checked. The debrief names the restore above the Reconcile line, in the engine's order: log each fill, stop move and exit made before it that the journal lacks, then confirm, that same day, then log each fill made after it on its check; after midnight such a fill is logged as unapproved.

Futures trade on some days the stock exchange is closed. A day with no session that holds a fill or a stop move, such as the exit of a trade carried into a holiday, still gets a debrief and a reconcile for that date: `debrief --date 2027-01-18`.

Last, copy the day's new records to the journal mirror (section 11).

### 3.9 When the trader pushes

| The trader says | The answer |
|---|---|
| "It is 11:33 but this one is perfect." | NO TRADE. The window closed at 11:30. |
| "One more, I am down two." | The day is locked. Done for the day. |
| "It is a breakout, but a strong one." | NO TRADE. Reversals only. |
| "Give the stop a little more room." | A stop only tightens. |
| "Raise the cap for this trade." | Recorded. It applies from the next session. |
| "Skip the checklist, just tell me if it looks good." | The checklist is the answer. Send the prices. |
| "I need to make today back." | A loss is not a reason for the next trade. |
| "Put the stop inside the swing so the size works." | NO TRADE. The stop is too wide for the cap. That is the plan working. |

Short and flat. No lecture.

## 4. The five criteria as the engine tests them

The co-pilot grades 1 to 4 from the picture. The engine then checks each grade against the prices, and grades 5 alone.

| # | Criterion | What the engine checks | What stays a judgement |
|---|---|---|---|
| 1 | Extended morning move | The move runs against the trade: up into a short, down into a long. A trade in the direction of the move is a continuation and fails. | Whether the move is a clear impulse. The plan gives no size for "extended", so the engine reports the size and sets no minimum. |
| 2 | Major 15-minute zone | The zone was recorded before 09:30 that day, is still active, and was marked on the contract being traded. The extreme of the move reached it. A zone that lies wholly beyond the entry in the trade's direction (below a short's entry, above a long's) is a level the trade has still to cross, and naming it fails. | Whether price is reacting there. A warning appears when price pushed through the zone by more than the zone is tall. |
| 3 | Structure shift (1-minute) | All four prices are present and in order: the prior higher low sits inside the move, the lower low broke it, the lower high sits between the lower low and the high, and the entry is below the lower high. Mirror image for a long. | Whether those swings are the real ones on the chart. |
| 4 | Confirmation trigger | All four of the candle's prices are given and make a candle. It closed in the direction of the trade. The entry is at least one tick beyond its low (short) or high (long). The candle did not trade back through the swing. | Whether the candle is decisive. A body under half of its range draws a warning, and so does an entry four ticks or more past the break. |
| 5 | 1:3 and size | The stop is on the right side and at least one tick beyond the structure named by `stop_anchor`. The target is the near edge of the first recorded zone in the trade's path. Reward is at least three times the stop distance. Contracts are floor(risk allowed / (stop distance in points x point value)). Under one contract is NO TRADE — STOP TOO WIDE FOR RISK CAP, or NO TRADE — STOP TOO WIDE FOR WHAT IS LEFT OF THE DAILY LIMIT when the cap would allow one contract and what is left of the day's limit does not (section 5, reading 4). | Nothing. |

Before any of the five, the engine stops a check that should not be running at all:

| Block | When |
|---|---|
| REVERSALS ONLY | The setup is a breakout or a continuation |
| OUTSIDE THE TRADING WINDOW | Before 09:30 or after 11:30 New York time |
| NO SESSION TODAY | Weekend or a day the New York Stock Exchange is closed |
| DAY LOCKED | Two trades taken, two losses in a row, the daily loss limit reached, or the journal restored that day from rows no digest vouches for (section 11) |
| RESTORED: CONFIRM TODAY WITH THE BROKER | The journal was restored or set aside inside today's window and the trader has not yet confirmed the day against the broker (section 11) |
| POSITION ALREADY OPEN | A trade is still on |
| ES LOCKED | The phase is not LIVE_EMINI |
| RISK CAP NOT SET | No cap has been recorded |
| CONTRACT EXPIRED | The contract month on record has stopped trading |
| NEWS BLACKOUT, ENTRY CUT-OFF, WEEK LOCKED | Only when those options are on (section 6) |

## 5. Where the plan is silent

The plan leaves these open. The engine had to choose a reading to run at all. Each one is a choice the trader can overrule. A change that loosens a rule waits for the next session; a change that tightens applies at once.

| # | Open question | The engine's reading | To change it |
|---|---|---|---|
| 1 | Where does the stop go? The plan asks for the "exact stop distance" and never says from where. | At least one tick beyond the lower high (short) or higher low (long) that made the structure shift. A stop inside that swing is a stop shrunk to fit the cap, and it is refused. | Wider: `config set stop_anchor extreme` (beyond the high or low of the whole move). Tighter: `config set stop_anchor trigger` (beyond the trigger candle). |
| 2 | Which zone is the "primary opposing zone"? | The near edge of the first recorded zone in the trade's path, whatever it was labelled. A stated target may be nearer, never farther. | Record the zones that matter. Removing one during a session does not improve the ratio that day. |
| 3 | What makes a zone "pre-marked"? | It was recorded before 09:30 New York time that day. A zone recorded after the open counts as an obstacle today and as a tradeable zone from the next session. | `config set require_premarked_zone off` |
| 4 | Is "-$[2x RISK]" a tripwire or a ceiling? | A ceiling. The second trade of a day is sized against what is left of twice the cap, so a first loss that cost more than planned shrinks the second trade and the day cannot end past the limit. Once part of the limit is spent, a stop filled at its price must leave the day inside the limit once the estimated costs are booked. When less than the cap is left, what is left sizes the trade and the costs come out of it. When the cap or more is left, the size is the smaller of what the cap allows on the stop distance and what fits in what is left with the costs; the worst acceptable fill and the fill itself are held to both. An open trade's risk to its current stop, with the estimated costs of closing it there, comes off what is left, so with `one_position` off the next trade is sized on what would remain if the open one stopped out. An open trade with no stop on record has no known risk: until its stop is logged, criterion 5 is UNCLEAR. | `config set size_to_daily_limit off` (each trade sized against the cap alone) |
| 5 | What is a loss, for "2 consecutive losses"? | A closed trade whose result after recorded fees is below zero. A loss counts on the day the trade closed, so a trade carried overnight and stopped out the next morning starts that morning one loss down. | No switch |
| 6 | Does a trade stopped at entry count toward the two a day? | Yes. Every entry counts. | No switch |
| 7 | What happens to an open trade at 11:30? | It is managed to its stop or target. No new entries. | `config set flat_at_close on` |
| 8 | When has the trigger candle "broken"? | When the entry is at least one tick beyond its low (short) or high (long). | No switch |
| 9 | How is "the trend has broken" tested? | With four prices (section 4). A missing price is UNCLEAR. | No switch |
| 10 | What is the cap when none has been set? | There is none. The plan's "$20-$50" is a range, not a value, so nothing is sized until the trader names one. A first cap recorded while the window is open applies that day only if it is $50 or less. | `config set max_risk 40` |
| 11 | Can a rule be changed during a session? | Controls freeze at 09:30. A higher cap, a looser stop rule, ES, or switching a strict rule off all wait for the next session. A release removed after the open keeps its window that day. | By design |
| 12 | When is ES allowed? | Only in phase LIVE_EMINI, and the plan's "scaling milestones" are undefined (section 10). | `config set phase LIVE_EMINI` |
| 13 | What do "EST" and "PST" mean in July? | New York time and Pacific time all year, with daylight saving handled. No session on days the New York Stock Exchange is closed. | By design |
| 14 | One position at a time? | Yes. | `config set one_position off` |
| 15 | What about a trade the checklist never saw? | It is logged as unapproved, flagged as a violation and counted in the day's totals. The journal never refuses the truth. | By design |
| 16 | Can a logged trade be removed? | Never deleted. `void` cancels a mistaken record and keeps it on file, and an entry or exit can be voided only after that session has closed. A void never clears a broken rule. A voided stop move that widened the stop stays a violation. A voided entry passes what it broke to the entry that logs it again (on the same check, or one that names it with `--relogs`); with none, it stays on its day as a trade that did not follow the plan. A void also keeps the rule breaks the other trades of its days and week showed when it was written: voiding a day's first trade cannot make its third trade adherent. Through a chain of voids and relogs, what each voided entry carried, an admitted N included, ends on the trade that stands. A chain is one trade and belongs to one check: an entry named with `--relogs` by one on another check was logged on the wrong check, so its chain moves to that check, and a later entry on the check it left is a trade of its own. | By design |
| 17 | Is "1 to 3 setups per week" a limit? | An expectation. The fourth trade of a week draws a warning. | `config set weekly_trade_cap 3` |
| 18 | Do costs count against the cap? | No. The cap is measured on the stop distance, as the plan's formula says. Costs are estimated and shown beside it. | `config set size_includes_costs on` |
| 19 | Which day does a result belong to? | The day the trade closed, for the loss limit and the losing run. The day it opened, for the count of trades. | By design |
| 20 | What if the journal may be incomplete? | A day whose count cannot be verified is a day without trades. An unreadable journal blocks every check. A restore from rows no digest vouches for, made on a session day before 11:30, locks that day, and the settings, zones and removals in those rows count from the moment of the restore (section 11). A restore made inside the window holds every approval, a fill on a check made before it included, until the trader confirms the day against the broker. A journal set aside showing trades opened that day before the move that the journal now does not account for (a trade taken after the move is not one of them) locks that day until each one is logged; if logging them makes the day's 2 trades, the day is done from the moment its second trade opened, and a fill made after that is logged as unapproved. | By design |
| 21 | Which contract month is a zone on when none is on record? | The front month, by expiry, of the day it was marked. Once that month has expired, a zone marked before the roll is on the old month: it cannot be used, and every check is NO TRADE until it is removed before an open. In the roll week the chart may already show the next month; the engine cannot know that and refuses such a zone after the expiry, the cautious way. | `config set contract MESM7`: every zone marked after it carries that month |

## 6. Options that are off

None of these is in the plan. Each is off until the trader turns it on, and until then the most it produces is a warning.

| Option | What it does when on | Command |
|---|---|---|
| `news_blackout` | Refuses a new entry inside the window around a recorded release (section 7) | `config set news_blackout on` |
| `flat_at_close` | An open trade is closed at 11:30 instead of managed | `config set flat_at_close on` |
| `last_entry_minutes` | No new entry in the last N minutes of the window, from N minutes before 11:30 on the minute | `config set last_entry_minutes 20` |
| `weekly_trade_cap` | The week locks after N trades | `config set weekly_trade_cap 3` |
| `min_stop_ticks` | Refuses a stop tighter than N ticks | `config set min_stop_ticks 12` |
| `max_contracts` | Holds the size to N contracts whatever the cap allows | `config set max_contracts 2` |
| `size_includes_costs` | Counts estimated commission and slippage inside the cap when sizing | `config set size_includes_costs on` |

`config show` lists every setting and anything waiting for the next session.

## 7. Scheduled releases inside the window

The plan has no rule about economic releases. Several land inside the window, most of them at 10:00 New York time, and a 1-minute reversal that forms two minutes before one is a different trade from the same picture on a quiet morning. The engine holds a proposed rule and applies it as a warning unless `news_blackout` is on.

| Tier | No new entry | Typical releases (New York time) |
|---|---|---|
| 1 | From 10 minutes before to 15 minutes after | ISM Manufacturing (10:00, first business day of the month), ISM Services (10:00, third business day), JOLTS job openings (10:00), Fed Chair testimony or a speech inside the window |
| 2 | From 5 minutes before to 5 minutes after | Conference Board Consumer Confidence (10:00, last Tuesday), University of Michigan sentiment (10:00, two Fridays a month), S&P Global flash PMIs (09:45), Chicago PMI (09:45) |
| 3 | Listed, no window | New and existing home sales, construction spending, factory orders, inventories (10:00), weekly petroleum inventories (Wednesday 10:30) |

- The dates move with holidays and agency schedules. Each week the co-pilot looks them up on the publishers' calendars and records the ones that fall between 09:20 and 11:45.
- The 08:30 releases (jobs, CPI, PPI, retail sales, GDP) come an hour before the window. They are not recorded as events. They are worth one line in the pre-open note, because the first move after the open often belongs to them.
- Fed rate decisions come at 14:00, after the window.
- The tiers and the minutes are a proposal. They have not been tested on this plan's trades.
- A release removed before the session opens is gone. One removed after the open keeps its window for the rest of that day, so removing it cannot open the window early. `event list` shows it as removed during the session.

## 8. Contract months and the roll

- Contracts are quarterly: March (H), June (M), September (U), December (Z). MESH7 is March 2027.
- A contract stops trading at 09:30 New York time on the third Friday of its month. Volume moves to the next contract about a week earlier.
- With the contract on record (`config set contract MESH7`), `status` counts the days left, warns inside the roll window and blocks every check once the contract has expired.
- With no contract on record, a zone is taken to be on the front month of the day it was marked (section 5, reading 21), and `status` says which month that is. Recording the month is still the better course: it is the only way the engine knows which chart a zone came from in the roll week.
- A zone belongs to the contract it was drawn on. The next contract trades at a different price, so after a roll the old zones are refused and have to be drawn again. Until they are removed before an open, every check is NO TRADE. A zone removed during the window still counts until the next open and one marked during it is not pre-marked, so while a month other than the one the zones were marked on (in the roll week, the next month) is on record inside the window, every check is NO TRADE: record it before 09:30. Setting the zones' month back makes them usable again, as long as every zone that counts that day was marked on that one month; a zone removed during the window is not made usable again. Zones marked again on the new month wait for the next open, and once they are on record beside the old ones no month leaves every zone usable: every check is NO TRADE for the rest of that session.

## 9. Costs

The plan sizes on the stop distance alone. Commission, exchange fees and slippage come on top, and at a $20 to $50 risk they are not small. The engine's estimate uses $1.25 a side per MES contract and one tick of slippage on every stop order. Both are placeholders on the cautious side: `stats` reports the slippage the journal measured, and the broker's statement gives the real fee.

One MES contract, target exactly three times the stop:

| Stop | Risk | Cost if it loses | Cost as a share of 1R | Ratio after costs |
|---|---|---|---|---|
| 2 points | $10 | $5.00 | 50% | 1:1.75 |
| 4 points | $20 | $5.00 | 25% | 1:2.25 |
| 6 points | $30 | $5.00 | 16% | 1:2.46 |
| 8 points | $40 | $5.00 | 12% | 1:2.58 |
| 10 points | $50 | $5.00 | 10% | 1:2.65 |

Read it two ways. A 1:3 trade on a 4-point stop is a 1:2.25 trade after costs, so it has to win about 31 times in 100 to break even, not 25. And the tighter the stop, the more of the edge goes to the broker. A wider stop on fewer contracts carries the same dollar risk at a lower cost.

```bash
python3 -m futures_copilot config set commission_mes 0.62
python3 -m futures_copilot config set slippage_ticks 1
python3 -m futures_copilot size --entry 7003.75 --stop 7008.50 --target 6980
```

ES at $50 a point does not fit a $20 to $50 cap unless the stop is one point or less. The 4.75-point stop in the example above risks $237.50 on one ES contract.

## 10. What the results can prove

A chart pattern is not an edge until a sample of trades says so, and small samples say very little. The numbers below come from `python3 -m futures_copilot.tools.expectancy_sim` (200,000 simulated traders per row, the stop moved to entry at +1R, target +3R, no costs). They describe luck under this payoff shape. They say nothing about whether this plan has an edge.

| Question | Answer |
|---|---|
| How often is a trader with no edge at all ahead after 30 trades? | 46 times in 100 |
| How often does that trader show an average above +0.20R after 30 trades? | 20 times in 100 |
| How often is a trader with a real +0.20R edge behind after 30 trades? After 100? | 22 times in 100. 9 times in 100. |
| Worst drawdown a +0.20R trader should expect inside 100 trades | Median 10R. One in ten sees 16R or more. |
| How often does a +0.20R trader hit a 10R drawdown inside 100 trades? | Half the time |
| Trades before a +0.20R edge is likely to show as a 95% lower bound above zero | 160 for an even chance, 365 for four chances in five. At two trades a week that is about a year and a half, and three and a half years. |
| The same for a +0.50R edge | 30 trades for an even chance, 69 for four in five |
| What does the break-even rule cost? | If price drifts at a steady rate, moving the stop to entry at +1R keeps about two thirds of the expectancy of holding for +3R or -1R. It buys a smoother ride and pays for it in average result. Whether real reversals behave that way is for the journal to show. |

What follows from that:

- Thirty live trades cannot tell a real edge from none. At one to three trades a week, live trading alone would take years to answer the question.
- Bar replay is the practical route to a sample. Practice on old data goes into the same journal under a simulated clock and is kept apart from real trades:

```bash
python3 -m futures_copilot zone add 7010 7013 --id R1 --replay --at "2026-11-10 08:00"
python3 -m futures_copilot check --direction short --zone R1 --entry 7003.75 --stop 7008.50 --replay --at "2026-11-10 10:14"
python3 -m futures_copilot stats
```

- A replay time must be in the past: the engine refuses one later than the real clock.
- Replay is only evidence if it is run honestly. Choose the sessions before looking at them, as one unbroken block of dates. Mark the zones before stepping past 09:30. Step one bar at a time. Log every trade the rules allow, the losers included.
- `stats` never calls a result an edge on fewer than 100 trades, and it reports replay, demo and live trades separately.

### Proposed scaling milestones

The plan says ES comes "only after scaling milestones are met" and does not define them. This is a proposal. The trader has not adopted it, and moving phase is the trader's decision in every case.

| Move | Proposed requirement |
|---|---|
| DEMO to LIVE_MICRO | 100 replay trades with the 95% lower bound on expectancy above zero. Then 30 demo trades on the live clock with rule adherence of 90% or better, expectancy above zero and no drawdown past 12R. |
| LIVE_MICRO to LIVE_EMINI | 100 live trades with adherence of 95% or better, the 95% lower bound on expectancy above zero and no drawdown past 20R. |

The drawdown limits sit where a trader with a real +0.20R edge would reach them about one time in twenty (12R inside 30 trades: 5 in 100; 20R inside 100 trades: 4 in 100). A limit of 10R over 100 trades would fail that trader half the time.

One ES contract is ten MES contracts. Raising the cap on MES scales in steps of one micro contract, which is a smaller step than the jump to ES and uses the same rules.

## 11. Keeping the journal across conversations

Everything the engine knows is rebuilt from one file, `journal.jsonl`, on every run. The file lives outside the repository (`~/.futures_copilot/`, or the folder named by `FUTURES_COPILOT_HOME`) because the repository is public and the journal is not.

On the trader's own computer the file stays on disk and nothing more is needed beyond a backup. In a cloud session the disk is new every time, so the journal is copied to a private mirror and restored from it:

- **The mirror** is a private Google Sheet named `Futures Co-Pilot Journal` in the trader's Drive, found by its name. Its `Journal` tab has seven columns: `recorded_utc`, `session_date`, `type`, `mode`, `summary`, `record_json`, `journal_digest`. One journal record per row, oldest first, every cell stored as text. A restore reads `record_json` and `journal_digest`; the other columns are there for a person to read. Nobody edits, sorts or deletes a row, except to write the whole mirror again from the journal in the one case below (writing the mirror again).
- **The digest.** `journal verify` prints the record count, the id of the last record and a 12-character digest of what every record says. Each export writes that digest in the last row's `journal_digest` cell, so the mirror always ends with the digest of everything above it. The digest vouches for the rows that were copied. It cannot vouch for a row that never reached the mirror. Nor can it tell a mirror or a backup that lost its newest rows, its last digest cell with them, from an older copy: the rows above still match the digest written with them, and a cap tightened, a zone marked or a trade logged in the lost rows is quietly undone. That is why every restore ends with a read-back to the trader.
- **Restore before any write.** At the start of a conversation with an empty journal, read the whole tab (`Journal!A:G`) and save the answer, exactly as it came back, to `~/.futures_copilot/mirror_rows.json`: the journal's own folder, outside the repository (with `FUTURES_COPILOT_HOME` set, that folder instead). The rows hold every trade and every result, and the repository is public. Then import it:

```bash
python3 -m futures_copilot journal import ~/.futures_copilot/mirror_rows.json
python3 -m futures_copilot journal verify
```

Then read back to the trader what the journal now holds: the cap, the phase, the stop anchor, the contract month and the zones (`status`, `config show`, `zone list`), with the time the newest imported row was written, and ask whether anything was changed or traded after it. Record again what was changed, and log what was traded with `--backfill --at` the time it happened.

`journal import` accepts the rows as a spreadsheet connector returns them, an export file, or a copy of `journal.jsonl`. It adds only records it does not already hold. It writes nothing if any record is damaged, if a record carries the id of one already held but says something else, or if the rows do not match the last digest written with them (a row changed or lost on the way). A save made by hand can go wrong by one character; the digest is what catches it. It also writes nothing if a record is dated after the moment of the import, voids an entry or exit before that session has closed, or voids a check that has an entry. And it writes nothing if an `import` record already held says it brought in a record that arrives only now: two copies have been mixed. Restore from one complete copy instead. Nor does it write an entry that may log a trade the journal already holds: one that would stand in one chain with an entry held (on the same check, or through `--relogs`), or one that opened before a restore, on the same day, instrument and direction as an entry put back by hand after that restore, whichever side holds the one put back: this journal, after one of its restores, or the rows, after one of theirs. An entry logged by hand before a restore whose copy lacked it was put back for that restore too, when it was written before that journal's first restore of its day; a fill made after that first restore and logged late was not. A trade put back carries the broker's time and a newer copy the time it was logged, and a size or fill typed by hand can differ, so neither is compared. Imported, one trade logged twice would count twice and lock the day. A trade the restored copy held was not put back, so two trades restored together are never such a pair, and an entry the rows put back is not paired, for the rows' restore, with one they hold as well. An entry this journal put back is still paired with an entry the rows bring that opened before this journal's restore, even when the rows hold the put-back too: a mirror written by two sessions can hold one trade twice. The refusal names the pair; ask the trader what the broker shows. One trade: keep one copy, this journal (leave the rows out) or the rows (`journal set-aside --readable`, import them alone, then log again what this journal holds that they lack; a fill on a check they lack goes in as unapproved). Two trades: log the one the rows hold by hand, as it happened; when it went in on a check this journal lacks, logged by hand it would lose its check, so keep the rows instead, as for one trade, and log this journal's trade again with the rest. If the refused rows were the mirror's and this journal is kept, the mirror holds both copies: write it again (below).

Rows that no digest vouches for are still imported, with limits. They are the rows of a copy that has no digest cell, the rows below the last digest cell, and a restore forced with `--unchecked`. Settings, zones and removals among them count from the moment of the import, not from the time they carry, and none of them overrules a setting this journal recorded later. A check among them can approve only a fill made after the import, and a trade among them is judged by the settings that came in with it. An import of such rows made on a session day before 11:30 locks that day: a restore that may have lost a row cannot be trusted to count the day. Read all seven columns, so the digest comes with the rows.

Every import that adds a record writes an `import` record of its own, with how many records it added, what the digest check found, and the records this journal already held that the rows did not. It cannot be voided. A large import writes it in several parts, each small enough for one cell of the mirror, and `status` and `debrief` show them as one. It goes to the mirror with the next export. When the journal held records the rows lacked, the import says so: if the rows came from the mirror, the mirror lacks them, and the next export after the mirror's last id includes them.

- **A restore inside the window.** A conversation that ends between a verdict and its copy leaves the mirror a fill short, and that mirror still matches its own digest. So an import that adds records, or a set-aside, made between 09:30 and 11:30 New York time on a session day holds every approval. `status` says RESTORED AT the time, INSIDE THE WINDOW, and every check answers NO TRADE — RESTORED: CONFIRM TODAY WITH THE BROKER. The order is the engine's. First read back the settings and zones (above), then ask the trader for every fill, stop move and exit the broker shows since the mirror's last row. Log each one made before the restore with `--backfill --at` the time it happened: a fill on its check when this journal holds it, otherwise as unapproved. Then, on the trader's word that the broker and the journal agree up to the restore, confirm, naming in the note any fill made after it:

```bash
python3 -m futures_copilot journal confirm --note "broker shows one MES short, stopped"
```

Then log each fill made after the restore on its check, at once and before any new check: until the day is confirmed, such a fill is held, and once it is, its check approves what it did. A locked day approves nothing: a fill made after the day locked goes in as unapproved, and an import no digest vouched for locks the day from the import, so after such a restore every later fill does. The confirmation is given on the real clock and covers the restores made before it; one typed in the restore's own second is refused, so confirm a second later. A later restore inside the window needs another. It is given on the restore's own day: once midnight New York time has passed, that day can no longer be confirmed, a fill made after its restore is logged as unapproved, and the debrief of that day says the restore was never confirmed and that such a fill is logged with `--unapproved`. A confirmation the set-aside file showed is kept in the set-aside record, whatever day the file is moved, so it is not lost with the file. A confirmation that came in with the rows vouches only for the restores made before it, never for the import that brought it. If a journal set aside that day showed trades opened that day, before it was moved, that the journal now does not account for, the day is locked at any hour, `status` and `debrief` name the file and the count, and the confirmation is refused until each one is logged with `--backfill --at` the time it happened (on its check when this journal holds it, otherwise as unapproved). An entry voided before the move is not one of them. If logging them makes the day's 2 trades, the day is done from the moment its second trade opened (before the move, when the set-aside file held both): `status` says the day is done, and a fill made after that goes in as unapproved. Otherwise the lock clears once each is logged, and `status` says no new trade until then. The count reads a damaged file line by line, a record broken over lines (a line break typed into it, a hard wrap) as one: an entry whose session date or time alone names the day counts, and one an earlier set-aside already counted is not counted again, whatever time it now carries. A line that no longer reads counts as an entry when it still shows one of an entry's own fields, or its type, and the day. An exit of the day whose trade no entry line names counts that trade, unless an entry line that may be its own, one whose trade id does not read or is a character or two off, opened before it; a line whose trade an exit names, or whose entry is void, is another trade's. A field counts only where one begins: a check's `worst_fill` or a void's `target_type` broken by a character is not an entry's. The count carries through a second set-aside, and so does what accounts for it: an entry voided between the two moves still accounts for its trade. It counts trades and cannot tell them apart: a trade logged that is not the one the file held makes the count all the same, so ask for every fill the broker shows since the mirror's last row, not only enough to meet it. A fill typed to the minute of the set-aside is refused until it is given with seconds, since its second decides whether the file held it; a fill in the set-aside's own second is not one the file held, so one typed to a minute that begins at the set-aside is logged as typed. A trade the old file held by mistake, one the broker does not show, is best left unlogged: that day stays locked and its debrief keeps the MISSING TRADES line, and the next session starts clean. Logging it and voiding it after the close, with the reason, also accounts for it, but the void keeps any rule it broke (section 5, reading 16): logged as unapproved, it counts as a trade that did not follow the plan. In a cloud session the set-aside file lives on a disk that does not outlast the conversation, so the broker's fills are the record. The refusal offers to import the set-aside file only when it read when it was set aside, is still on the disk and may log no trade this journal already holds (the import's rule, above); it says which of the three is not so, and for the last, how to keep one copy. A restore made before the open holds nothing, and its answer says when the newest row imported was written: log anything the broker shows after that before the first check.

- **When the digest check fails,** read the tab again, all of it, and import again. If it still fails the mirror itself is damaged. Say so, and approve nothing until the trader has compared the day with the broker's record. Only on the trader's word:

```bash
python3 -m futures_copilot journal import ~/.futures_copilot/mirror_rows.json --unchecked
```

That restores what is there and writes an `import` record saying the check failed. Before 11:30 on a session day it also locks the day.

- **Copy out after every command that writes.** The engine prints the ids it wrote. Export everything after the last id already in the mirror and append those rows, as they are, below the last row of the `Journal` tab:

```bash
python3 -m futures_copilot journal export --after X-73d922
python3 -m futures_copilot journal tail -n 5
```

During the window the verdict goes to the trader first and the copy follows it. Append the rows unchanged. A batch appended twice does no harm. Every command that writes counts: `manage` writes when it records +1R, and `journal import`, `journal set-aside` and `journal confirm` write their own records. `--after` also takes in records written later than that id that sit above it in the file, and the records an import listed as held here but missing from the rows: a restore leaves records written before it above the rows it brings in. After a restore, export after the mirror's last id, so the import record and anything written before it reach the mirror.

- **If the journal cannot be read,** every command answers NO TRADE — JOURNAL UNREADABLE and nothing is approved until it is restored. A day whose count cannot be verified is a day without trades. Move the damaged file aside (it is kept under a new name in the same folder, never deleted, and the fresh journal records the move and how many of the day's trades the old file showed), then restore:

```bash
python3 -m futures_copilot journal set-aside
python3 -m futures_copilot journal import ~/.futures_copilot/mirror_rows.json
```

- **If the rows clash with this journal,** for example a zone marked under the same `--id` in both, the import is refused and names the way out. `journal set-aside --readable` moves a journal that still reads, under a new name; import the rows into the fresh journal, then mark the zone again under an id the rows do not use.

- **Writing the mirror again.** The mirror is changed in one case only: an import of the mirror's rows was refused because it may log a trade twice, and the trader keeps this journal. The mirror then holds both copies of the trade, and every later restore from it would be refused, or count the trade twice. Write `journal export --out ~/.futures_copilot/mirror_new.jsonl` (outside the repository), write its rows over the `Journal` tab from row 2 down, clear any rows left below them, then read the whole tab back and import it into this journal: the import must add nothing and say the rows match the digest. If it does not, read again and write again; approve nothing until it does.

## 12. Limits

- The engine has no market data. It knows the prices it is given and nothing else.
- Reading a chart is a judgement, and a model reading a screenshot can misread a price or a candle. That is why the prices are echoed back, why the engine checks them against each other, and why the trader stays responsible for every order.
- The engine cannot see the broker. A trade that is never reported is never counted, which is what the daily reconcile is for.
- The release tiers, the grading scale and the milestones are proposals. Nothing in them has been tested on this plan's trades.
- The digest catches a row lost or changed on the way to the mirror and back. It cannot tell a copy that lost its newest rows from an older copy (section 11). It is not a seal: anyone can compute one. The co-pilot imports only rows it read from the mirror itself, never a file it was handed.
- Input has bounds. A time must fall between the years 1990 and 2100, and a number may have at most nine digits before the point. Anything outside is refused.
- One command at a time. A command holds a lock on the journal while it reads and writes. A second command started at the same moment waits; after 30 seconds it gives up, writes nothing, and says to run it again.
- Every command rebuilds the day from the whole journal. Measured in a cloud container on a journal of 12,600 records (years of practice at this plan's pace), `status`, `check`, `enter` and `exit` answered in under a second and a full restore took about two seconds.
- A case the engine was not written for answers NO TRADE — ENGINE ERROR. Nothing is approved on that answer, and any record written before the failure is named so it can be checked.
- Holiday closures are computed from the New York Stock Exchange's standing rules. A closure announced at short notice (a day of mourning, a storm) is not known to the engine until it is added to the code.
- None of this is financial advice. It enforces a plan the trader wrote.

## 13. Inputs only the trader can give

| Input | Why it matters | Command |
|---|---|---|
| Risk cap per trade | Nothing can be sized without it | `config set max_risk 40` |
| Phase | Decides which instruments are allowed and which milestone applies | `config set phase DEMO` |
| Account balance (optional) | Lets the engine warn when the cap is more than 2% of it | `config set balance 5000` |
| Contract month | Ties zones to a contract and tracks expiry | `config set contract MESH7` |
| Where the stop goes | Decision 1 in section 5. It moves the size and the win rate of every trade. | `config set stop_anchor swing` |
| Commission and fees per side, from the broker's statement | Replaces the placeholder in every cost estimate. 0.62 here is only an example. | `config set commission_mes 0.62` |
| Real-time data and stop orders | Asked once per platform (section 3.2) | None |
