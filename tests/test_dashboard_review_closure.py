"""The tenant's review volume and an FDE's actual follow-up queue are different."""

import pytest

from tests.support import client_for, fresh_app
from tests.test_review_partition import hold_out_family
from tests.test_reviews import ROOT, ok, publish, submit_all


def add_manager(db):
    db.execute("""INSERT INTO users SELECT 'second-fde','second-fde','合成负责人乙',password_hash,1
                  FROM users WHERE id='fde'""")
    db.execute("INSERT INTO memberships VALUES('jc','second-fde','fde')")


@pytest.fixture
def desk():
    app = fresh_app()
    try:
        with app.state.connect(write=True) as db:
            add_manager(db)
        with client_for(app) as a, client_for(app, "second-fde") as b:
            yield app, a, b
    finally:
        app.state.tmpdir.cleanup()


def work(c):
    board = ok(c.get("/api/dashboard"))
    queue = ok(c.get(ROOT + "/campaigns"))["items"]
    mine = board["review_work"]
    assert mine["pending"] == sum(
        p["count"]
        for card in queue
        for p in card["packets"]
        if p["status"] in ("invited", "started")
    ), "本人待收必须能逐笔下钻"
    assert mine["submitted"] == sum(card["received"] for card in queue)
    return mine


def test_dashboard_keeps_tenant_review_volume_separate_from_creator_actions(desk):
    app, a, b = desk
    mixed = publish(a, samples=["MC-01", "MC-02"])
    assert mixed["required"] == 3 and len(mixed["packets"]) == 2
    assert work(b)["pending"] == 0
    assert work(a)["pending"] == 3
    second = publish(b, samples=["LC-07"])
    assert work(a)["focus"] == mixed["id"] and work(b)["focus"] == second["id"]
    totals = ok(a.get("/api/dashboard"))["portfolio"]
    assert next(t for t in totals if t["id"] == "jc")["pending"] == 5
    with client_for(app, tenant="hl") as other:
        assert work(other)["pending"] == 0
        assert work(other)["focus"] is None
    submit_all(app, second)
    assert work(b)["submitted"] == 2 and work(b)["pending"] == 0
    assert work(a)["submitted"] == 0
    hold_out_family(app, "MC-02")
    assert work(a)["focus"] is None and work(a)["pending"] == 0
    assert work(b)["submitted"] == 2


def test_dashboard_keeps_actionable_gap_after_revisions_and_ignores_closed_work(desk):
    app, a, b = desk
    mixed = publish(a, samples=["MC-01", "MC-02"])
    closed = publish(a, samples=["LC-07"])
    ok(
        a.post(
            ROOT + "/campaigns/" + closed["id"] + "/actions", json={"action": "revoke"}
        )
    )
    assert work(a).get("focus") == mixed["id"]
    assert work(a)["shortfall"] == 0
    with app.state.connect(write=True) as db:
        db.execute(
            "UPDATE samples SET revision=revision+1 WHERE id='MC-02' AND tenant='jc'"
        )
    assert (work(a)["pending"], work(a)["shortfall"]) == (1, 2)
    with app.state.connect(write=True) as db:
        db.execute(
            "UPDATE samples SET revision=revision+1 WHERE id='MC-01' AND tenant='jc'"
        )
    assert work(a)["pending"] == 0 and work(a)["shortfall"] == 3
    assert work(a)["focus"] == mixed["id"]
    assert work(b)["shortfall"] == 0
    with app.state.connect(write=True) as db:
        db.execute(
            "UPDATE rev_campaigns SET expires_at='2020-01-01T00:00:00+00:00' WHERE id=?",
            (mixed["id"],),
        )
    assert work(a)["shortfall"] == 0 and work(a)["focus"] is None


def test_dashboard_counts_reassigned_slots_once_and_follows_nearest_deadline(desk):
    app, a, b = desk
    first = publish(a, hours=12)
    later = publish(a, samples=["LC-07"], hours=96)
    path = ROOT + "/campaigns/" + first["id"] + "/actions"
    packet = first["packets"][0]["id"]
    assert work(a)["pending"] == 4 and work(a)["focus"] == first["id"]
    ok(a.post(path, json=dict(action="revoke", packet=packet)))
    assert work(a)["pending"] == 3 and work(a)["shortfall"] == 1
    ok(a.post(path, json=dict(action="reassign", packet=packet, expert="expert3")))
    assert work(a)["pending"] == 4 and work(a)["shortfall"] == 0
    assert (
        a.post(
            path, json=dict(action="reassign", packet=packet, expert="expert4")
        ).status_code
        == 409
    )
    assert work(a)["pending"] == 4
    ok(a.post(path, json=dict(action="revoke")))
    assert work(a)["focus"] == later["id"] and work(a)["shortfall"] == 0
    submit_all(app, later, disagreement=True)
    assert work(a)["pending"] == 0 and work(a)["focus"] == later["id"]
    assert work(a)["missing_evidence"] == 1 and work(b)["missing_evidence"] == 0
    assert work(a)["conflicts"] == 0
    # A complete source with two different answers is a dispute instead of an evidence gap.
    replacement = publish(a, experts=["expert4", "expert5"])
    submit_all(app, replacement, disagreement=True)
    assert work(a)["pending"] == 0 and work(a)["focus"] == replacement["id"]
    assert work(a)["conflicts"] == 1 and work(b)["conflicts"] == 0


