# Daily Alpaca → trading journal sync

The trading journal is a Google Sheet (owner's Drive, "Trading Journal").
Every weekday evening a scheduled Claude session copies the Alpaca paper
account into it. This file is the procedure that session follows. Nothing
here places, changes or cancels an order: the broker side is the read-only
export in `paper/journal_export.py`, run by GitHub Actions with the
repository's paper keys. The session itself never holds a key.

## What the sync may and may not touch

| Tab | The import writes | The import never writes |
|-----|-------------------|-------------------------|
| Master Trade Log A:V | rows with ids `AP-…`: new rows whole; on existing rows only the columns it owns, and in a daily (delta) run only the cells whose broker value changed. Mark Price is kept current. | Setup, Market Conditions, Entry Rationale, Entry Chart Link, Exit Rationale, Exit Chart Link, Notes once a row exists; any row whose id does not start with `AP-` |
| Strategy Compliance A:AA | Stop-loss set?, Profit target set?, Exit per strategy? (what the fills prove) | every other answer, emotion, behaviour and note |
| Trade Executions A:K | all rows (rebuilt from the first changed row) | – (the sync stops if a row without an `AP-` id is there) |
| Account History A:E, I:J | cash activities; broker statements on flat days | – (the sync stops if a cash row of another account is there) |
| Settings B6:B7, B16 | start balance and date; the last-synced marker | everything else; formulas anywhere |

A blank import value never clears a cell in a full pass, so a stop or a
planned quantity the operator typed stays. In a daily pass a value the
broker record changes is written even over a correction, because the
record changed.

`Settings & Instructions`!B16 holds `export <generated_at> | rows v<N>`:
the export the Sheet was last synced from and the version of the row
code. C16 is a live formula: row counts and imported-row counts of each
block, reconciled statements, and the last trade id.

## Procedure (the scheduled session)

Run from the repository root.

1. Get the code and the history (the sync needs older exports):
   ```bash
   git fetch --unshallow origin 2>/dev/null || true
   git fetch origin main claude/architectural-drift-assessment-wseflz
   git checkout -B journal-sync origin/claude/architectural-drift-assessment-wseflz
   ```
2. Read `'Settings & Instructions'!B16:C16` with the Google Sheets
   connector (get_values). B16 is the marker, C16 the fingerprint.
3. Is there an export from the last 6 hours?
   `cd rs_options && python3 -m paper.journal_sync newest` prints the
   newest `generated_at` on any fetched branch. On weekdays the export
   workflow runs from main at 22:40 UTC and commits to main, so a session
   started after that normally finds a fresh export on `origin/main` and
   skips the rest of this step. If it is older than 6 hours:
   write the current UTC time into `rs_options/docs/reports/journal_request.txt`,
   commit it ("Journal export request") on
   `claude/architectural-drift-assessment-wseflz` and push (no force; on a
   rejected push, `git fetch` + `git merge --no-edit FETCH_HEAD`, push again).
   The push starts `.github/workflows/journal_export.yml`, which commits
   a fresh `journal_export.json` to that branch in about 2 minutes. Run
   `git fetch origin claude/architectural-drift-assessment-wseflz` and
   `newest` again every minute, for at most 15 minutes. If no new export
   arrives, report that and stop.
4. Plan:
   ```bash
   python3 -m paper.journal_sync plan --synced "<B16>" --fingerprint "<C16>" > /tmp/plan.json
   ```
   - `mode: none`: nothing changed. Report and stop.
   - `mode: need_ids`: read `'Master Trade Log'!A5:A1004` and
     `'Strategy Compliance'!A5:A1004`, save
     `{"trades": <values>, "compliance": <values>}` to `/tmp/ids.json`, run
     `plan` again with `--ids /tmp/ids.json`.
   - `mode: blocked`: write nothing. Report every line of `problems`.
   - `mode: full` or `delta`: apply every entry of `writes`, in order, with
     update_values(`range`, `values`). A `null` cell means "leave it": pass it as null.
5. Verify: read C16 again and `'Settings & Instructions'!A100:B117`,
   save the latter's values array to `/tmp/validation.json`, then
   ```bash
   python3 -m paper.journal_sync verify --plan /tmp/plan.json --fingerprint "<new C16>" --validation /tmp/validation.json
   ```
   Only on `PASS` write `plan.marker.value` to B16. On `FAIL` leave B16 as
   it was (the next run then re-places every row) and report the lines.
6. Report in a few lines: trades added or changed, closed-trade count,
   realized P&L, equity, and the paper trader's state from
   `rs_options/docs/reports/paper_trading.txt` on `origin/main` (for
   example the drawdown freeze that blocks new entries).

## How the Sheet measures risk (for reading the report)

Planned risk is the distance to the stop times the quantity. A long
option with no stop is measured by the premium paid, the most it can lose,
so it has an R and is checked against the 1% / $1,000 per-trade limits.
Any other position with no stop (shares, ETFs, a short option, shares
delivered by an exercise) has no measured risk and is flagged NO STOP.
The import answers "Exit per strategy?" from the fills: Yes when the
broker's own stop or target order closed the trade; for a stop exit the
bot sent itself, No when it filled more than half the planned risk beyond
the stop and Partial otherwise; every other exit is left blank for the
trader. Trades answered No lost more than about 1.5R by construction, so
the Sheet says so next to the compliant / non-compliant comparison.

## Changing the row code

`paper/journal_rows.py` builds the rows. When a change makes the same
export produce different rows, bump `ROWS_VERSION` there: the next sync
then sees a marker with the old version and re-places every row by id
instead of trusting the last export as its baseline. Tests:
`cd rs_options && python3 -m pytest -q tests/test_journal_export.py tests/test_journal_sync.py`.
