"""Real API, new bound systems, no live credentials or external execution."""

import json
from concurrent.futures import ThreadPoolExecutor
from unittest.mock import patch

import pytest

from fdg.main import create_app
from tests.support import client_for, fresh_app

API = "/api/debug"
RUNS = API + "/runs"
NOTE = dict(
    title="核对物料单位",
    reason="换算时箱与件混用",
    action="先核对计量单位",
    boundary="缺少包装规格时先补证",
)
DATA = [
    {"单号": "s-1", "标准": 0, "原版": False, "新版": 0, "备注": "不要保存的额外内容"},
    {"单号": "s-2", "标准": "返工", "原版": "返工", "新版": "返工"},
]
FIELDS = dict(case_id="单号", expected="标准", baseline="原版", candidate="新版")


@pytest.fixture
def app():
    instance = fresh_app()
    try:
        yield instance
    finally:
        instance.state.tmpdir.cleanup()


def ok(r):
    assert r.status_code == 200, r.text
    return r.json()


def bind(app):
    with client_for(app, "admin") as admin:
        return ok(
            admin.post(
                "/api/targets",
                json={"kind": "service", "mode": "io", "name": "仓储分拣"},
            )
        )["id"]


def batch(c, target="service"):
    system = next(t for t in ok(c.get(API))["targets"] if t["id"] == target)
    return dict(
        target=target,
        binding=system["binding"],
        baseline_version="v1",
        candidate_version="v2",
        mapping=FIELDS,
        records=DATA,
    )


def test_new_target_to_comparison_lesson_reuse_and_restart(app):
    target = bind(app)
    with client_for(app) as c:
        payload = batch(c, target)
        report = ok(c.post(RUNS, json=payload))
        assert report["outcome"] == "improved" and report["summary"]["fixed"] == 1
        assert report["summary"]["paired"] == 2 and report["target"] == target
        assert report["rows"][0]["baseline"] is False
        assert "不要保存的额外内容" not in str(report)
        path = RUNS + "/" + report["id"]
        assert ok(c.get(path)) == report
        saved = ok(c.post(path + "/lessons", json=NOTE))
        assert saved["retests"] == 0 and saved["run_id"] == report["id"]
        assert ok(c.post(path + "/lessons", json=NOTE))["id"] == saved["id"]
        assert (
            c.post(path + "/lessons", json=dict(NOTE, title="覆盖")).status_code == 409
        )
        assert (
            c.post(
                RUNS, json=dict(payload, lesson_id=saved["id"], candidate_version="v3")
            ).status_code
            == 409
        )
    restarted = create_app(app.state.tmpdir.name + "/test.sqlite3", testing=True)
    with client_for(restarted) as c:
        catalog = ok(c.get(API))
        assert catalog["lessons"][0]["reason"] == NOTE["reason"]
        assert (
            catalog["runs"][0]["id"] == report["id"]
            and "rows" not in catalog["runs"][0]
        )
        other = dict(batch(c, "booking"), lesson_id=saved["id"])
        r = ok(c.post(RUNS, json=other))
        assert r["lesson_id"] == saved["id"] and r["target"] == "booking"
        same = ok(c.post(RUNS, json=dict(other, records=list(reversed(DATA)))))
        assert same["id"] == r["id"]
        item = ok(c.get(API))["lessons"][0]
        assert item["retests"] == 1 and item["feedback"]["improved"] == 1
        assert ok(c.post(API + "/lessons/" + saved["id"] + "/retire"))["retired"]
        assert not ok(c.get(API))["lessons"]
        assert c.post(RUNS, json=dict(other, candidate_version="v4")).status_code == 409
        assert ok(c.get(RUNS + "/" + r["id"]))["lesson_id"] == saved["id"]
    with app.state.connect() as db:
        assert db.execute("SELECT COUNT(*) FROM debug_runs").fetchone()[0] == 2
        assert "不要保存的额外内容" not in str(
            [tuple(r) for r in db.execute("SELECT * FROM debug_runs")]
        )
        assert (
            db.execute(
                "SELECT count(*) FROM events WHERE action='debug.run'"
            ).fetchone()[0]
            == 2
        )