def test_reissue_closes_only_the_explicitly_replaced_unanswered_campaign(desk):
    from tests.test_reviews import plan

    app, a, b = desk
    original = publish(a)
    target = original["id"]
    path = ROOT + "/campaigns/" + target + "/actions"
    payload = plan(reissue_for=target)
    with app.state.connect(write=True) as db:
        db.execute(
            "UPDATE samples SET revision=revision+1 WHERE id='MC-01' AND tenant='jc'"
        )
    for packet in original["packets"]:
        assert a.post(ROOT + "/preview", json=payload).status_code == 409
        ok(a.post(path, json=dict(action="revoke", packet=packet["id"])))
    assert work(a)["shortfall"] == 2 and work(a)["focus"] == target
    assert b.post(ROOT + "/preview", json=payload).status_code == 404
    for changes in (
        {"kind": "rating"},
        {"samples": ["MC-02"]},
        {"evidence_for": original["items"][0]["id"]},
    ):
        assert a.post(ROOT + "/preview", json=payload | changes).status_code == 409
    preview = ok(a.post(ROOT + "/preview", json=payload))
    assert preview["items"][0]["revision"] == 2
    assert work(a)["shortfall"] == 2
    with app.state.connect(write=True) as db:
        db.execute(
            "UPDATE samples SET revision=revision+1 WHERE id='MC-01' AND tenant='jc'"
        )
    assert (
        a.post(
            ROOT + "/campaigns",
            json=dict(payload, digest=preview["digest"], operation="stale-reissue"),
        ).status_code
        == 409
    )
    assert work(a)["shortfall"] == 2 and work(a)["campaigns"] == 1
    new = publish(a, reissue_for=target)
    assert work(a)["shortfall"] == 0 and work(a)["pending"] == 2
    assert work(a)["focus"] == new["id"]
    old = next(x for x in ok(a.get(ROOT + "/campaigns"))["items"] if x["id"] == target)
    assert old["revoked_at"] and old["reissued_to"] == new["id"]
    assert old["received"] == 0 and old["required"] == 2
    ok(a.post(ROOT + "/campaigns/" + new["id"] + "/actions", json={"action": "revoke"}))
    assert a.post(ROOT + "/preview", json=payload).status_code == 409
    assert work(a)["focus"] is None and work(a)["campaigns"] == 2
    with app.state.connect() as db:
        assert (
            db.execute(
                "SELECT count(*) FROM events WHERE action='reviews.reissue' AND resource=?",
                (target,),
            ).fetchone()[0]
            == 1
        )


def test_dashboard_distributions_cover_all_visible_rows_and_score_boundaries(desk):
    app, fde, other = desk
    points = [
        (0, 1),
        (49.9, 2),
        (50, 3),
        (79.9, 4),
        (80, 6),
        (100, 7),
        (None, 0),
        (None, None),
    ]
    with app.state.connect(write=True) as db:
        db.executemany(
            """INSERT INTO samples
               SELECT tenant, ?, title, ?, ?, uncertainty, tags, chat, outputs, trace,
                      json_set(meta,'$.family',?), revision, created_at
               FROM samples WHERE tenant='jc' AND id='MC-01'""",
            [
                (f"bucket-{n}", turns, score, f"family-{n}")
                for n, (score, turns) in enumerate(points)
            ],
        )
    board = ok(fde.get("/api/dashboard"))
    assert len(board["samples"]) == 6
    by_tenant = {item["id"]: item for item in board["portfolio"]}
    jc, hl = by_tenant["jc"], by_tenant["hl"]
    assert jc["samples"] == 12 and jc["ready"] == 5
    assert jc["distributions"] == {
        "priority": [2, 3, 5, 2],
        "turns": [1, 3, 4, 2, 2],
    }
    assert hl["distributions"] == {"priority": [0, 0, 1, 0], "turns": [0, 0, 1, 0, 0]}
    for row in by_tenant.values():
        for counts in row["distributions"].values():
            assert sum(counts) == row["samples"]
        assert row["distributions"]["priority"][2] == row["ready"]
    assert ok(other.get("/api/dashboard"))["portfolio"] == [jc]
    summary = ok(
        fde.post(
            "/api/agent/invoke",
            json={"tool": "summary.read", "operation_id": "summary-buckets"},
        )
    )
    assert summary["samples"] == 12
    assert "distributions" not in summary and "cases_total" not in summary


def test_dashboard_index_upgrade_preserves_visibility_and_rechecks_access(desk):
    from fdg.core import init_base
    from fdg.workbench import stats

    app, _, _ = desk
    hold_out_family(app, "MC-01")
    with app.state.connect(write=True) as db:
        db.execute("DROP INDEX sample_dashboard")

        def counts(tenant):
            return stats(db, tenant, {}, with_distributions=True)

        before = {tenant: counts(tenant) for tenant in ("jc", "hl")}
        assert before["jc"]["samples"] == 3 and before["jc"]["known"] > 0
        init_base(db)
        init_base(db)
        assert "sample_dashboard" in {
            r[1] for r in db.execute("PRAGMA index_list(samples)")
        }
        assert {tenant: counts(tenant) for tenant in before} == before
        db.execute("UPDATE tenants SET mode='io' WHERE id='jc'")
        assert counts("jc") == dict(before["jc"], known=0)
        assert counts("hl") == before["hl"]


def _observe_dashboard_scans(monkeypatch, on_scan):
    import sqlite3

    connect = sqlite3.connect

    def traced(*args, **kwargs):
        db = connect(*args, **kwargs)
        db.set_trace_callback(
            lambda sql: on_scan(sql) if " as priority_bins" in sql.lower() else None
        )
        return db

    monkeypatch.setattr(sqlite3, "connect", traced)


def test_sample_version_upgrade_is_repeatable_without_optional_modules(tmp_path):
    from fdg import core, workbench

    with core.connect(tmp_path / "base.sqlite3", write=True) as db:
        core.init_base(db)
        db.execute("INSERT INTO tenants VALUES('jc','演示','full','通用','2026-01-01')")
        workbench.init(db)
        query = "SELECT stamp FROM dashboard_sample_versions WHERE tenant='jc'"
        before = db.execute(query).fetchone()[0]
        workbench.init(db)
        assert db.execute(query).fetchone()[0] == before
        db.execute("INSERT INTO samples(tenant,id) VALUES('jc','new')")
        assert db.execute(query).fetchone()[0] != before


