"""Timing facets are derived from the latest quality report, never the title or first response."""

from pathlib import Path

import pytest

from fdg import voice_quality
from fdg.main import create_app
from tests.support import client_for, fresh_app
from tests.test_voice_contract import body, ok, path
from tests.test_voice_cycles import call, project
from tests.test_voice_qa_demo import QA
from tests.test_voice_quality import edit, save, speech

EMPTY = {
    "all": 0,
    "risk": 0,
    "late": 0,
    "silence": 0,
    "overlap": 0,
    "unanswered": 0,
    "unlabeled": 0,
}


@pytest.fixture
def setup():
    app = fresh_app()
    try:
        yield app, client_for(app)
    finally:
        app.state.tmpdir.cleanup()


def counts(client, doc):
    data = ok(client.get(path(doc)))
    assert data["quality_counts"]["all"] == data["report"]["total"]
    return data["quality_counts"]


def page(client, doc, scope="all", **filters):
    return ok(client.get(path(doc) + "/calls", params={"scope": scope, **filters}))


def test_qa_facets_match_all_visible_calls_across_pages_without_replaying_audio_or_segments(
    setup, monkeypatch
):
    app, client = setup
    doc = ok(client.post(QA, json={}))
    expected = {
        "all": [8, 7, 6, 5, 4, 3, 2, 1],
        "risk": [8, 7, 6, 5, 4],
        "late": [8, 7, 5],
        "silence": [7],
        "overlap": [6],
        "unanswered": [4],
        "unlabeled": [8, 6, 4, 2],
    }

    def unexpected(*_):
        pytest.fail(
            "Indexed list and overview queries must not replay the conversation"
        )

    monkeypatch.setattr(voice_quality, "timing", unexpected)
    assert counts(client, doc) == {key: len(nums) for key, nums in expected.items()}
    for key, nums in expected.items():
        listing = page(client, doc, key, limit=2)
        assert listing["total"] == len(nums)
        items = listing["items"] + page(client, doc, key, offset=2)["items"]
        assert [row["external_id"] for row in items] == [
            f"DEMO-QA-{n:02}" for n in nums
        ]
        for n, row in zip(nums, items):
            assert row["issues"] == [
                s
                for s in ("late", "silence", "overlap", "unanswered")
                if n in expected[s]
            ]
            assert "timing_flags" not in row
    assert page(client, doc, "late", q="多轮追问")["items"][0]["signal"] == "ok"
    assert page(client, doc, "late", tag="模拟复核")["total"] == 2
    assert page(client, doc, "late", intent="退费退款")["total"] == 1
    assert client.get(path(doc) + "/calls?scope=made-up").status_code == 422
    assert (
        client_for(app, "fde", "hl").get(path(doc) + "/calls?scope=silence").status_code
        == 404
    )
    assert (
        client_for(app, "expert1").get(path(doc) + "/calls?scope=late").status_code
        == 403
    )


def test_repeated_issues_count_once_and_revisions_change_review_but_never_original_contract(
    setup,
):
    _, client = setup
    doc = project(client)
    assert counts(client, doc) == EMPTY
    raw = call(
        client,
        doc,
        "multiple",
        title="正常接通",
        duration_ms=9000,
        segments=[
            speech(0, 500, "查询进度"),
            speech(3600, 4000, "正在核实", "agent"),
            speech(4100, 4500, "发货了吗"),
            speech(7600, 8100, "还没", "agent"),
            speech(8200, 8400, "请再查一下"),
        ],
    )
    before = ok(client.get(path(doc)))["report"]
    assert counts(client, doc) == dict(
        EMPTY, all=1, risk=1, late=1, silence=1, unanswered=1, unlabeled=1
    )
    item = page(client, doc, "late")["items"][0]
    assert item["risks"] == 5 and item["issues"] == ["late", "silence", "unanswered"]
    review = edit(client, raw)
    review["segments"][1]["start_ms"] = 2000
    review["segments"][3]["start_ms"] = 6000
    save(client, raw, review)
    assert counts(client, doc) == dict(EMPTY, all=1, risk=1, unanswered=1)
    assert (
        page(client, doc, "late")["total"] == page(client, doc, "silence")["total"] == 0
    )
    assert page(client, doc, "unanswered")["items"][0]["issues"] == ["unanswered"]
    review = edit(client, raw)
    review["segments"].append(dict(speech(8500, 8800, "好的", "agent"), turn=3))
    save(client, raw, review)
    assert counts(client, doc) == dict(EMPTY, all=1)
    assert page(client, doc)["items"][0]["issues"] == []
    assert ok(client.get(path(doc)))["report"] == before


