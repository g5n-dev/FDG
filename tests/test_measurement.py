"""Acceptance L-04 to L-08. Distinguish the denominator from mutation success."""

import pytest
from tests.support import fresh_app, client_for
from fdg.measurement import totals

SAMPLE = "/api/samples/MC-01"
RUN = SAMPLE + "/evaluate"
BASE = {"gold_version": 1, "sample_revision": 1}


@pytest.fixture
def app():
    a = fresh_app()
    yield a
    a.state.tmpdir.cleanup()


def ok(response):
    assert response.status_code == 200, response.text
    return response.json()


def test_projection_is_separate_and_cannot_close_the_full_failure(app):
    c = client_for(app)
    case = ok(
        c.post(
            "/api/cases",
            json=dict(sample_id="MC-01", title="日期误报", reason="请保留跨轮日期"),
        )
    )["id"]
    for version, state in enumerate(("diagnosis", "verification"), 1):
        ok(
            c.post(
                "/api/cases/" + case,
                json=dict(version=version, state=state, note="检查日期与时刻"),
            )
        )
    both = ok(c.post(RUN, json={**BASE, "fields": ["日期", "时刻"]}))
    assert both["report"]["checks"][0]["result"] == "fail"
    assert both["report"]["total"] == 3
    time = {**BASE, "fields": ["时刻"]}
    preview = ok(c.post(RUN + "/preview", json=time))
    assert preview["draft"] and preview["report"]["checks"][0]["result"] == "pass"
    assert len(ok(c.get(SAMPLE))["history"]) == 1
    saved = ok(c.post(RUN, json=time))
    assert saved["report"] == preview["report"]
    assert saved["report"]["passed"] == 3 and saved["report"]["partial"]
    assert saved["id"] != both["id"]
    assert ok(c.get(SAMPLE))["history"][1]["report"] == both["report"]
    assert (
        c.post(
            "/api/cases/" + case, json=dict(version=3, state="closed", note="只测时间")
        ).status_code
        == 409
    )
    assert (
        c.get(
            "/api/evaluations/compare",
            params={"left": both["id"], "right": saved["id"]},
        ).status_code
        == 409
    )
    for fields in ([], ["不存在"], ["时刻", "时刻"]):
        assert c.post(RUN, json={**BASE, "fields": fields}).status_code == 422


def test_common_checkpoint_intersection_only_and_no_leaked_comparison(app):
    c = client_for(app)
    full = ok(c.post(RUN, json=BASE))
    visible = ok(c.post(RUN, json={**BASE, "mode": "io"}))
    for obj, known, ratio in [(full, 3, 1 / 3), (visible, 2, 1 / 2)]:
        r = obj["report"]
        assert r["known"] == known and r["pass_rate"] == ratio
        assert r["coverage"] == known / 3 and r["confirmed_rate"] == 1 / 3
        assert r["total"] == sum(
            r[k] for k in ("passed", "failed", "unknown", "errors")
        )
    roi = {"left": full["id"], "right": visible["id"]}
    url = "/api/evaluations/compare"
    compare = ok(c.get(url, params=roi))
    assert compare["left_pass"] == compare["right_pass"] == 1
    assert compare["common"] == 2
    assert compare["only_left"] == 1 and compare["only_right"] == 0
    assert [x["outcome"] for x in compare["items"]] == ["left", "same", "same"]
    assert compare["items"][0]["right"] == "unknown"
    assert client_for(app, "fde", "hl").get(url, params=roi).status_code == 404
    assert client_for(app, "expert1").get(url, params=roi).status_code == 403


def test_fault_and_lost_receipt_keep_denominator_without_duplicate(app, monkeypatch):
    c = client_for(app)

    def unavailable(*_):
        raise RuntimeError("临时不可用")

    with monkeypatch.context() as scope:
        scope.setattr("fdg.trajectory.matches", unavailable)
        args = {**BASE, "operation_id": "reconnect_001"}
        run = ok(c.post(RUN, json=args))
    assert "临时不可用" not in str(run)
    report = run["report"]
    assert (report["known"], report["errors"], report["unknown"], report["total"]) == (
        0,
        3,
        0,
        3,
    )
    assert report["pass_rate"] is None and report["coverage"] == 0
    assert ok(c.post(RUN, json=args)) == run
    assert c.post(RUN, json={**args, "mode": "io"}).status_code == 409
    assert len(ok(c.get(SAMPLE))["history"]) == 1
    new = ok(c.post(RUN, json=BASE))
    pair = ok(
        c.get(
            "/api/evaluations/compare", params={"left": run["id"], "right": new["id"]}
        )
    )
    assert (
        pair["common"] == 0 and pair["right_rate"] is None and pair["only_right"] == 3
    )
    assert totals([])["coverage"] is None and totals([])["pass_rate"] is None