def test_evaluation_totals_match_individual_visibility_after_upgrade(desk):
    from fdg import core, workbench

    app, _, _ = desk
    previous = f"""SELECT count(*) FROM evaluations WHERE tenant=:tenant
        AND {workbench.VISIBLE_EVALUATION} AND {core.VISIBLE_RESOURCE}"""

    def counts():
        with app.state.connect() as db:
            result = []
            for tenant in ("jc", "hl"):
                params = {"tenant": tenant}
                old = db.execute(previous, params).fetchone()[0]
                assert (
                    db.execute(workbench.EVALUATION_COUNT, params).fetchone()[0] == old
                )
                result.append(old)
            return result

    with app.state.connect(write=True) as db:
        db.execute("DROP INDEX eval_scope")
        db.executemany(
            """INSERT INTO evaluations(id,tenant,sample_id,report)
               VALUES(?,?,?,json_object('mode',?))""",
            [
                (f"{tenant}-{sid}-{i}", tenant, sid, mode)
                for tenant in ("jc", "hl")
                for sid in ("MC-01", "orphan")
                for i, mode in enumerate(("full", "io", "full", "io", None))
            ],
        )
        original = db.execute("SELECT * FROM evaluations ORDER BY id").fetchall()
        core.init_base(db)
        core.init_base(db)
        assert (
            db.execute("SELECT * FROM evaluations ORDER BY id").fetchall() == original
        )
        assert "eval_scope" in {
            r[1] for r in db.execute("PRAGMA index_list(evaluations)")
        }
    assert counts() == [5, 2]
    with app.state.connect(write=True) as db:
        db.execute("UPDATE tenants SET mode='io' WHERE id='jc'")
    assert counts() == [2, 2]
    with app.state.connect(write=True) as db:
        db.execute("UPDATE evaluations SET report='{}' WHERE id='jc-MC-01-1'")
    assert counts() == [1, 2]
    hold_out_family(app, "MC-01")
    assert counts() == [0, 2]
    # A damaged legacy report must neither block the index build nor become
    # visible to an IO-only workspace. The old json_extract would fail here.
    with app.state.connect(write=True) as db:
        db.execute("DROP INDEX eval_scope")
        db.execute("UPDATE evaluations SET report='{' WHERE id='hl-MC-01-1'")
        core.init_base(db)
        assert (
            db.execute(workbench.EVALUATION_COUNT, {"tenant": "hl"}).fetchone()[0] == 1
        )
        assert db.execute("PRAGMA integrity_check").fetchone()[0] == "ok"


def test_dashboard_reuses_only_sample_counts_within_one_app(tmp_path, monkeypatch):
    from fdg.main import create_app

    scans = []
    _observe_dashboard_scans(monkeypatch, scans.append)
    path = tmp_path / "shared.sqlite3"
    app = create_app(path, testing=True, workers=False)
    peer = create_app(path, testing=True, workers=False)

    def portfolio(client):
        return {r["id"]: r for r in ok(client.get("/api/dashboard"))["portfolio"]}

    with client_for(app) as fde, client_for(peer) as other:
        before = portfolio(fde)
        assert len(scans) == len(before) == 2
        assert portfolio(other) == before
        assert len(scans) == 4
        scans.clear()
        ok(
            other.post(
                "/api/samples/MC-01/evaluate",
                json={"gold_version": 1, "sample_revision": 1},
            )
        )
        after = portfolio(fde)
        assert after["jc"]["evaluations"] == before["jc"]["evaluations"] + 1
        assert not scans
        hold_out_family(peer, "MC-01")
        scoped = portfolio(fde)
        assert scoped["jc"]["samples"] == before["jc"]["samples"] - 1
        assert scoped["jc"]["evaluations"] == 0
        assert scoped["hl"] == before["hl"]
        assert len(scans) == 1
        with peer.state.connect(write=True) as db:
            db.execute("UPDATE tenants SET mode='io' WHERE id='jc'")
        assert scoped["jc"]["known"] > 0
        assert portfolio(fde)["jc"]["known"] == 0
        with peer.state.connect(write=True) as db:
            db.execute("UPDATE tenants SET mode='full' WHERE id='jc'")
        assert portfolio(fde) == scoped
        with peer.state.connect(write=True) as db:
            db.execute("DELETE FROM memberships WHERE tenant='hl' AND user_id='fde'")
        assert portfolio(fde) == {"jc": scoped["jc"]}


def test_dashboard_late_reader_cannot_publish_under_a_newer_version(
    tmp_path, monkeypatch
):
    from fdg.main import create_app

    writers = []

    def commit_during_scan(_):
        # The reader already saw its tenant list and holds a WAL read snapshot.
        if writers:
            writers.pop().commit()

    _observe_dashboard_scans(monkeypatch, commit_during_scan)
    app = create_app(tmp_path / "snapshot.sqlite3", testing=True, workers=False)
    with client_for(app) as fde:

        def current():
            rows = ok(fde.get("/api/dashboard"))["portfolio"]
            return next(row for row in rows if row["id"] == "jc")

        with app.state.connect(write=True) as db:
            db.execute("UPDATE samples SET score=0 WHERE tenant='jc'")
            writers.append(db)
            assert current()["ready"] == 3
            assert not db.in_transaction
        assert current()["ready"] == 0
        with app.state.connect(write=True) as db:
            db.execute("UPDATE samples SET score=100 WHERE tenant='jc'")
            db.rollback()
        assert current()["ready"] == 0


def test_dashboard_tracks_both_sides_of_moves_into_a_new_tenant(desk):
    app, _, fde = desk
    with app.state.connect(write=True) as db:
        db.execute(
            "INSERT INTO tenants VALUES('new','新租户','full','通用','2026-01-01')"
        )
        db.execute("INSERT INTO memberships VALUES('new','second-fde','fde')")

    def counts():
        rows = ok(fde.get("/api/dashboard"))["portfolio"]
        return {row["id"]: row["samples"] for row in rows}

    assert counts() == {"jc": 4, "new": 0}
    with app.state.connect(write=True) as db:
        db.execute("UPDATE samples SET tenant='new' WHERE tenant='jc' AND id='MC-02'")
    assert counts() == {"jc": 3, "new": 1}
    with app.state.connect(write=True) as db:
        db.execute("DELETE FROM samples WHERE tenant='new'")
    assert counts() == {"jc": 3, "new": 0}


def test_dashboard_distributions_follow_holdout_scope_and_case_denominator(desk):
    app, fde, _ = desk
    with app.state.connect(write=True) as db:
        db.executemany(
            """INSERT INTO cases (tenant,id,sample_id,state,title,version,created_at,updated_at)
               VALUES (?,?,?,?,'合成问题',1,'2026-01-01','2026-01-01')""",
            [
                ("jc", "one", "MC-01", "open"),
                ("jc", "two", "MC-01", "closed"),
                ("jc", "three", "LC-07", "closed"),
                ("hl", "one", "MC-01", "open"),
            ],
        )

    def portfolio():
        return {item["id"]: item for item in ok(fde.get("/api/dashboard"))["portfolio"]}

    before = portfolio()
    assert (before["jc"]["cases_total"], before["jc"]["open"]) == (3, 1)
    assert (before["hl"]["cases_total"], before["hl"]["open"]) == (1, 1)
    hold_out_family(app, "MC-01")
    after = portfolio()
    assert after["hl"] == before["hl"]
    jc = after["jc"]
    assert (jc["cases_total"], jc["open"]) == (1, 0)
    assert jc["distributions"] == {"priority": [0, 1, 2, 0], "turns": [0, 1, 1, 1, 0]}
    with app.state.connect(write=True) as db:
        db.execute(
            "UPDATE samples SET meta=json_set(meta,'$.holdout',1) WHERE tenant='hl'"
        )
    empty = portfolio()["hl"]
    assert empty["samples"] == empty["cases_total"] == empty["open"] == 0
    assert empty["distributions"] == {"priority": [0] * 4, "turns": [0] * 5}


