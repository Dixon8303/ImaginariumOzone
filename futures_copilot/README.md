# Futures Co-Pilot

A rule keeper for one trading plan: 1-minute reversals on MES (and later ES) at pre-marked 15-minute zones, between 9:30 and 11:30 New York time.

You send a chart or the prices of a setup. It answers **TRADE VALID** with the exact size, stop and target, or **NO TRADE** with the reason. It counts your trades for the day, stops you when the plan says stop, and keeps a journal of everything.

It never places an order. You do that, in your own trading platform.

- The plan, word for word, and how every rule is applied: [PLAYBOOK.md](PLAYBOOK.md)
- This page: how to use it day to day

## Two ways to use it

**Through Claude (the usual way).** Open a Claude Code session on this repository and say "futures co-pilot". Claude runs the commands on this page for you. You talk in plain words and send screenshots.

**By hand, in Terminal on your Mac.** Every command on this page can be typed directly. Nothing needs installing: it runs on the Python that comes with macOS.

```bash
cd ~/ImaginariumOzone
python3 -m futures_copilot status
```

If your copy of the repository is in a different folder, use that folder in the `cd` line.

## The first time

Three things have to be set before it can approve anything. Each is one line.

```bash
python3 -m futures_copilot config set phase DEMO
python3 -m futures_copilot config set max_risk 40
python3 -m futures_copilot config set contract MESH7
```

- `phase` is `DEMO`, `LIVE_MICRO` or `LIVE_EMINI`.
- `max_risk` is the most you will lose on one trade, in dollars. The plan says $20 to $50. Pick the number.
- `contract` is the contract month you are trading. `status` tells you the current one.

Through Claude, say: "Phase demo, max risk 40 dollars, contract MESH7."

## A trading day

### Before 9:30 New York time (6:30 Pacific)

Mark your zones from the 15-minute chart. A zone marked after the open cannot be traded that day, so this has to happen first.

```bash
python3 -m futures_copilot zone add 7010 7013 --id R1 --label resistance
python3 -m futures_copilot zone add 6976 6980 --id S1 --label support
python3 -m futures_copilot status
```

Through Claude, say: "Zones today: R1 7010 to 7013 resistance, S1 6976 to 6980 support."

You need at least two: the zone you expect price to turn at, and the next one in the way, which is where the 1:3 is measured to.

To take an old zone off the list:

```bash
python3 -m futures_copilot zone remove --id R1 --reason "broken on Friday"
```

### When a setup appears

Send Claude the screenshot and the prices. Typed prices are faster and safer than prices read from a picture. This is the short version for a short trade:

```text
SHORT at R1
move 6990 to 7012
higher low 7006, lower low 7003.50, lower high 7008.25
trigger candle 7007.50 / 7008 / 7004 / 7004.25  (open / high / low / close)
entry 7003.75, stop 7008.50
```

For a long, the same lines with the mirror-image prices: the lower high that broke, the higher high that broke it, the higher low that followed.

You can send it in two parts. Send everything except the trigger candle as soon as the lower high has formed, and you will know at once whether the zone, the structure and the size work. Send the trigger candle when it closes.

The answer comes back in one of two shapes.

```text
**TRADE VALID — SHORT 2 MES**
- Checklist: 5 of 5 PASS, 1:5.00 to the target
- Entry 7003.75 | Stop 7008.50 (4.75 pts) | Target 6980.00
- Size 2 MES: $47.50 at risk, limit $50.00
- Skip any fill past 7003.50
- Place the hard stop with the entry order. No stop, no trade.
- At +1R (6999.00): move the stop to entry
- Note: estimated costs on a losing trade are $5.00 per contract, 21% of 1R; after costs the ratio is about 1:4.00.
- Check C-3837bf | 0 of 2 trades taken today
```

```text
**NO TRADE — STOP TOO WIDE FOR RISK CAP**
- 5. 1:3 R:R and size: FAIL - 1:1.93 to first zone in the way: S1 at 6980.00 (the plan needs 1:3); STOP TOO WIDE FOR RISK CAP: 12.25 pts is $61.25 per contract against a $50.00 cap
- PASS: 1, 2, 3, 4
- Do not take this trade.
- Check C-c4aa63 | 0 of 2 trades taken today
```

