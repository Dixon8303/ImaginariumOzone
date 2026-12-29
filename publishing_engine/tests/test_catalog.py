import json
import re
from pathlib import Path

from publishing_engine import catalog, roles

PKG = Path(__file__).resolve().parents[1]


def _ready(con):
    return {r["property"]: r for r in catalog.readiness(con)}


def test_only_documented_published_books_are_marketable(con):
    r = _ready(con)
    assert r["feelings_messengers"]["ready"]
    for pid in ("for_her", "path_to_greatness", "young_owners",
                "backlist_unverified"):
        assert not r[pid]["ready"]
    assert catalog.publishable(con) == ["feelings_messengers"]


def test_history_property_waits_for_its_claim_ledger(con, claims):
    assert claims == {"added": 3, "refused": 1}  # the unsourced row is refused
    r = _ready(con)["black_genius_files"]
    assert r["ready"] and r["verified_claims"] == 2


def test_history_property_is_not_ready_with_an_empty_ledger(con):
    r = _ready(con)["black_genius_files"]
    assert not r["ready"]
    assert any("claim ledger" in m for m in r["missing"])


def test_unverified_titles_are_never_marked_published(con):
    rows = con.execute("SELECT id, status, verified FROM titles WHERE "
                       "property_id='backlist_unverified'").fetchall()
    assert rows and all(not r["verified"] for r in rows)


def test_a_dead_link_takes_a_property_out(con):
    con.execute("UPDATE destinations SET last_status=404 WHERE "
                "property_id='feelings_messengers'")
    assert not _ready(con)["feelings_messengers"]["ready"]
    con.execute("UPDATE destinations SET last_status=403 WHERE "
                "property_id='feelings_messengers'")  # a bot wall is not dead
    assert _ready(con)["feelings_messengers"]["ready"]


def test_every_job_kind_has_exactly_one_owner():
    from publishing_engine import orchestrator
    owned = [k for r in roles.all_roles() for k in r["owns"]]
    assert len(roles.all_roles()) == 11
    assert sorted(owned) == sorted(orchestrator.HANDLERS)


def test_the_package_holds_no_account_identifier_or_key():
    """The repository is public. Account ids, addresses and keys stay out."""
    bad = re.compile(r"blogId\s*[=:]\s*\d{5,}|userId\s*[=:]\s*\d{5,}|"
                     r"@gmail\.com|sk-[A-Za-z0-9]{20,}|X-Mc-Auth\s*[:=]\s*\w{12,}")
    for f in PKG.rglob("*"):
        if f.is_file() and f.suffix in (".py", ".json", ".md", ".sh", ".plist",
                                        ".example", ".csv", ".txt"):
            assert not bad.search(f.read_text(encoding="utf-8", errors="ignore")), f


def test_seed_catalog_is_valid_json_with_sourced_status():
    data = json.loads((PKG / "seed" / "catalog.json").read_text())
    for p in data["properties"]:
        for t in p.get("titles", []):
            if t.get("status") == "published" and t.get("verified"):
                assert t.get("status_evidence"), t["id"]


def test_a_blank_setting_means_the_default(monkeypatch):
    from publishing_engine import config
    monkeypatch.setenv("EAT_LLM_BASE_URL", "http://127.0.0.1:9999/v1")
    monkeypatch.setenv("EAT_INSPECTOR_BASE_URL", "")
    monkeypatch.setenv("EAT_ENGINE_PUBLISH_MODE", "")
    assert config.inspector_llm()["base_url"] == "http://127.0.0.1:9999/v1"
    assert config.publish_mode() == "dry_run"
