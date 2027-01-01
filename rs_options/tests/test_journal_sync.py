"""paper.journal_sync: plan the writes that keep the journal Sheet in step
with the Alpaca export, without touching what the operator typed."""
from __future__ import annotations

import re

import pytest

from paper import journal_rows as jr
from paper import journal_sync as js
from tests.test_journal_export import LEDGER, export, fill

BLOCKS = ("trades", "compliance", "executions", "cash", "statements")


# ─── a fake Sheet that applies plans the way update_values does ─────────
def empty_sheet():
    return {b: [] for b in BLOCKS}


def apply(sheet: dict, plan: dict) -> dict:
    for w in plan["writes"]:
        if w["block"] == "settings":
            sheet["settings"] = w["values"]
            continue
        r0 = int(re.search(r"!([A-Z]+)(\d+):", w["range"]).group(2)) - js.FIRST_ROW
        ncols = js.BLOCKS[w["block"]][2]
        rows = sheet[w["block"]]
        for k, vals in enumerate(w["values"]):
            assert len(vals) == ncols
            while len(rows) <= r0 + k:
                rows.append([""] * ncols)
            for i, v in enumerate(vals):
                if v is not None:                      # null = leave the cell as it is
                    rows[r0 + k][i] = v
        while rows and all(v == "" for v in rows[-1]):
            rows.pop()
    return sheet


def fingerprint(sheet: dict) -> str:
    def ids(b):
        return [r[0] for r in sheet[b] if r and r[0] != ""]
    t, x, c = ids("trades"), ids("executions"), ids("compliance")
    cash = [r for r in sheet["cash"] if r[0] != ""]
    st = [r for r in sheet["statements"] if r[0] != ""]
    ap = lambda v: sum(1 for i in v if str(i).startswith("AP-"))  # noqa: E731
    return (f"MTL {len(t)}/{ap(t)}; TE {len(x)}/{ap(x)}; SC {len(c)}/{ap(c)}; "
            f"CASH {len(cash)}/{sum(1 for r in cash if r[3] == jr.ACCOUNT)}; "
            f"STMT {len(st)}/{len(st)}; LAST {t[-1] if t else '-'}")


def ids_of(sheet: dict) -> dict:
    return {b: [[r[0]] for r in sheet[b]] for b in ("trades", "compliance")}


def blanked(rows: list) -> list:
    return [["" if v is None else v for v in r] for r in rows]


def sync(sheet, ex, synced="", baseline=None, monkeypatch=None, ledger=LEDGER):
    """One run as the scheduled session does it: plan, read ids if asked, apply."""
    if monkeypatch is not None:
        monkeypatch.setattr(js, "export_generated",
                            lambda gen: (baseline, LEDGER, "test") if baseline and
                            baseline["generated_at"] == gen else (None, {}, ""))
    plan = js.make_plan(ex, ledger, "test", synced, fingerprint(sheet))
    if plan["mode"] == "need_ids":
        plan = js.make_plan(ex, ledger, "test", synced, fingerprint(sheet), ids_of(sheet))
    if plan["mode"] in ("full", "delta"):
        apply(sheet, plan)
    return plan


@pytest.fixture
def first(monkeypatch):
    sheet = empty_sheet()
    ex = export()
    plan = sync(sheet, ex, monkeypatch=monkeypatch)
    return sheet, ex, plan


# ─── first sync ─────────────────────────────────────────────────────────
def test_first_sync_writes_every_row(first):
    sheet, ex, plan = first
    assert plan["mode"] == "full"
    new = jr.build_rows(ex, LEDGER)
    for b in BLOCKS:
        assert sheet[b] == blanked(new[b]), b
    assert sheet["settings"] == [[new["settings"]["start_balance"]], [new["settings"]["start_date"]]]
    assert js.parse_fingerprint(fingerprint(sheet))["trades"] == tuple(plan["expect"]["fingerprint"]["trades"])
    assert plan["marker"]["value"] == f"export {ex['generated_at']} | rows v{jr.ROWS_VERSION}"


