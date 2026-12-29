import json

from publishing_engine import catalog, config, intelligence, llm


def _drop(items):
    f = config.path("trend_intelligence/inbox") / "t.json"
    f.write_text(json.dumps(items), encoding="utf-8")


def test_a_trend_without_source_or_date_is_refused(con):
    _drop([
        {"topic": "Gentle parenting debate", "source": "TikTok Creative Center",
         "observed_at": "2026-12-28", "tier": 1},
        {"topic": "No source given", "observed_at": "2026-12-28"},
        {"topic": "No date given", "source": "somewhere"},
        {"topic": "Bad date", "source": "x", "observed_at": "last week"},
    ])
    assert intelligence.ingest_trends(con) == {"added": 1, "refused": 3}


def test_a_trend_with_no_honest_link_to_the_book_is_closed(con, monkeypatch):
    _drop([{"topic": "A dance challenge", "source": "TikTok",
            "observed_at": "2026-12-28", "tier": 1}])
    intelligence.ingest_trends(con)
    intelligence.match_trends(con, catalog.publishable(con))
    oid = con.execute("SELECT id FROM opportunities WHERE kind='trend'"
                      ).fetchone()["id"]

    def fake(system, user, cfg=None, task="", **kw):
        out = {f: 5 for f in config.RELEVANCE_FACTORS}
        out["book_relevance"] = 1
        return out, False
    monkeypatch.setattr(llm, "complete_json", fake)
    assert intelligence.score_opportunity(con, oid)["state"] == "rejected"


def test_history_ideas_come_from_the_ledger(con, claims):
    intelligence.seed_evergreen(con, ["black_genius_files"])
    rows = con.execute("SELECT kind, topic FROM opportunities WHERE "
                       "property_id='black_genius_files'").fetchall()
    assert len(rows) == 2 and {r["kind"] for r in rows} == {"claim"}
    assert all("patent" in r["topic"] for r in rows)


def test_a_history_subject_with_no_claim_is_closed_without_a_model_call(
        con, claims, monkeypatch):
    def boom(*a, **k):
        raise AssertionError("the model must not be asked")
    monkeypatch.setattr(llm, "complete_json", boom)
    con.execute("INSERT INTO opportunities (created_at, kind, property_id, "
                "topic) VALUES ('2026-12-28T00:00:00Z','trend',"
                "'black_genius_files','A viral cooking sound')")
    oid = con.execute("SELECT MAX(id) i FROM opportunities").fetchone()["i"]
    assert intelligence.score_opportunity(con, oid)["state"] == "rejected"


def test_comments_are_stored_as_text_only(con):
    n = intelligence.ingest_comments(con, [
        {"text": "Where can I get this?", "author": "@someone", "user_id": 9}],
        property_id="feelings_messengers")
    assert n == 1
    row = dict(con.execute("SELECT * FROM comments").fetchone())
    assert "someone" not in json.dumps(row)
