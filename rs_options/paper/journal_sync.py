"""Keep the trading-journal Sheet in step with the Alpaca paper account.

    python -m paper.journal_sync newest [--after ISO-TIME]
    python -m paper.journal_sync plan --synced "<Settings B16>" --fingerprint "<Settings C16>"
                                      [--ids ids.json] [--full] > plan.json
    python -m paper.journal_sync verify --plan plan.json --fingerprint "<Settings C16>"
                                        --validation validation.json

Pure, like journal_rows: no network, no broker, no Google API. A Claude
session runs it and carries the plan to the Sheet through the Google
Sheets connector (docs/JOURNAL_SYNC.md has the full procedure):

  1. read 'Settings & Instructions'!B16:C16: B16 names the export the Sheet
     was last synced from, C16 is a live fingerprint of the input blocks
     (row counts, imported-row counts, reconciled statements, last trade id)
  2. run `plan`. mode "none": nothing changed. mode "need_ids": read the
     ranges it lists, save each get_values "values" array in one JSON file
     ({"trades": [...], "compliance": [...]}) and run `plan` again with
     --ids. mode "blocked": stop and report the reasons. Otherwise apply
     every entry of "writes" in order with update_values; a null cell
     means "leave this cell as it is"
  3. read C16 again and 'Settings & Instructions'!A100:B117, save the
     latter's "values" array, run `verify`
  4. only when verify prints PASS, write plan["marker"]["value"] to B16

What the import may write. Master Trade Log and Strategy Compliance rows
are keyed by Trade ID. A row the import adds is written whole. On a row
that is already there, the import never touches the operator's columns
(journal_rows.TRADE_OPERATOR_COLS; on Strategy Compliance every answer
except the three the broker record proves, COMPLIANCE_IMPORTER_COLS),
never clears a cell because it has no value for it (the operator may have
typed a stop, a planned quantity or an allocated capital), and in delta
mode writes only the cells whose imported value changed since the last
sync, so a correction typed over an imported value stands until the
broker record itself changes. The one exception is Mark Price, which the
import keeps current and clears when the position closes. Trade
Executions, the cash ledger and the broker statements belong to the
import: they are rewritten from the first row that changed.

Delta mode needs the last synced export, found in git history by its
generation time, and a fingerprint showing the Sheet still holds exactly
what that export produced. Anything else (no history, rows the operator
added, a sync that stopped half way) falls back to full mode, which reads
the Trade ID columns and places every row by its id.
"""
from __future__ import annotations

import argparse
import json
import os
import re
import subprocess
import sys
from decimal import Decimal

from paper import journal_rows as jr

REPO = os.path.dirname(os.path.dirname(os.path.dirname(os.path.abspath(__file__))))
EXPORT_PATH = "rs_options/docs/reports/journal_export.json"
LEDGER_PATH = "rs_options/docs/reports/paper_ledger.json"
SETTINGS = "Settings & Instructions"
MARKER_CELL = f"'{SETTINGS}'!B16"
FINGERPRINT_CELL = f"'{SETTINGS}'!C16"
VALIDATION_RANGE = f"'{SETTINGS}'!A100:B117"
FIRST_ROW = 5
MAX_CELLS = 900                      # per update_values call
ISO_RE = re.compile(r"\d{4}-\d{2}-\d{2}T\d{2}:\d{2}:\d{2}(?:\.\d+)?(?:Z|[+-]\d{2}:\d{2})?")
VERSION_RE = re.compile(r"rows v(\d+)")
FP_RE = re.compile(r"MTL (\d+)/(\d+).*?TE (\d+)/(\d+).*?SC (\d+)/(\d+).*?"
                   r"CASH (\d+)/(\d+).*?STMT (\d+)/(\d+).*?LAST (\S*)")

# block -> (sheet, first column letter, columns, capacity in rows)
BLOCKS = {
    "trades": ("Master Trade Log", "A", 22, 1000),
    "compliance": ("Strategy Compliance", "A", 27, 1000),
    "executions": ("Trade Executions", "A", 11, 3000),
    "cash": ("Account History", "A", 5, 200),
    "statements": ("Account History", "I", 2, jr.STATEMENT_ROWS),
}
KEYED = {
    # block -> (columns only the operator writes once the row exists,
    #           columns the import keeps current even when blank)
    "trades": (set(jr.TRADE_OPERATOR_COLS), {13}),
    "compliance": (set(range(27)) - set(jr.COMPLIANCE_IMPORTER_COLS), set()),
}
FP_KEYS = ("trades", "executions", "compliance", "cash", "statements")