def test_no_marker_asks_for_the_id_columns():
    plan = js.make_plan(export(), LEDGER, "test", "", fingerprint(empty_sheet()))
    assert plan["mode"] == "need_ids" and set(plan["read"]) == {"trades", "compliance"}


def test_same_export_again_changes_nothing(first, monkeypatch):
    sheet, ex, plan = first
    again = sync(sheet, ex, plan["marker"]["value"], baseline=ex, monkeypatch=monkeypatch)
    assert again["mode"] == "none" and again["writes"] == []


# ─── later syncs ────────────────────────────────────────────────────────
def later_export():
    """The open option is sold and a new stock trade opens."""
    f = export()["fills"] + [
        fill(9, "NVDA260918C00220000", "sell", 2, 7.00, "2026-09-15T15:00:00Z", "o5"),
        fill(10, "KO", "buy", 10, 70.00, "2026-12-29T14:31:00Z", "o6")]
    return export(generated_at="2026-12-29T22:30:00+00:00", fills=f,
                  positions=[{"symbol": "KO", "qty": "10", "current_price": "71.00"}])


def test_delta_keeps_what_the_operator_typed(first, monkeypatch):
    sheet, ex, plan = first
    t = {r[0]: r for r in sheet["trades"]}
    opt = t["AP-20260910-NVDA260918C00220000"]
    opt[7] = "Momentum call"                       # operator renames the setup
    opt[10] = 4.00                                 # and types a stop the broker never had
    opt[16] = "My rationale"
    sc = {r[0]: r for r in sheet["compliance"]}
    sc["AP-20260910-NVDA260918C00220000"][1] = "Yes"   # answers a rule

    new_ex = later_export()
    plan2 = sync(sheet, new_ex, plan["marker"]["value"], baseline=ex, monkeypatch=monkeypatch)
    assert plan2["mode"] == "delta"
    t = {r[0]: r for r in sheet["trades"]}
    opt = t["AP-20260910-NVDA260918C00220000"]
    assert (opt[7], opt[10], opt[16]) == ("Momentum call", 4.00, "My rationale")
    assert opt[13] == ""                           # closed: the import clears its mark price
    assert {r[0]: r for r in sheet["compliance"]}["AP-20260910-NVDA260918C00220000"][1] == "Yes"
    assert sheet["trades"][-1][0] == "AP-20261229-KO" and sheet["trades"][-1][13] == 71.0
    new = jr.build_rows(new_ex, LEDGER)
    assert sheet["executions"] == blanked(new["executions"])
    # untouched cells are sent as null: on rows already there a delta
    # writes only what the broker record changed (mark, exit reason, ...)
    old_rows = len(jr.build_rows(ex, LEDGER)["trades"])
    on_old = [v for w in plan2["writes"] if w["block"] == "trades"
              for k, row in enumerate(w["values"])
              if int(re.search(r"(\d+):", w["range"]).group(1)) + k - js.FIRST_ROW < old_rows
              for v in row if v is not None]
    assert 0 < len(on_old) <= 6
    assert js.verify(plan2, fingerprint(sheet), validation(new)) == []


def test_a_corrected_import_value_stands_until_the_broker_changes_it(first, monkeypatch):
    sheet, ex, plan = first
    bac = next(r for r in sheet["trades"] if r[0] == "AP-20260902-BAC")
    bac[11] = 67.0                                  # operator corrects the target
    sync(sheet, later_export(), plan["marker"]["value"], baseline=ex, monkeypatch=monkeypatch)
    assert next(r for r in sheet["trades"] if r[0] == "AP-20260902-BAC")[11] == 67.0