def test_interruption_allowance_version_isolation_and_hidden_families(setup):
    app, client = setup
    doc = project(client, interruption_limit=1)
    segments = [speech(0, 650, "您好"), speech(500, 1400, "您好", "agent")]
    allowed = call(client, doc, "allowed", segments=segments, duration_ms=1500)
    extra = call(
        client,
        doc,
        "extra",
        segments=segments
        + [speech(1500, 2100, "请问"), speech(2000, 2250, "请讲", "agent")],
        duration_ms=2300,
    )
    assert counts(client, doc) == dict(EMPTY, all=2, risk=1, overlap=1, unlabeled=2)
    assert page(client, doc, "overlap")["items"][0]["id"] == extra["id"]
    other = ok(
        client.post(
            path(doc).rsplit("/", 1)[0],
            json=body(previous=1, operation="strict-new-revision"),
        )
    )
    call(client, other, "strict", segments=segments, duration_ms=1500)
    assert counts(client, other) == dict(EMPTY, all=1, risk=1, overlap=1, unlabeled=1)
    assert counts(client, doc)["overlap"] == 1
    with app.state.connect(write=True) as db:
        db.execute(
            """UPDATE samples SET meta=json_set(meta, '$.family','private-cohort','$.holdout',id=?)
                      WHERE tenant='jc' AND id IN (?,?)""",
            (allowed["sample_id"], allowed["sample_id"], extra["sample_id"]),
        )
    assert counts(client, doc) == EMPTY
    assert page(client, doc, "overlap") == {"items": [], "total": 0}
    assert counts(client, other)["overlap"] == 1


def test_pre_facets_database_backfilled_once_using_current_label_segments(
    setup, monkeypatch
):
    app, client = setup
    doc = ok(client.post(QA, json={}))
    latest = page(client, doc, "all")["items"][0]
    review = edit(client, latest)
    review["segments"][3]["start_ms"] = 8200
    save(client, latest, review)
    # The original second turn was late. Its latest transcript now has overlap only.
    with app.state.connect(write=True) as db:
        db.execute("ALTER TABLE voice_index DROP COLUMN timing_flags")

    # An interrupted upgrade must never publish a column full of default zeros.
    def fail(*_):
        raise RuntimeError("interrupted replay")

    with monkeypatch.context() as patch, app.state.connect() as db:
        patch.setattr(voice_quality, "timing", fail)
        with pytest.raises(RuntimeError, match="interrupted replay"):
            voice_quality.init(db)
        assert "timing_flags" not in {
            row[1] for row in db.execute("PRAGMA table_info(voice_index)")
        }
    file = Path(app.state.tmpdir.name) / "test.sqlite3"
    restarted = client_for(create_app(file, testing=True))
    assert counts(restarted, doc) == {
        "all": 8,
        "risk": 5,
        "late": 2,
        "silence": 1,
        "overlap": 2,
        "unanswered": 1,
        "unlabeled": 3,
    }
    assert page(restarted, doc, "overlap")["items"][0]["issues"] == ["overlap"]
    assert page(restarted, doc, "silence")["items"][0]["issues"] == ["late", "silence"]
    assert page(restarted, doc, "unanswered")["total"] == 1

    def unexpected(*_):
        pytest.fail("A completed migration should not be rerun")

    monkeypatch.setattr(voice_quality, "timing", unexpected)
    again = client_for(create_app(file, testing=True))
    assert counts(again, doc) == counts(restarted, doc)