The second answer is the same setup with the stop moved up to 7016.

NO TRADE is final for that setup. Changing a number to get a yes is the thing this tool exists to stop.

### When your order fills

Tell Claude the fill price: "Filled at 7003.75." By hand, use the check id from the answer:

```bash
python3 -m futures_copilot enter --check C-3837bf --fill 7003.75
```

It will ask whether your stop order is in the market. Make sure it is before you do anything else.

If the day changed after the check (another trade, a new zone, a changed setting), the check no longer stands and the fill is refused. A fill that has already happened is then logged as unapproved (see below).

### While the trade is open

Tell Claude where price is: "Price 6999." By hand:

```bash
python3 -m futures_copilot manage --price 6999
```

It tells you what the plan says to do at that price. At +1R it tells you to move your stop to your entry. After you move it in your platform, log it:

```bash
python3 -m futures_copilot stop --price 7003.75 --reason breakeven
```

If the candles are running fast toward your target, give it the high of the last candle (for a short) or the low (for a long), and it gives you the trailing stop price:

```bash
python3 -m futures_copilot manage --price 6993 --behind 6996.50
python3 -m futures_copilot stop --price 6996.75 --reason trail
```

A stop only ever moves toward profit. If you move it the other way, log it anyway. It is recorded as a rule violation, and that is better than a journal that lies.

### When the trade closes

"Out at 6980, target, fees 2.50." By hand:

```bash
python3 -m futures_copilot exit --price 6980 --reason target --fees 2.50
```

The reason is one of `target`, `stop`, `breakeven`, `trail`, `manual` or `time`. `--fees` is what your broker charged for the whole trade. Leave it off if you do not know yet.

### At 11:30 New York time (8:30 Pacific)

Stop. No new trades. Cancel any entry order that has not filled. A trade that is already open keeps its stop and target.

### After the session

"Debrief." By hand:

```bash
python3 -m futures_copilot debrief
python3 -m futures_copilot review --grade A --adherence Y --note "Sent the check before the trigger candle had closed. Wait for the close."
python3 -m futures_copilot debrief --reconciled yes
```

- `debrief` shows the day: checks run, trades taken, rules broken, reviews you still owe.
- `review` grades each closed trade: setup grade A, B or C, whether you followed the rules (Y or N), and one thing to do better. The R-multiple is worked out for you.
- `debrief --reconciled yes` records that the trades in the journal match your broker's statement for the day. If they do not match, log the missing trade first (below), then reconcile.

A day with no trades is a good day. The debrief says so.

## What stops you

| You see | It means |
|---|---|
| OUTSIDE THE TRADING WINDOW | It is before 9:30 or after 11:30 New York time |
| NO SESSION TODAY | Weekend or market holiday |
| DAY LOCKED | Two trades taken, two losses in a row, the daily loss limit reached, or the journal restored today from a copy that could not be checked |
| POSITION ALREADY OPEN | You already have a trade on |
| REVERSALS ONLY | The idea is a breakout or a continuation |
| RISK CAP NOT SET | `max_risk` has not been set |
| STOP TOO WIDE FOR RISK CAP | One contract with that stop risks more than your cap |
| ES LOCKED | ES is only allowed in phase `LIVE_EMINI` |
| JOURNAL UNREADABLE | The journal file is damaged. Nothing is approved until it is restored. |
| ENGINE ERROR | The engine met a case it was not written for. Nothing is approved on that answer. |

## Changing a rule

Each setting is one line, and [PLAYBOOK.md](PLAYBOOK.md) sections 5 and 6 list them all with what they do.

```bash
python3 -m futures_copilot config show
python3 -m futures_copilot config set max_risk 30
python3 -m futures_copilot config set news_blackout on
```

A change that makes a rule stricter applies at once. A change that loosens one (a higher cap, a tighter stop rule, ES) is recorded and starts at the next session. That is deliberate: the middle of a trading morning is the wrong time to give yourself more room.

## Logging a trade you took without asking

It happens. Log it as it happened.