def test_regression_and_missing_do_not_become_successes(app):
    with client_for(app) as c:
        base = batch(c)
        missing = ok(
            c.post(RUNS, json=dict(base, records=[DATA[0], {**DATA[1], "新版": None}]))
        )
        assert missing["outcome"] == "incomplete"
        assert (
            c.post(RUNS + "/" + missing["id"] + "/lessons", json=NOTE).status_code
            == 409
        )
        reg = ok(
            c.post(
                RUNS, json=dict(base, records=[DATA[0], {**DATA[1], "新版": "通过"}])
            )
        )
        assert reg["outcome"] == "regression" and reg["summary"]["regressed"] == 1
        lesson = ok(c.post(RUNS + "/" + reg["id"] + "/lessons", json=NOTE))
        assert lesson["outcome"] == "regression"
        new = dict(
            base, parent_id=reg["id"], candidate_version="v3", lesson_id=lesson["id"]
        )
        for change in [
            dict(records=[DATA[0]]),
            dict(records=[{**DATA[0], "标准": 1}, DATA[1]]),
            dict(candidate_version="v2"),
            dict(baseline_version="v0"),
            dict(records=[{**DATA[0], "原版": 0}, DATA[1]]),
        ]:
            assert c.post(RUNS, json=new | change).status_code == 409
        follow = ok(c.post(RUNS, json=new))
        assert follow["parent_id"] == reg["id"] and follow["outcome"] == "improved"


def test_followup_surfaces_a_lost_fix_even_when_the_baseline_improves(app):
    with client_for(app) as c:
        base = batch(c)
        records = [
            {"单号": "M-01", "标准": 1.0, "原版": 1, "新版": 1.0},
            {"单号": "M-02", "标准": "入库", "原版": "入库", "新版": "入库"},
            {"单号": "M-03", "标准": "复检", "原版": "复检", "新版": "返工"},
            {"单号": "M-04", "标准": 0, "原版": False, "新版": False},
        ]
        parent = ok(c.post(RUNS, json=dict(base, records=records)))
        assert "vs_parent" not in parent
        updated = [
            {**row, "新版": value}
            for row, value in zip(records, [1, "入库", "复检", 0], strict=True)
        ]
        payload = dict(
            base, parent_id=parent["id"], candidate_version="v3", records=updated[::-1]
        )
        report = ok(c.post(RUNS, json=payload))
        assert report["outcome"] == "improved" and report["summary"]["regressed"] == 0
        assert report["vs_parent"] == {
            "previous_version": "v2",
            "paired": 4,
            "previous_correct": 2,
            "candidate_correct": 3,
            "regressed": 1,
            "fixed": 2,
            "passed": 1,
            "failed": 0,
            "lost": 0,
            "gained": 0,
            "neither": 0,
        }
        assert [row["change"] for row in report["rows"]] == [
            "fixed",
            "fixed",
            "passed",
            "regressed",
        ]
        regression = report["rows"][-1]
        assert regression["verdict"] == "failed"
        assert regression["literals"]["previous"] == "1.0"
        assert report["rows"][0]["previous"] is False

        # Reordered idempotent retries keep the original order and comparison.
        assert ok(c.post(RUNS, json=dict(payload, records=updated))) == report
        assert ok(c.get(RUNS + "/" + report["id"])) == report
        assert ok(c.get(RUNS + "/" + parent["id"])) == parent
        history = ok(c.get(API))["runs"][0]
        assert history["vs_parent"] == report["vs_parent"]
        assert "rows" not in history
        # Use the selected parent, even with an intervening sibling branch.
        branch = ok(c.post(RUNS, json=dict(payload, candidate_version="branch")))
        assert branch["vs_parent"] == report["vs_parent"]
        again = ok(
            c.post(
                RUNS,
                json=dict(
                    payload,
                    parent_id=report["id"],
                    candidate_version="v4",
                    records=records,
                ),
            )
        )
        assert again["vs_parent"]["previous_version"] == "v3"
        assert again["vs_parent"]["regressed"] == 2
        assert again["vs_parent"]["fixed"] == 1


def test_editor_keeps_integer_ids_and_absent_fields_outside_evidence_identity(app):
    with client_for(app) as c:
        records = [
            {"单号": 7, "标准": 1.0, "原版": 1},
            {"单号": "007", "标准": 1, "原版": 1, "新版": None},
        ]
        payload = dict(batch(c), records=records)
        run = ok(c.post(RUNS, json=payload))
        first, second = run["rows"]
        assert first["case_id"] == "7" and second["case_id"] == "007"
        assert first["literals"] == {"case_id": "7", "expected": "1.0"}
        assert first["omitted"] == ["candidate"] and "omitted" not in second
        assert "literals" not in second
        assert ok(c.get(RUNS + "/" + run["id"])) == run
        # Canonical IDs and scoring intentionally equate 7 with "7", and an
        # absent value with null. A retry must keep the first saved layout.
        retry = [dict(records[0], 单号="7", 新版=None), records[1]]
        assert ok(c.post(RUNS, json=dict(payload, records=retry))) == run
        assert len(ok(c.get(API))["runs"]) == 1