def test_sample_groups_reconcile_sources_months_revisions_and_authority(desk):
    app, fde, _ = desk
    with app.state.connect(write=True) as db:
        db.executemany(
            """INSERT INTO samples
               SELECT tenant, ?, title, turns, score, uncertainty, tags, chat, outputs, trace,
                      json_patch(json_set(meta,'$.family',?),?), ?, ?
               FROM samples WHERE tenant='jc' AND id='MC-01'""",
            [
                (
                    "call",
                    "voice-a",
                    '{"voice_call_id":"c","status":"UNKNOWN"}',
                    9,
                    "2024-02-01T01:00:00Z",
                ),
                (
                    "csv",
                    "import-a",
                    '{"snapshot_id":"x","target_id":"missing"}',
                    2,
                    "2024-02-01T01:00:00+08:00",
                ),
                ("hidden", "import-a", '{"holdout":1}', 2, "2023-12-01"),
                ("old", "old-a", '{"snapshot_id":"y"}', 3, "no-date"),
                (
                    "io",
                    "io-a",
                    '{"source_mode":"io","target_id":"t"}',
                    3,
                    "2024-02-01T01:00:00+08:00",
                ),
            ],
        )
    board = ok(fde.get("/api/dashboard"))
    current = next(row for row in board["portfolio"] if row["id"] == "jc")
    assert len(board["samples"]) == 6 and current["samples"] == 7
    for dimension, key, ids in [
        ("origin", "voice", {"call"}),
        ("origin", "import", {"old", "io"}),
        ("month", "2024-01", {"io"}),
        ("month", "unknown", {"old"}),
        ("revision", "3", {"io", "old"}),
    ]:
        groups = ok(
            fde.get("/api/dashboard/sample-groups", params={"dimension": dimension})
        )
        assert {
            k: sum(row[k] for row in groups) for k in ("samples", "ready", "known")
        } == {k: current[k] for k in ("samples", "ready", "known")}
        group = next(row for row in groups if row["bucket"] == key)
        assert group["samples"] == len(ids) and group["known"] == 0
        params = {"dimension": dimension, "bucket": key, "include_total": True}
        assert {s["id"] for s in ok(fde.get("/api/samples", params=params))} == ids
        assert ok(fde.get("/api/samples", params={**params, "filter": "known"})) == []
        page = fde.get(
            "/api/samples", params={**params, "limit": 1, "offset": len(ids) - 1}
        )
        assert len(ok(page)) == 1 and int(page.headers["X-Total-Count"]) == len(ids)
    assert len(ok(fde.get("/api/samples?filter=known"))) == current["known"] == 3
    hold_out_family(app, "MC-01")
    assert len(ok(fde.get("/api/samples?filter=known"))) == 2
    with client_for(app, tenant="hl") as other:
        assert ok(other.get("/api/samples?dimension=origin&bucket=voice")) == []
        assert ok(other.get("/api/samples?filter=known")) == []
        with app.state.connect(write=True) as db:
            db.execute(
                "UPDATE samples SET meta=json_set(meta,'$.holdout',1) WHERE tenant='hl'"
            )
        assert ok(other.get("/api/dashboard/sample-groups?dimension=origin")) == []


@pytest.mark.parametrize(
    "query",
    [
        "dimension=month",
        "bucket=local",
        "dimension=other&bucket=local",
        "dimension=origin&bucket=",
        "dimension=revision&bucket=01",
    ],
)
def test_incomplete_sample_drill_never_falls_back_to_all(desk, query):
    _, fde, _ = desk
    assert fde.get("/api/samples?" + query).status_code == 422


def test_imported_group_and_detail_follow_target_restriction_and_recovery(desk):
    from tests.test_sample_access_closure import bind

    app, fde, _ = desk
    with app.state.connect(write=True) as db:
        bind(db)
    url = "/api/dashboard/sample-groups?dimension=origin"
    with client_for(app, "expert1") as expert:
        assert expert.get(url).status_code == 403
    for mode, known in [("full", 1), ("io", 0), ("full", 1)]:
        with app.state.connect(write=True) as db:
            db.execute(
                "UPDATE targets SET mode=? WHERE tenant='jc' AND id='booking'", (mode,)
            )
        group = next(row for row in ok(fde.get(url)) if row["bucket"] == "import")
        assert group == {"bucket": "import", "samples": 1, "known": known, "ready": 1}
        path = "/api/samples?dimension=origin&bucket=import&filter="
        for key, size in (("known", known), ("missing", 1 - known)):
            detail = ok(fde.get(path + key))
            assert [row["id"] for row in detail] == ["MC-01"] * size
            if mode == "io":
                assert "TRACE-REASON" not in str(detail)