def test_operator_row_forces_a_full_pass_that_leaves_it_alone(first, monkeypatch):
    sheet, ex, plan = first
    mine = ["M-1", "MY-IRA", "Stock", "AAPL"] + [""] * 18
    sheet["trades"].append(list(mine))
    sheet["compliance"].append(["M-1"] + [""] * 26)
    plan2 = sync(sheet, later_export(), plan["marker"]["value"], baseline=ex, monkeypatch=monkeypatch)
    assert plan2["mode"] == "full"
    assert [r[0] for r in sheet["trades"]][-2:] == ["M-1", "AP-20261229-KO"]
    assert sheet["trades"][-2] == mine
    assert plan2["expect"]["validation"] == {}      # totals include the operator's own trade


def test_vanished_import_row_blocks_the_sync(first):
    sheet, ex, plan = first
    sheet["trades"].append(["AP-20260101-ZZZ"] + [""] * 21)
    plan2 = js.make_plan(later_export(), LEDGER, "test", "", fingerprint(sheet), ids_of(sheet))
    assert plan2["mode"] == "blocked" and plan2["writes"] == []
    assert any("AP-20260101-ZZZ" in p for p in plan2["problems"])


def test_new_rows_code_version_forces_a_full_pass(first, monkeypatch):
    sheet, ex, plan = first
    old_marker = plan["marker"]["value"].replace(f"v{jr.ROWS_VERSION}", "v1")
    monkeypatch.setattr(js, "export_generated", lambda gen: (ex, LEDGER, "test"))
    plan2 = js.make_plan(ex, LEDGER, "test", old_marker, fingerprint(sheet))
    assert plan2["mode"] == "need_ids" and "code changed" in plan2["why"]


def test_shorter_block_blanks_its_tail(first, monkeypatch):
    sheet, ex, plan = first
    fewer = export(generated_at="2026-12-29T22:30:00+00:00", cash=[])
    sync(sheet, fewer, plan["marker"]["value"], baseline=ex, monkeypatch=monkeypatch)
    assert sheet["cash"] == []


def test_broker_mismatch_blocks():
    ph = {"timestamp": [1788148800], "equity": [100000], "base_value": 1e5}   # 2026-08-31
    plan = js.make_plan(export(account={"equity": "1.00"}, portfolio_history=ph), LEDGER,
                        "test", "", fingerprint(empty_sheet()), {})
    assert plan["mode"] == "blocked" and any("broker shows" in p for p in plan["problems"])


def test_writes_stay_under_the_cell_cap():
    many = [fill(100 + i, "KO", "buy" if i % 2 == 0 else "sell", 1, 70, f"2026-10-{1 + i // 40:02d}T14:{i % 40:02d}:00Z", f"x{i}")
            for i in range(200)]
    plan = js.make_plan(export(fills=many, positions=[]), {}, "test", "", fingerprint(empty_sheet()), {})
    assert all(sum(len(r) for r in w["values"]) <= js.MAX_CELLS for w in plan["writes"])


# ─── verification ───────────────────────────────────────────────────────
def validation(new: dict) -> list:
    n = {k: [len(new[k])] * 2 for k in BLOCKS}
    exp = js.expectations(new, n)["validation"]
    return [[k, f"{v}"] for k, v in exp.items()]


def test_verify_catches_a_wrong_total(first):
    sheet, ex, plan = first
    new = jr.build_rows(ex, LEDGER)
    good = validation(new)
    assert js.verify(plan, fingerprint(sheet), good) == []
    bad = [[k, "1,234.00"] if k == "Dashboard: realized P&L (all trades)" else [k, v] for k, v in good]
    assert any("realized" in b for b in js.verify(plan, fingerprint(sheet), bad))
    short = fingerprint(sheet).replace("STMT 1/1", "STMT 1/0")
    if "STMT 1/1" in fingerprint(sheet):
        assert any("reconcile" in b for b in js.verify(plan, short, good))


def test_sheet_number_formats_are_read():
    assert js.to_number("$1,234.50") == 1234.5
    assert js.to_number("($9,084.61)") == -9084.61
    assert js.to_number("-9.08%") == pytest.approx(-0.0908)
    assert js.to_number("n/a") is None