def test_rounds_count_changed_coverage_separately_and_read_old_reports(app):
    with client_for(app) as c:
        base = batch(c)
        records = [
            {"单号": str(n), "标准": 0, "原版": old, "新版": before}
            for n, (old, before) in enumerate([(1, 0), (1, None), (1, ""), (None, 0)])
        ]
        parent = ok(c.post(RUNS, json=dict(base, records=records)))
        updated = [
            {**row, "新版": value}
            for row, value in zip(records, [" ", 0, None, 1], strict=True)
        ]
        report = ok(
            c.post(
                RUNS,
                json=dict(
                    base,
                    parent_id=parent["id"],
                    candidate_version="v3",
                    records=updated,
                ),
            )
        )
        assert report["summary"]["paired"] == 1
        delta = report["vs_parent"]
        assert (
            delta["paired"]
            == delta["previous_correct"]
            == delta["candidate_correct"]
            == 0
        )
        assert delta["fixed"] == delta["regressed"] == 0
        assert delta["lost"] == delta["gained"] == 1 and delta["neither"] == 2
        assert [r["change"] for r in report["rows"]] == [
            "lost",
            "gained",
            "neither",
            "neither",
        ]
        with app.state.connect(write=True) as db:
            stored = db.execute(
                "SELECT cases FROM debug_runs WHERE id=?", (report["id"],)
            ).fetchone()[0]
            assert all(
                "previous" not in r and "change" not in r for r in json.loads(stored)
            )
            db.execute(
                "UPDATE debug_runs SET meta=json_remove(meta, '$.vs_parent') WHERE id=?",
                (report["id"],),
            )
        assert ok(c.get(RUNS + "/" + report["id"])) == report


def test_visibility_scope_and_rebinding(app):
    with client_for(app) as c:
        payload = batch(c)
        report = ok(c.post(RUNS, json=payload))
        path = RUNS + "/" + report["id"]
        note = ok(c.post(path + "/lessons", json=NOTE))
        for user in ["admin", "expert1", "approver", "auditor"]:
            with client_for(app, user) as limited:
                assert limited.get(API).status_code == 403
                assert limited.post(RUNS, json=payload).status_code == 403
                assert limited.get(path).status_code == 403
                assert limited.post(path + "/lessons", json=NOTE).status_code == 403
                assert (
                    limited.post(API + "/lessons/" + note["id"] + "/retire").status_code
                    == 403
                )
        with client_for(app, "fde", "hl") as other:
            assert not ok(other.get(API))["lessons"]
            assert other.get(path).status_code == 404
            assert other.post(RUNS, json=payload).status_code == 409
            assert (
                other.post(
                    RUNS, json=dict(batch(other), lesson_id=note["id"])
                ).status_code
                == 409
            )
            assert (
                other.post(API + "/lessons/" + note["id"] + "/retire").status_code
                == 404
            )
            assert ok(other.post(RUNS, json=batch(other)))["target"] == "service"
        with app.state.connect(write=True) as db:
            db.execute(
                "UPDATE targets SET config='{}' WHERE tenant='jc' AND id='service'"
            )
        assert c.get(path).status_code == 409
        assert c.post(RUNS, json=payload).status_code == 409
        assert not ok(c.get(API))["lessons"] and not ok(c.get(API))["runs"]
        assert (
            c.post(RUNS, json=dict(batch(c), lesson_id=note["id"])).status_code == 409
        )


def test_automatic_mapping_csv_and_data_errors(app):
    with client_for(app) as c:
        raw = "case_id,expected,baseline,candidate\nA,pass,fail,pass"
        info = ok(c.post(API + "/inspect", json=dict(format="csv", content=raw)))
        assert info["mapping"] == {key: key for key in FIELDS} and info["total"] == 1
        payload = dict(batch(c), records=raw, format="csv", mapping=info["mapping"])
        assert ok(c.post(RUNS, json=payload))["summary"]["fixed"] == 1
        for content in ['[{"x":0,"x":1}]', "[]", "invalid"]:
            assert (
                c.post(
                    API + "/inspect", json=dict(format="json", content=content)
                ).status_code
                == 422
            )
            assert c.post(RUNS, json=dict(batch(c), records=content)).status_code == 422
        assert c.post(RUNS, json=dict(batch(c), format="csv")).status_code == 422
        assert c.post(RUNS, json=dict(batch(c), summary={})).status_code == 422
        assert (
            c.post(
                RUNS,
                json=dict(batch(c), records=[dict(DATA[0], 标准="user@example.com")]),
            ).status_code
            == 422
        )
        report = ok(c.post(RUNS, json=dict(batch(c), records=json.dumps(DATA))))
        assert (
            c.post(
                RUNS + "/" + report["id"] + "/lessons", json=dict(NOTE, boundary=" ")
            ).status_code
            == 422
        )