# ─── exports in git ─────────────────────────────────────────────────────
def git(*args: str) -> str | None:
    try:
        out = subprocess.run(["git", "-C", REPO, *args], capture_output=True, text=True,
                             timeout=60)
    except (OSError, subprocess.TimeoutExpired):
        return None
    return out.stdout if out.returncode == 0 else None


def load_json(text: str | None):
    try:
        return json.loads(text) if text else None
    except ValueError:
        return None


def at(rev: str, path: str):
    """A JSON file as it is at a git revision ("" = the working tree)."""
    if rev == "":
        try:
            with open(os.path.join(REPO, path)) as fh:
                return json.load(fh)
        except (OSError, ValueError):
            return None
    return load_json(git("show", f"{rev}:{path}"))


def newest_export() -> tuple[dict | None, dict, str]:
    """The freshest export on any fetched branch or in the working tree,
    with the paper ledger from the same place. (export, ledger, source)"""
    refs = [""] + [r for r in (git("for-each-ref", "--format=%(refname)", "refs/remotes") or "")
                   .split() if not r.endswith("/HEAD")] + ["HEAD"]
    best = (None, {}, "")
    for ref in refs:
        ex = at(ref, EXPORT_PATH)
        if ex and str(ex.get("generated_at") or "") > str((best[0] or {}).get("generated_at") or ""):
            best = (ex, at(ref, LEDGER_PATH) or {}, ref or "working tree")
    return best


def export_generated(generated_at: str) -> tuple[dict | None, dict, str]:
    """The export with this generation time, from any commit in history."""
    for sha in (git("log", "--all", "--format=%H", "-n", "400", "--", EXPORT_PATH) or "").split():
        ex = at(sha, EXPORT_PATH)
        if ex and ex.get("generated_at") == generated_at:
            return ex, at(sha, LEDGER_PATH) or {}, sha[:10]
    ex = at("", EXPORT_PATH)
    if ex and ex.get("generated_at") == generated_at:
        return ex, at("", LEDGER_PATH) or {}, "working tree"
    return None, {}, ""


# ─── the Sheet side ─────────────────────────────────────────────────────
def col_letter(i: int) -> str:
    s = ""
    i += 1
    while i:
        i, r = divmod(i - 1, 26)
        s = chr(65 + r) + s
    return s


def col_index(letter: str) -> int:
    n = 0
    for ch in letter:
        n = n * 26 + ord(ch) - 64
    return n - 1


def a1(block: str, row0: int, nrows: int) -> str:
    sheet, c0, ncols, _ = BLOCKS[block]
    first = col_index(c0)
    return (f"'{sheet}'!{c0}{row0}:{col_letter(first + ncols - 1)}{row0 + nrows - 1}")


def parse_fingerprint(text: str) -> dict | None:
    m = FP_RE.search(text or "")
    if not m:
        return None
    n = [int(x) for x in m.groups()[:10]]
    fp = {k: (n[2 * i], n[2 * i + 1]) for i, k in enumerate(FP_KEYS)}
    fp["last"] = m.group(11)
    return fp


def blank(v) -> bool:
    return v is None or v == ""


def cell_for_existing(block: str, i: int, new, old, delta: bool) -> object:
    """The value to write into column i of a row that is already on the
    Sheet; None = leave the cell as it is.

    delta: `old` is what the last sync wrote there, so only a change in
    the broker record is written, a blank included (the import took its
    own value back). Otherwise nothing is known about the cell, and only
    a value the import has is written: a blank never clears it."""
    operator, always = KEYED[block]
    if i in operator:
        return None
    if delta:
        return None if old == new else ("" if blank(new) else new)
    if i in always:
        return "" if blank(new) else new
    return None if blank(new) else new