```bash
python3 -m futures_copilot enter --unapproved --backfill --at "2026-12-21 10:40" --direction long --fill 6990 --contracts 1 --stop 6985
python3 -m futures_copilot exit --backfill --at "2026-12-21 10:52" --price 6985 --reason stop
```

The time is New York time. The trade is marked unapproved and counts toward the day's two.

## Fixing a typing mistake

Nothing is ever deleted. A wrong record is cancelled with `void` and a reason, and it stays on file marked as void.

```bash
python3 -m futures_copilot journal tail -n 5
python3 -m futures_copilot void X-73d922 --reason "typed the wrong exit price"
```

A wrong entry or exit can be voided only after 11:30 that day. Voiding does not hide a broken rule: a stop moved the wrong way stays a violation, and the debrief lists every void with its reason.

## Practising on old charts

Bar replay in your charting platform, with the same rules and a clock you set yourself. Practice trades are kept apart from real ones.

```bash
python3 -m futures_copilot zone add 7010 7013 --id R1 --replay --at "2026-11-10 08:00"
python3 -m futures_copilot zone add 6976 6980 --id S1 --replay --at "2026-11-10 08:00"
python3 -m futures_copilot check --direction short --zone R1 --entry 7003.75 --stop 7008.50 --replay --at "2026-11-10 10:14"
python3 -m futures_copilot stats
```

`stats` shows expectancy, drawdown, rule adherence and how far you are from the proposed milestones. It will tell you plainly when there are too few trades for the numbers to mean anything. PLAYBOOK.md section 10 explains why that takes longer than anyone would like.

## Where the journal lives

One file: `~/.futures_copilot/journal.jsonl` on your Mac. It is outside this repository on purpose. The repository is public and your trading record is not.

```bash
python3 -m futures_copilot journal path
python3 -m futures_copilot journal verify
python3 -m futures_copilot journal export --out ~/Desktop/futures_journal_backup.txt
```

Back that file up. If you lose it, the trade history and the statistics go with it. To put a backup back:

```bash
python3 -m futures_copilot journal import ~/Desktop/futures_journal_backup.txt
```

If the journal file is damaged, set it aside first. It is kept under a new name in the same folder, never deleted:

```bash
python3 -m futures_copilot journal set-aside
python3 -m futures_copilot journal import ~/Desktop/futures_journal_backup.txt
```

A backup made with `journal export` carries its digest, so the restore is checked. A copy without one is restored too, but if that happens before 11:30 on a trading day, the day is locked.

When Claude runs in the cloud instead of on your Mac, the disk is wiped between sessions, so Claude keeps a copy of the journal in a private Google Sheet named `Futures Co-Pilot Journal` in your Drive and restores it at the start of each session. Leave that sheet alone: do not edit, sort or delete its rows. Every copy carries a fingerprint of the whole journal, and a restore is refused when the rows no longer match it. PLAYBOOK.md section 11 has the steps.

## If something looks wrong

| Problem | What to do |
|---|---|
| `Cannot do that: ...` | The command was refused and nothing was written. The message says why. |
| The time looks wrong | The clock is your computer's. Fix the computer's date and time. |
| A price was refused | Prices move in steps of 0.25. 7003.80 is not a price MES trades at. |
| `NO TRADE — JOURNAL UNREADABLE` | Run `python3 -m futures_copilot journal set-aside`, then import your backup (above). Do not trade until it reads. |
| `the rows do not match the digest written with them` | The copy of the journal is damaged or incomplete, so it was not restored. Have Claude read the sheet again. If it still fails, check your broker's record of the day before any trade. |
| `DAY LOCKED: the journal took in rows no digest vouches for` | The journal was restored from a copy that could not be checked. No more trades that day. The next session starts as normal. |
| A command is not found | Run it from the repository folder, the one that contains `futures_copilot`. |

## For developers

Python 3.9 or later, standard library only.

```bash
python3 -m pytest futures_copilot/tests -q
python3 -m futures_copilot.tools.expectancy_sim
```

Every number the engine enforces is in `config.py`, labelled as part of the plan, a reading of it, an option or an assumption. Nothing in this folder imports from, or is imported by, any other part of the repository.