def test_voice_contract_cohorts_reconcile_projects_versions_and_holdouts(desk):
    from tests.test_voice_calls import payload

    app, fde, _ = desk
    api = "/api/voice/projects"
    original = ok(fde.post(api + "/demo", json={}))
    qa = ok(fde.post(api + "/demo/qa", json={}))
    # Emulate a pre-existing v2 with a renamed project, leaving the original calls on v1.
    with app.state.connect(write=True) as db:
        db.execute(
            """INSERT INTO voice_contracts
               SELECT tenant,project_id,2,'新版热线',contract_no,created_at,
                      json_set(payload,'$.name','新版热线','$.version',2),
                      actor,'test-archive-v2',fingerprint FROM voice_contracts
               WHERE tenant='jc' AND project_id=? AND version=1""",
            (original["project_id"],),
        )
    followup = ok(
        fde.post("/api/voice/calls", json=payload({**original, "version": 2}))
    )
    url = "/api/dashboard/sample-groups?dimension=contract"
    a, b = original["project_id"], qa["project_id"]
    keys = {f"{a}:1": 6, f"{b}:1": 8, f"{a}:2": 1, "nonvoice": 4}

    def groups(client):
        data = ok(client.get(url))
        assert len(data) == len({item["bucket"] for item in data})
        return {item["bucket"]: item for item in data}

    by_key = groups(fde)
    assert {k: row["samples"] for k, row in by_key.items()} == keys
    assert by_key[f"{a}:1"]["project_name"] == original["name"]
    assert by_key[f"{a}:2"]["project_name"] == "新版热线"
    assert by_key[f"{b}:1"]["contract_no"] == qa["contract_no"]
    assert sum(row["known"] for row in by_key.values()) == 3
    for key, count in keys.items():
        params = {"dimension": "contract", "bucket": key, "include_total": True}
        page = fde.get(
            "/api/samples", params={**params, "offset": count - 1, "limit": 1}
        )
        assert int(page.headers["X-Total-Count"]) == count and len(ok(page)) == 1
        if key == "nonvoice":
            continue
        project, version = key.split(":")
        overview = ok(fde.get(f"{api}/{project}/contracts/{version}"))
        assert overview["report"]["total"] == count
        assert ok(fde.get("/api/samples", params={**params, "filter": "known"})) == []
        records = ok(fde.get("/api/samples", params={**params, "filter": "missing"}))
        assert len(records) == count and by_key[key]["ready"] == count
        assert all(
            (x["meta"]["voice_project_id"], x["meta"]["voice_contract_version"])
            == (project, int(version))
            for x in records
        )
    with client_for(app, tenant="hl") as other:
        assert set(groups(other)) == {"nonvoice"}
        assert (
            ok(
                other.get(
                    "/api/samples", params={"dimension": "contract", "bucket": f"{a}:1"}
                )
            )
            == []
        )
    with client_for(app, "expert1") as expert:
        assert expert.get(url).status_code == 403
    sid = followup["sample_id"]
    detail = ok(fde.get("/api/samples/" + sid))["sample"]
    assert detail["meta"]["voice_contract_version"] == 2
    hold_out_family(app, sid)
    assert f"{a}:2" not in groups(fde)
    assert (
        ok(
            fde.get(
                "/api/samples", params={"dimension": "contract", "bucket": f"{a}:2"}
            )
        )
        == []
    )
    assert fde.get("/api/samples/" + sid).status_code == 404
    assert fde.get("/api/voice/calls/" + followup["id"]).status_code == 404


@pytest.mark.parametrize(
    "change",
    ["missing", "wrong_project", "wrong_version", "wrong_call", "missing_contract"],
)
def test_voice_binding_never_opens_an_unverified_contract(desk, change):
    from tests.test_voice_calls import payload, project

    app, fde, _ = desk
    contract = project(fde)
    call = ok(fde.post("/api/voice/calls", json=payload(contract)))
    sid = call["sample_id"]
    with app.state.connect(write=True) as db:
        if change == "missing_contract":
            db.execute(
                "DELETE FROM voice_contracts WHERE tenant='jc' AND project_id=?",
                (contract["project_id"],),
            )
        else:
            updates = {
                "missing": "json_remove(meta,'$.voice_contract_version')",
                "wrong_project": "json_set(meta,'$.voice_project_id','vp_other')",
                "wrong_version": "json_set(meta,'$.voice_contract_version',2)",
                "wrong_call": "json_set(meta,'$.voice_call_id','call_other')",
            }
            db.execute(
                f"UPDATE samples SET meta={updates[change]} WHERE tenant='jc' AND id=?",
                (sid,),
            )
    item = ok(fde.get("/api/samples/" + sid))["sample"]
    assert item["meta"].get("voice_contract_version") is None
    assert item["meta"].get("voice_project_id") is None
    assert item["meta"].get("voice_call_id") is None
    assert item["meta"]["voice_binding_missing"] is True
    groups = ok(fde.get("/api/dashboard/sample-groups?dimension=contract"))
    missing = next(row for row in groups if row["bucket"] == "unknown")
    assert missing == dict(
        bucket="unknown",
        samples=7 if change == "missing_contract" else 1,
        ready=7 if change == "missing_contract" else 1,
        known=0,
    )
    assert sid in {
        x["id"] for x in ok(fde.get("/api/samples?dimension=contract&bucket=unknown"))
    }
    for key in (
        "1",
        contract["project_id"] + ":01",
        contract["project_id"] + ":2147483648",
    ):
        assert (
            fde.get(
                "/api/samples", params={"dimension": "contract", "bucket": key}
            ).status_code
            == 422
        )


@pytest.mark.parametrize("problem", ["absent_reply", "revision", "drift"])
def test_imported_reply_evidence_keeps_dashboard_group_and_detail_in_sync(
    desk, problem
):
    from tests.test_capabilities import PENDING, TIME, commit, request_body, sample

    app, fde, _ = desk
    before = {s["id"] for s in ok(fde.get("/api/samples?filter=known"))}
    assert len(before) == 3
    valid = commit(fde, request_body(sample("intact")))
    if problem == "absent_reply":
        bad = commit(
            fde,
            dict(
                request_body(
                    {
                        "id": "absent",
                        "title": "缺回复",
                        "chat": [{"role": "user", "turn": 1, "text": "预约"}],
                        "meta": {
                            "cutoff": 1,
                            "fields": ["回复"],
                            "question": "请核对",
                            "complete": True,
                            "replied_at": TIME,
                        },
                        "trace": {"events": [PENDING]},
                    }
                ),
                format="dialogue",
            ),
        )
    else:
        bad = commit(
            fde,
            request_body(
                sample(
                    "stale",
                    events=[dict(PENDING, source_event_id="EV", source_revision=1)],
                )
            ),
        )
        with app.state.connect(write=True) as db:
            field, value = (
                ("source_revision", "2")
                if problem == "revision"
                else ("request_id", "another")
            )
            assert (
                db.execute(
                    "UPDATE samples SET trace=json_set(trace,?,?) WHERE tenant='jc' AND id=?",
                    ("$.events[0]." + field, value, bad["first_sample"]),
                ).rowcount
                == 1
            )
    live = next(
        row for row in ok(fde.get("/api/dashboard"))["portfolio"] if row["id"] == "jc"
    )
    assert live["known"] == len(before) + 1
    assert {s["id"] for s in ok(fde.get("/api/samples?filter=known"))} == before | {
        valid["first_sample"]
    }
    group = next(
        row
        for row in ok(fde.get("/api/dashboard/sample-groups?dimension=origin"))
        if row["bucket"] == "import"
    )
    assert group["samples"] == 2 and group["known"] == 1
    pending = ok(fde.get("/api/samples?dimension=origin&bucket=import&filter=missing"))
    assert [x["id"] for x in pending] == [bad["first_sample"]]
    detail = ok(fde.get("/api/samples/" + bad["first_sample"]))["sample"]
    from fdg.quality import _comparison_sources

    with app.state.connect() as db:
        compared, _ = _comparison_sources(
            db,
            {"tenant": "jc", "mode": "full"},
            bad["first_sample"],
            valid["first_sample"],
        )
    assert compared[1]["meta"]["status"] == "PENDING"
    for record in [pending[0], detail, compared[0]]:
        assert record["meta"]["status"] == "UNKNOWN"
        assert not record["meta"]["eligible"]
    assert (
        ok(fde.get("/api/samples/" + valid["first_sample"]))["sample"]["meta"]["status"]
        == "PENDING"
    )