def chunks(block: str, row0: int, rows: list) -> list:
    per = max(1, MAX_CELLS // BLOCKS[block][2])
    return [{"block": block, "range": a1(block, row0 + k, len(rows[k:k + per])),
             "values": rows[k:k + per]} for k in range(0, len(rows), per)]


def runs(placed: list) -> list:
    """[(sheet row, values)] -> [(first row, [values...])] of consecutive rows."""
    out = []
    for r, v in sorted(placed, key=lambda x: x[0]):
        if out and out[-1][0] + len(out[-1][1]) == r:
            out[-1][1].append(v)
        else:
            out.append((r, [v]))
    return out


def ids_from(values: list | None) -> list:
    """get_values 'values' of a Trade ID column -> [(sheet row, id)]."""
    out = []
    for k, row in enumerate(values or []):
        v = str(row[0]).strip() if row else ""
        if v:
            out.append((FIRST_ROW + k, v))
    return out


# ─── planning ───────────────────────────────────────────────────────────
def plan_keyed(block: str, new_rows: list, old_rows: list | None, sheet_ids: list,
               problems: list) -> tuple[list, int, int, str]:
    """Writes for a keyed block, and the block's (all, imported) row counts
    and last id after them. sheet_ids: [(row, id)] as the Sheet has them."""
    new_by_id = {r[0]: r for r in new_rows}
    old_by_id = {r[0]: r for r in old_rows} if old_rows is not None else {}
    seen, placed = {}, []
    for row, tid in sheet_ids:
        if tid in seen:
            problems.append(f"{BLOCKS[block][0]}: Trade ID {tid} is on rows {seen[tid]} and {row}")
        seen[tid] = row
    for tid, row in seen.items():
        if tid.startswith("AP-") and tid not in new_by_id:
            problems.append(f"{BLOCKS[block][0]} row {row}: {tid} is not in the Alpaca record "
                            "any more; the import will not delete it, check it by hand")
    for tid, row in seen.items():
        if tid in new_by_id:
            new = new_by_id[tid]
            old = old_by_id.get(tid)
            vals = [cell_for_existing(block, i, new[i], old[i] if old else None,
                                      old is not None) for i in range(len(new))]
            if any(v is not None for v in vals):
                placed.append((row, vals))
    end = max((r for r, _ in sheet_ids), default=FIRST_ROW - 1)
    added = [r for r in new_rows if r[0] not in seen]
    for k, r in enumerate(added):
        placed.append((end + 1 + k, ["" if blank(v) else v for v in r]))
    cap = BLOCKS[block][3]
    if end + len(added) > FIRST_ROW - 1 + cap:
        problems.append(f"{BLOCKS[block][0]}: {end + len(added) - FIRST_ROW + 1} rows needed, "
                        f"the formulas cover {cap}; extend them first")
    writes = []
    for r0, vals in runs(placed):
        writes += chunks(block, r0, vals)
    n_all = len(sheet_ids) + len(added)
    n_ap = sum(1 for _, t in sheet_ids if t.startswith("AP-")) + len(added)
    last = added[-1][0] if added else (sheet_ids[-1][1] if sheet_ids else "-")
    return writes, n_all, n_ap, last


def plan_positional(block: str, new_rows: list, old_rows: list | None, sheet_count: int,
                    problems: list) -> list:
    """Rewrite an import-owned block from the first row that differs;
    blank out rows the import no longer has."""
    ncols, cap = BLOCKS[block][2], BLOCKS[block][3]
    if len(new_rows) > cap:
        problems.append(f"{BLOCKS[block][0]} {block}: {len(new_rows)} rows, room for {cap}")
    if old_rows is None:
        start = 0
    else:
        start = next((k for k in range(min(len(old_rows), len(new_rows)))
                      if old_rows[k] != new_rows[k]), min(len(old_rows), len(new_rows)))
    rows = [["" if blank(v) else v for v in r] for r in new_rows[start:]]
    rows += [[""] * ncols for _ in range(max(0, sheet_count - len(new_rows)))]
    return chunks(block, FIRST_ROW + start, rows) if rows else []


def expectations(new: dict, fp_after: dict) -> dict:
    """What the Sheet must show once the writes are in."""
    s, cash = new["summary"], new["cash"]
    start = Decimal(str(new["settings"]["start_balance"]))

    def total(kind=None):
        return sum((Decimal(str(c[2])) for c in cash if kind is None or c[1] == kind), Decimal(0))

    exp = {"fingerprint": fp_after, "validation": {
        "Dashboard: completed trades": s["closed"],
        "Dashboard: realized P&L (all trades)": s["realized_net"],
        "Dashboard: unrealized P&L": s["unrealized"],
        "Dashboard: current equity (deposits/withdrawals in)":
            float(start + Decimal(str(s["realized_net"])) + total()),
        "Dashboard: total deposits": float(total("Deposit")),
        "Dashboard: total withdrawals": float(total("Withdrawal")),
        "Dashboard: total trading fees": s["fees_allocated"]}}
    if any(fp_after[k][0] != fp_after[k][1] for k in ("trades", "executions", "cash")):
        exp["validation"] = {}           # the operator's own rows move the totals
        exp["note"] = "operator rows present: money totals not predicted, only the fingerprint"
    return exp


def marker_value(generated_at: str) -> str:
    return f"export {generated_at} | rows v{jr.ROWS_VERSION}"


def matches(fp: dict, rows: dict) -> bool:
    """Does the Sheet hold exactly these import rows and nothing else?"""
    for k in ("trades", "executions", "compliance", "cash"):
        if tuple(fp[k]) != (len(rows[k]), len(rows[k])):
            return False
    last = rows["trades"][-1][0] if rows["trades"] else "-"
    return fp["statements"][0] == len(rows["statements"]) and fp["last"] == last


def make_plan(new_export: dict, new_ledger: dict, source: str, synced: str, fingerprint: str,
              ids: dict | None = None, full: bool = False) -> dict:
    new = jr.build_rows(new_export, new_ledger)
    gen = new_export.get("generated_at")
    m, v = ISO_RE.search(synced or ""), VERSION_RE.search(synced or "")
    base_gen = m.group(0) if m else None
    same_code = bool(v) and int(v.group(1)) == jr.ROWS_VERSION
    fp = parse_fingerprint(fingerprint)
    plan = {"export": {"generated_at": gen, "source": source}, "baseline": None,
            "marker": {"range": MARKER_CELL, "value": marker_value(gen)},
            "summary": new["summary"], "problems": [], "writes": []}
    s = new["summary"]
    if s.get("export_errors"):
        plan["problems"].append(f"the export reported errors: {s['export_errors']}")
    if s.get("broker_equity_now") is not None and \
            abs(s["broker_equity_now"] - s["expected_equity_now"]) > 0.01:
        plan["problems"].append(
            f"journal math gives {s['expected_equity_now']} but the broker shows "
            f"{s['broker_equity_now']}: something is missing from the export")
    if fp is None:
        plan["mode"] = "blocked"
        plan["problems"].append(f"could not read the fingerprint in {FINGERPRINT_CELL}: {fingerprint!r}")
        return plan

    # The baseline is the last synced export rebuilt by this same code, so
    # a change in the rows' code (ROWS_VERSION) forces a full pass.
    old = None
    if base_gen and same_code and not full:
        bex, bled, where = export_generated(base_gen)
        if bex is not None:
            old = jr.build_rows(bex, bled)
            plan["baseline"] = {"generated_at": base_gen, "source": where}
    delta = old is not None and matches(fp, old)
    if delta and base_gen == gen:
        plan["mode"] = "none"
        return plan
    if delta:
        sheet_ids = {b: [(FIRST_ROW + k, r[0]) for k, r in enumerate(old[b])]
                     for b in ("trades", "compliance")}
    else:
        if ids is None:
            plan["mode"] = "need_ids"
            plan["read"] = {"trades": f"'{BLOCKS['trades'][0]}'!A5:A1004",
                            "compliance": f"'{BLOCKS['compliance'][0]}'!A5:A1004"}
            plan["why"] = ("no marker in " + MARKER_CELL if not base_gen else
                           "the rows' code changed since the last sync" if not same_code else
                           "the last synced export is not in git history" if old is None else
                           "the Sheet's rows differ from what the last sync wrote")
            return plan
        sheet_ids = {b: ids_from(ids.get(b)) for b in ("trades", "compliance")}
        old = None                        # place by id; write every imported value
        for b in ("executions", "cash"):
            if fp[b][0] != fp[b][1]:
                plan["problems"].append(
                    f"{BLOCKS[b][0]} holds {fp[b][0] - fp[b][1]} row(s) the import did not "
                    "write; the import rewrites that block, so move those rows first")

    fp_after = {}
    for b in ("trades", "compliance"):
        w, n_all, n_ap, last = plan_keyed(b, new[b], old[b] if old else None,
                                          sheet_ids[b], plan["problems"])
        plan["writes"] += w
        fp_after[b] = [n_all, n_ap]
        if b == "trades":
            fp_after["last"] = last
    for b in ("executions", "cash", "statements"):
        plan["writes"] += plan_positional(b, new[b], old[b] if old else None,
                                          fp[b][0], plan["problems"])
        fp_after[b] = [len(new[b]), len(new[b])]
    if old is None or old["settings"] != new["settings"]:
        plan["writes"].append({"block": "settings", "range": f"'{SETTINGS}'!B6:B7",
                               "values": [[new["settings"]["start_balance"]],
                                          [new["settings"]["start_date"]]]})
    plan["mode"] = "blocked" if plan["problems"] else ("delta" if delta else "full")
    if plan["problems"]:
        plan["writes"] = []
    plan["expect"] = expectations(new, fp_after)
    plan["cells"] = sum(sum(1 for row in w["values"] for v in row if v is not None)
                        for w in plan["writes"])
    return plan


# ─── verification ───────────────────────────────────────────────────────
def to_number(v) -> float | None:
    if isinstance(v, (int, float)):
        return float(v)
    t = str(v or "").strip().replace(",", "").replace("$", "")
    neg = t.startswith("(") and t.endswith(")")
    t = t.strip("()")
    pct = t.endswith("%")
    try:
        x = float(t.rstrip("%"))
    except ValueError:
        return None
    x = x / 100 if pct else x
    return -x if neg else x


def verify(plan: dict, fingerprint: str, validation: list) -> list:
    """Problems found after the writes; [] = PASS."""
    bad = []
    exp = plan.get("expect") or {}
    fp = parse_fingerprint(fingerprint)
    want = exp.get("fingerprint") or {}
    if fp is None:
        return [f"fingerprint unreadable: {fingerprint!r}"]
    for k in FP_KEYS:
        if k in want and list(fp[k]) != list(want[k]):
            bad.append(f"{k}: Sheet has {fp[k][0]} rows ({fp[k][1]} imported/reconciled), "
                       f"expected {want[k][0]} ({want[k][1]})")
    if fp["statements"][1] != fp["statements"][0]:
        bad.append(f"only {fp['statements'][1]} of {fp['statements'][0]} broker statements "
                   "reconcile with the journal")
    if want.get("last") and fp["last"] != want["last"]:
        bad.append(f"last Master Trade Log id is {fp['last']}, expected {want['last']}")
    got = {}
    for row in validation or []:
        if row and len(row) > 1:
            got[str(row[0]).strip()] = row[1]
    for label, value in (exp.get("validation") or {}).items():
        if label not in got:
            bad.append(f"'{label}' not in the validation rows read ({VALIDATION_RANGE})")
            continue
        x = to_number(got[label])
        if x is None or abs(x - float(value)) > 0.011:
            bad.append(f"{label}: Sheet shows {got[label]}, the Alpaca record gives {value}")
    return bad


# ─── command line ───────────────────────────────────────────────────────
def main(argv: list) -> int:
    ap = argparse.ArgumentParser(prog="python -m paper.journal_sync")
    sub = ap.add_subparsers(dest="cmd", required=True)
    n = sub.add_parser("newest")
    n.add_argument("--after", default="")
    p = sub.add_parser("plan")
    p.add_argument("--synced", default="")
    p.add_argument("--fingerprint", required=True)
    p.add_argument("--ids")
    p.add_argument("--full", action="store_true")
    v = sub.add_parser("verify")
    v.add_argument("--plan", required=True)
    v.add_argument("--fingerprint", required=True)
    v.add_argument("--validation", required=True)
    a = ap.parse_args(argv[1:])

    if a.cmd == "newest":
        ex, _, src = newest_export()
        gen = (ex or {}).get("generated_at") or ""
        print(json.dumps({"generated_at": gen, "source": src}))
        return 0 if ex and (not a.after or gen > a.after) else 1
    if a.cmd == "plan":
        ex, led, src = newest_export()
        if ex is None:
            print(json.dumps({"mode": "blocked", "problems": ["no journal_export.json found"]}))
            return 1
        ids = None
        if a.ids:
            with open(a.ids) as fh:
                ids = json.load(fh)
        out = make_plan(ex, led, src, a.synced, a.fingerprint, ids, a.full)
        json.dump(out, sys.stdout, indent=1)
        sys.stdout.write("\n")
        return 1 if out["mode"] == "blocked" else 0
    with open(a.plan) as fh:
        plan = json.load(fh)
    with open(a.validation) as fh:
        validation = json.load(fh)
    if isinstance(validation, dict):
        validation = validation.get("values") or []
    bad = verify(plan, a.fingerprint, validation)
    print("PASS" if not bad else "FAIL\n" + "\n".join(f"- {b}" for b in bad))
    return 0 if not bad else 1


if __name__ == "__main__":
    sys.exit(main(sys.argv))
