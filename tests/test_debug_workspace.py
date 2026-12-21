"""Real API, new bound systems, no live credentials or external execution."""

import json
from concurrent.futures import ThreadPoolExecutor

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