def test_dashboard_summary_rechecks_links_for_rows_with_local_metadata(desk):
    from tests.test_capabilities import commit, request_body, sample

    app, fde, _ = desk

    def known(tenant, client):
        headline = next(
            item
            for item in ok(client.get("/api/dashboard"))["portfolio"]
            if item["id"] == tenant
        )
        ids = {row["id"] for row in ok(client.get("/api/samples?filter=known"))}
        assert headline["known"] == len(ids)
        return ids

    before = known("jc", fde)
    imported = commit(fde, request_body(sample("live-source")))["first_sample"]
    assert known("jc", fde) == before | {imported}
    with app.state.connect(write=True) as db:
        # The persisted import link must still block the local path.
        db.execute(
            """UPDATE samples SET meta=json_object('status','PENDING')
               WHERE tenant='jc' AND id=?""",
            (imported,),
        )
        db.execute("UPDATE tenants SET mode='full' WHERE id='hl'")
        db.execute(
            """INSERT INTO samples
               SELECT 'hl',id,title,turns,score,uncertainty,tags,chat,outputs,trace,meta,revision,created_at
               FROM samples WHERE tenant='jc' AND id=?""",
            (imported,),
        )
        db.execute(
            """INSERT INTO samples
               SELECT tenant,'null-marker',title,turns,score,uncertainty,tags,chat,outputs,trace,
                      json_set(meta,'$.claim_source',NULL),revision,created_at
               FROM samples WHERE tenant='jc' AND id='MC-01'"""
        )
    assert known("jc", fde) == before
    with client_for(app, tenant="hl") as other:
        assert imported in known("hl", other)
    with app.state.connect(write=True) as db:
        db.execute("UPDATE tenants SET mode='io' WHERE id='jc'")
    assert known("jc", fde) == set()
    with app.state.connect(write=True) as db:
        db.execute("UPDATE tenants SET mode='full' WHERE id='jc'")
    assert known("jc", fde) == before


def target_groups(fde):
    groups = ok(fde.get("/api/dashboard/sample-groups?dimension=target"))
    headline = next(
        t for t in ok(fde.get("/api/dashboard"))["portfolio"] if t["id"] == "jc"
    )
    assert len(groups) == len({row["bucket"] for row in groups})
    for field in ("samples", "known", "ready"):
        assert sum(row[field] for row in groups) == headline[field]
    return {row["bucket"]: row for row in groups}


def target_detail(fde, bucket, kind="all"):
    response = fde.get(
        "/api/samples",
        params=dict(dimension="target", bucket=bucket, filter=kind, include_total=True),
    )
    data = ok(response)
    assert len(data) == int(response.headers["X-Total-Count"])
    return {row["id"] for row in data}


def test_dashboard_target_groups_bind_installation_not_name_or_business_number(desk):
    import re
    from tests.test_capabilities import commit, request_body, sample

    app, fde, _ = desk
    with app.state.connect(write=True) as db:
        db.execute(
            "UPDATE targets SET name='同名系统' WHERE tenant='jc' AND id IN ('booking','service')"
        )
        db.execute("UPDATE tenants SET mode='full' WHERE id='hl'")
        db.execute("""INSERT INTO targets SELECT 'hl',id,'异租户',kind,mode,config,created_at
                      FROM targets WHERE tenant='jc' AND id='booking'""")
    first = commit(fde, request_body(sample("EQ-42")))["first_sample"]
    second = commit(fde, request_body(sample("EQ-42"), target="service"))[
        "first_sample"
    ]
    groups = target_groups(fde)
    unknown = groups.pop("unknown")
    assert unknown["samples"] == 4 and "target_name" not in unknown
    assert len(groups) == 2
    for key, row in groups.items():
        assert re.fullmatch(r"t_[0-9a-f]{64}", key)
        assert set(row) == {"bucket", "samples", "known", "ready", "target_name"}
        assert row["target_name"] == "同名系统" and row["samples"] == 1
        assert target_detail(fde, key, "priority") == (
            target_detail(fde, key) if row["ready"] else set()
        )
    a, b = sorted(groups, key=lambda key: -groups[key]["known"])
    assert target_detail(fde, a, "known") == target_detail(fde, a) == {first}
    assert target_detail(fde, b, "missing") == target_detail(fde, b) == {second}
    assert not target_detail(fde, b, "known")
    with client_for(app, tenant="hl") as other:
        commit(other, request_body(sample("EQ-42")))
        assert not target_detail(other, a)
        assert any(
            row.get("target_name") == "异租户"
            for row in ok(other.get("/api/dashboard/sample-groups?dimension=target"))
        )
    with app.state.connect(write=True) as db:
        db.execute(
            "UPDATE targets SET name='新名称13812345678' WHERE tenant='jc' AND id='booking'"
        )
    assert target_groups(fde)[a]["target_name"] == "新名称[号码已隐藏]"
    hold_out_family(app, first)
    assert a not in target_groups(fde) and not target_detail(fde, a)
    assert target_detail(fde, b) == {second}