def test_inspection_does_not_reserve_the_database_writer(app):
    with client_for(app) as c:
        with patch.object(app.state, "connect", wraps=app.state.connect) as connect:
            result = ok(c.post(API + "/inspect", json={"content": json.dumps(DATA)}))
            assert result["total"] == 2
            connect.assert_called_once_with(write=False)
        assert (
            c.post(
                API + "/inspect", json={"content": json.dumps([DATA[0]] * 501)}
            ).status_code
            == 422
        )


def test_followup_never_shares_a_previous_output_or_accepts_another_author(app):
    with app.state.connect(write=True) as db:
        db.execute(
            "UPDATE memberships SET role='fde' WHERE tenant='jc' AND user_id='expert1'"
        )
    with client_for(app) as owner, client_for(app, "expert1") as colleague:
        base = batch(owner)
        previous = [dict(DATA[0], 新版="仅上轮可见"), DATA[1]]
        parent = ok(owner.post(RUNS, json=dict(base, records=previous)))
        payload = dict(base, parent_id=parent["id"], candidate_version="v3")
        assert colleague.post(RUNS, json=payload).status_code == 404
        child = ok(owner.post(RUNS, json=payload))
        path = RUNS + "/" + child["id"]
        assert child["rows"][0]["previous"] == "仅上轮可见"
        lesson = ok(owner.post(path + "/lessons", json=NOTE))
        assert colleague.get(path).status_code == 404
        shared = ok(colleague.get(API))
        assert shared["runs"] == [] and shared["lessons"][0]["id"] == lesson["id"]
        assert "仅上轮可见" not in str(shared) and "vs_parent" not in str(shared)
        ok(owner.post(API + "/lessons/" + lesson["id"] + "/retire"))
        assert ok(owner.get(path))["lesson_retired"] is True

        with app.state.connect(write=True) as db:
            db.execute("UPDATE tenants SET mode='io' WHERE id='jc'")
        assert owner.get(path).status_code == 409
        assert ok(owner.get(API))["runs"] == []


def test_concurrent_same_input_creates_one_report(app):
    with client_for(app) as c:
        payload = batch(c)

    def run(_):
        with client_for(app) as client:
            return ok(client.post(RUNS, json=payload))["id"]

    with ThreadPoolExecutor(max_workers=2) as pool:
        assert len(set(pool.map(run, range(2)))) == 1


def test_retest_counts_independent_complete_evidence_not_version_names(app):
    with client_for(app) as c:
        run = ok(c.post(RUNS, json=batch(c)))
        note = ok(c.post(RUNS + "/" + run["id"] + "/lessons", json=NOTE))
        other = dict(batch(c, "booking"), lesson_id=note["id"])
        for version in ("v2", "v3", "v4"):
            ok(c.post(RUNS, json=dict(other, candidate_version=version)))
        missing = [{**r, "新版": None} for r in DATA]
        ok(c.post(RUNS, json=dict(other, records=missing)))
        evidence = ok(c.get(API))["lessons"][0]
        assert evidence["retests"] == 1
        assert evidence["feedback"] == {"improved": 1, "incomplete": 1}


def test_team_member_gets_method_without_other_users_evidence_or_mapping(app):
    with app.state.connect(write=True) as db:
        db.execute(
            "UPDATE memberships SET role='fde' WHERE tenant='jc' AND user_id='expert1'"
        )
    with client_for(app) as author, client_for(app, "expert1") as teammate:
        source = ok(author.post(RUNS, json=batch(author)))
        path = RUNS + "/" + source["id"]
        private = ok(author.post(path + "/lessons", json=NOTE))
        assert teammate.get(path).status_code == 404
        catalog = ok(teammate.get(API))
        assert catalog["runs"] == [] and "s-1" not in str(catalog)
        assert "mapping" not in catalog["lessons"][0]
        assert not catalog["lessons"][0]["mine"]
        assert (
            teammate.post(API + "/lessons/" + private["id"] + "/retire").status_code
            == 404
        )
        second = ok(author.post(RUNS, json=dict(batch(author), candidate_version="v3")))
        published = ok(
            author.post(
                RUNS + "/" + second["id"] + "/lessons",
                json=dict(NOTE, share_mapping=True),
            )
        )
        item = next(
            lesson
            for lesson in ok(teammate.get(API))["lessons"]
            if lesson["id"] == published["id"]
        )
        assert item["mapping"] == FIELDS
        trial = ok(
            teammate.post(
                RUNS,
                json=dict(
                    batch(teammate, "booking"),
                    lesson_id=published["id"],
                    source="example",
                ),
            )
        )
        assert author.get(RUNS + "/" + trial["id"]).status_code == 404
        stats = next(
            lesson
            for lesson in ok(author.get(API))["lessons"]
            if lesson["id"] == published["id"]
        )
        assert stats["breakdown"]["example"] == {"improved": 1}
        assert stats["breakdown"]["local"] == {}