@pytest.mark.parametrize(
    "change",
    [
        "UPDATE targets SET mode='io' WHERE tenant='jc' AND id='booking'",
        "UPDATE targets SET created_at='2039-01-01' WHERE tenant='jc' AND id='booking'",
        "UPDATE cap_imports SET mapping='{' WHERE tenant='jc' AND target='booking'",
        """UPDATE cap_imports SET mapping=substr(mapping,1,length(mapping)-1)||',"target_digest":"bad"}' WHERE tenant='jc' AND target='booking'""",
        "UPDATE cap_links SET request_id='other' WHERE tenant='jc' AND request_id='EQ-42'",
        "UPDATE samples SET meta=json_set(meta,'$.target_instance_id','other') WHERE tenant='jc' AND meta ->> '$.request_id'='EQ-42'",
    ],
    ids=[
        "downgrade",
        "reinstall",
        "invalid-mapping",
        "duplicate-digest",
        "unlinked-request",
        "wrong-instance",
    ],
)
def test_target_drill_withdraws_only_unverified_installation_and_recovers(desk, change):
    from tests.test_capabilities import commit, request_body, sample

    app, fde, _ = desk
    sid = commit(fde, request_body(sample("EQ-42")))["first_sample"]
    commit(fde, request_body(sample("other-number"), target="service"))
    initial = target_groups(fde)
    key = next(k for k in initial if sid in target_detail(fde, k))
    assert key != "unknown"
    with app.state.connect(write=True) as db:
        target = db.execute(
            "SELECT mode,created_at FROM targets WHERE tenant='jc' AND id='booking'"
        ).fetchone()
        original = db.execute(
            "SELECT mapping FROM cap_imports WHERE tenant='jc' AND target='booking'"
        ).fetchone()[0]
        meta = db.execute(
            "SELECT meta FROM samples WHERE tenant='jc' AND id=?", (sid,)
        ).fetchone()[0]
        assert db.execute(change).rowcount == 1
    after = target_groups(fde)
    assert key not in after and not target_detail(fde, key)
    assert sid in target_detail(fde, "unknown", "missing")
    assert (
        len(after) == 2
        and after["unknown"]["samples"] == initial["unknown"]["samples"] + 1
    )
    assert all(initial[k] == v for k, v in after.items() if k != "unknown")
    with app.state.connect(write=True) as db:
        db.execute(
            "UPDATE targets SET mode=?,created_at=? WHERE tenant='jc' AND id='booking'",
            tuple(target),
        )
        db.execute(
            "UPDATE cap_imports SET mapping=? WHERE tenant='jc' AND target='booking'",
            (original,),
        )
        db.execute(
            "UPDATE cap_links SET request_id='EQ-42' WHERE tenant='jc' AND sample=?",
            (sid,),
        )
        db.execute("UPDATE samples SET meta=? WHERE tenant='jc' AND id=?", (meta, sid))
    assert target_groups(fde) == initial and target_detail(fde, key, "known") == {sid}


def test_system_group_never_degrades_into_an_unscoped_list(desk):
    app, fde, _ = desk
    url = "/api/dashboard/sample-groups?dimension=target"
    for bucket in ("booking", "t_" + "f" * 63, "t_" + "A" * 64, "t_" + "0" * 65):
        assert (
            fde.get("/api/samples?dimension=target&bucket=" + bucket).status_code == 422
        )
    assert not target_detail(fde, "t_" + "0" * 64)
    with client_for(app, tenant="hl") as io, client_for(app, "expert1") as expert:
        for c in (io, expert):
            assert c.get(url).status_code == 403
            assert (
                c.get("/api/samples?dimension=target&bucket=unknown").status_code == 403
            )


def environment_groups(c):
    groups = ok(c.get("/api/dashboard/sample-groups?dimension=environment"))
    totals = next(
        t for t in ok(c.get("/api/dashboard"))["portfolio"] if t["id"] == "jc"
    )
    assert len(groups) == len({g["bucket"] for g in groups})
    for field in ("samples", "known", "ready"):
        assert sum(g[field] for g in groups) == totals[field]
    for row in groups:
        if row["bucket"] == "unknown":
            assert "target_name" not in row and "environment" not in row
        else:
            import re

            assert re.fullmatch(r"e_[0-9a-f]{64}", row["bucket"])
            assert set(row) == {
                "bucket",
                "target_name",
                "environment",
                "samples",
                "known",
                "ready",
            }
        for kind, count in (
            ("all", row["samples"]),
            ("known", row["known"]),
            ("priority", row["ready"]),
            ("missing", row["samples"] - row["known"]),
        ):
            assert len(environment_samples(c, row["bucket"], kind)) == count
    return groups


def environment_samples(c, key, kind="all"):
    params = dict(dimension="environment", bucket=key, filter=kind, include_total=True)
    response = c.get("/api/samples", params=params)
    rows = ok(response)
    assert len(rows) == int(response.headers["X-Total-Count"])
    return {row["id"] for row in rows}


def test_environment_drill_partitions_identical_requests_and_keeps_missing_separate(
    desk,
):
    from tests.test_capabilities import (
        ROOT as cap_root,
        commit,
        request_body,
        sample,
        PENDING,
    )

    app, c, _ = desk
    with client_for(app, "admin") as admin:
        ident = ok(
            admin.post(
                cap_root + "/targets", json={"name": "二号中心", "kind": "business"}
            )
        )["id"]
    with app.state.connect(write=True) as db:
        db.execute(
            "UPDATE targets SET name='同名中心' WHERE tenant='jc' AND id IN ('booking',?)",
            (ident,),
        )

    def one(target, environment, status):
        event = dict(PENDING, source_event_id="E58", source_revision=1, status=status)
        record = sample("same-58", events=[event], environment=environment)
        return commit(c, request_body(record, target=target))["first_sample"]

    trial = one("booking", "test", "PENDING")
    live = one("booking", "production", "REJECTED")
    other = one(ident, "test", "CONFIRMED")
    empty = commit(c, request_body(sample("no-events", events=[], environment="qa")))[
        "first_sample"
    ]
    absent = commit(c, request_body(sample("legacy", events=[])))["first_sample"]
    io = commit(
        c, request_body(sample("same-58", environment="io-private"), target="service")
    )["first_sample"]
    groups = environment_groups(c)
    assert len(groups) == 6 and "io-private" not in str(groups)
    assert io in environment_samples(c, "unknown")
    indexed = {
        next(iter(environment_samples(c, row["bucket"]))): row
        for row in groups
        if row["bucket"] != "unknown"
    }
    assert set(indexed) == {trial, live, other, empty, absent}
    for sid, env, known in [
        (trial, "test", 1),
        (live, "production", 1),
        (other, "test", 1),
        (empty, "qa", 0),
        (absent, None, 0),
    ]:
        row = indexed[sid]
        assert (row["target_name"], row["environment"], row["known"]) == (
            "同名中心",
            env,
            known,
        )
        assert environment_samples(c, row["bucket"]) == {sid}
    key = indexed[live]["bucket"]
    assert ok(c.get("/api/samples/" + live))["sample"]["meta"]["status"] == "REJECTED"
    with app.state.connect(write=True) as db:
        db.execute("UPDATE targets SET mode='io' WHERE tenant='jc' AND id='booking'")
    assert not environment_samples(c, key)
    assert {live, trial, empty, absent, io} <= environment_samples(c, "unknown")
    assert [
        r["environment"] for r in environment_groups(c) if r["bucket"] != "unknown"
    ] == ["test"]
    with app.state.connect(write=True) as db:
        db.execute("UPDATE targets SET mode='full' WHERE tenant='jc' AND id='booking'")
    assert environment_samples(c, key) == {live}
    hold_out_family(app, live)
    assert environment_samples(c, key) == set() and environment_samples(
        c, indexed[trial]["bucket"]
    ) == {trial}


def test_environment_cohorts_require_model_scope_and_exact_keys(desk):
    app, c, _ = desk
    group = "/api/dashboard/sample-groups?dimension=environment"
    url = "/api/samples?dimension=environment&bucket="
    with client_for(app, tenant="hl") as io, client_for(app, "expert1") as expert:
        for client in (io, expert):
            assert client.get(group).status_code == 403
            assert client.get(url + "unknown").status_code == 403
    for key in ("production", "e_" + "0" * 63, "t_" + "0" * 64, "e_" + "A" * 64):
        assert c.get(url + key).status_code == 422
    assert ok(c.get(url + "e_" + "0" * 64)) == []
    assert len(environment_groups(c)) == 1


@pytest.mark.parametrize(
    "fault", ["invalid", "duplicate-environment", "different-environment"]
)
def test_environment_dispute_never_assigns_or_hides_a_sibling_sample(desk, fault):
    from tests.test_capabilities import commit, request_body, sample, PENDING
    import json

    app, c, _ = desk
    stable = commit(
        c, request_body(sample("EQ-58", environment="test", events=[PENDING]))
    )["first_sample"]
    live = commit(
        c,
        request_body(
            sample(
                "EQ-58",
                environment="production",
                events=[dict(PENDING, status="REJECTED")],
            )
        ),
    )["first_sample"]
    groups = environment_groups(c)
    key = next(
        row["bucket"] for row in groups if row.get("environment") == "production"
    )
    with app.state.connect(write=True) as db:
        raw = db.execute(
            "SELECT trace FROM samples WHERE tenant='jc' AND id=?", (live,)
        ).fetchone()[0]
        trace = json.loads(raw)
        assert trace["events"][0]["environment"] == "production"
        if fault == "invalid":
            broken = "{"
        elif fault == "duplicate-environment":
            broken = json.dumps(trace).replace(
                '"environment": "production"',
                '"environment": "test", "environment": "production"',
            )
            assert broken.count('"environment"') == 2
        else:
            trace["events"][0]["environment"] = "test"
            broken = json.dumps(trace)
        db.execute(
            "UPDATE samples SET trace=? WHERE tenant='jc' AND id=?", (broken, live)
        )
    assert not environment_samples(c, key)
    assert live in environment_samples(c, "unknown", "missing")
    assert [
        (r.get("environment"), r["known"])
        for r in environment_groups(c)
        if r["bucket"] != "unknown"
    ] == [("test", 1)]
    bad = ok(c.get("/api/samples/" + live))["sample"]
    assert bad["meta"]["status"] == "UNKNOWN" and "environment" not in bad["meta"]
    assert not bad["trace"] and "误报" not in bad["tags"]
    assert ok(c.get("/api/samples/" + stable))["sample"]["meta"]["status"] == "PENDING"
    with app.state.connect(write=True) as db:
        db.execute("UPDATE samples SET trace=? WHERE tenant='jc' AND id=?", (raw, live))
    assert environment_samples(c, key, "known") == {live}


def test_month_cohorts_keep_real_utc_boundaries_and_quarantine_bad_dates(desk):
    app, fde, _ = desk
    dates = {
        "late": ("2024-01-31T23:59:59.999999Z", "2024-01"),
        "east": ("2024-02-01T00:10:00+08:00", "2024-01"),
        "leap": ("2024-02-29", "2024-02"),
        "west": ("2024-02-29 23:05:00-03:00", "2024-03"),
        "local": ("2024-03-01 00:00:00", "2024-03"),
        "invalid": ("2024-02-30T00:00:00Z", "unknown"),
        "number": ("0", "unknown"),
        "time": ("13:00:00", "unknown"),
        "relative": ("now", "unknown"),
        "bad_offset": ("2024-01-01T00:00:00+02:75", "unknown"),
        "overflow": ("9999-12-31T23:59:00-01:00", "unknown"),
    }
    with app.state.connect(write=True) as db:
        db.execute("UPDATE samples SET created_at='2021-01-01' WHERE tenant='jc'")
        db.executemany(
            """INSERT INTO samples
            SELECT tenant, ?, title, turns, score, uncertainty, tags, chat, outputs, trace,
                   json_set(meta,'$.family',?), revision, ?
            FROM samples WHERE tenant='jc' AND id='MC-01'""",
            [(name, name, ts) for name, (ts, _) in dates.items()],
        )
    rows = ok(fde.get("/api/dashboard/sample-groups?dimension=month"))
    assert {r["bucket"]: r["samples"] for r in rows} == {
        "2021-01": 4,
        "2024-01": 2,
        "2024-02": 1,
        "2024-03": 2,
        "unknown": 6,
    }
    for group in rows:
        if group["bucket"] == "2021-01":
            continue
        key = group["bucket"]
        wanted = {name for name, (_, bucket) in dates.items() if bucket == key}
        for scope in ("all", "known"):
            params = {
                "dimension": "month",
                "bucket": key,
                "filter": scope,
                "include_total": True,
            }
            result = fde.get("/api/samples", params=params)
            assert {s["id"] for s in ok(result)} == wanted
            assert int(result.headers["X-Total-Count"]) == group["known"] == len(wanted)
        with client_for(app, tenant="hl") as other:
            assert not ok(other.get("/api/samples", params=params))
