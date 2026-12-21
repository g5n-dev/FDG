"""Report history must remain reachable beyond the recent batch."""

import pytest
from tests.support import client_for
from tests.test_case_verification_closure import close, desk, open_case
from tests.test_measurement import BASE, RUN, ok

__all__ = ["desk"]

PATH = "/api/insights"


def add_history(db, source, count, first=0):
    db.executemany(
        """INSERT INTO evaluations SELECT ?,tenant,sample_id,revision,gold_id,gold_version,
        json_set(report,'$.mode','io'),created_at,actor FROM evaluations WHERE id=?""",
        [(f"history-{i}", source) for i in range(first, first + count)],
    )


def history(c, **params):
    data = ok(c.get(PATH, params=params))
    return [r["id"] for r in data["runs"]], data


def test_modes_and_two_way_history_survive_simultaneous_new_run(desk):
    app, c, _ = desk
    original = ok(c.post(RUN, json=BASE))["id"]
    with app.state.connect(write=True) as db:
        add_history(db, original, 401)
    assert history(c, mode="full")[0] == [original]
    assert history(c, report_id=original)[0] == [original]
    assert history(c, mode="io", report_id=original)[0] == []
    assert history(c, report_id=original[:-1])[0] == []
    ids = [f"history-{i}" for i in reversed(range(401))]
    first, page = history(c, mode="io")
    assert first == ids[:200] and page["total"] == 401 and page["after"] is None
    with app.state.connect(write=True) as db:
        add_history(db, original, 1, 401)
    middle, second = history(c, mode="io", before=page["before"])
    last, third = history(c, mode="io", before=second["before"])
    assert (
        first + middle + last == ids
        and third["before"] is None
        and third["total"] == 402
    )
    assert history(c, mode="io", after=third["after"])[0] == middle
    earlier, back = history(c, mode="io", after=second["after"])
    assert earlier == first and back["after"] == first[0]
    newest, page = history(c, mode="io", after=back["after"])
    assert newest == ["history-401"] and page["after"] is None
    assert history(c, mode="io", before=page["before"])[0] == first


@pytest.mark.parametrize("boundary", ["tenant", "target", "holdout"])
def test_scoped_history_rechecks_anchor_case_and_closing_report(desk, boundary):
    app, c, _ = desk
    cid = open_case(c)
    other = open_case(c)
    eid = ok(c.post(RUN, json={**BASE, "issue": {"id": cid, "version": 3}}))["id"]
    assert history(c, report_id=eid)[0] == [eid]
    assert history(c, report_id=eid)[1]["case_id"] == cid
    ok(close(c, cid, 3, eid))
    assert history(c, report_id=eid)[1]["case_id"] == cid != other
    assert (
        client_for(app, "expert1").get(PATH, params={"report_id": eid}).status_code
        == 403
    )
    assert c.get(PATH, params={"mode": "io", "before": eid}).status_code == 404
    for bad in (
        {"report_id": ""},
        {"mode": "none"},
        {"before": eid, "after": eid},
        {"report_id": eid, "before": eid},
    ):
        assert c.get(PATH, params=bad).status_code == 422
    if boundary == "tenant":
        c = client_for(app, tenant="hl")
    else:
        with app.state.connect(write=True) as db:
            db.execute(
                "UPDATE targets SET mode='io' WHERE tenant='jc' AND id='booking'"
                if boundary == "target"
                else "UPDATE samples SET meta=json_set(meta,'$.holdout',1) WHERE id='MC-01' AND tenant='jc'"
            )
    ids, data = history(c, report_id=eid)
    assert (
        not ids
        and data["total"] == 0
        and data["case_id"] is None
        and eid not in str(data)
    )
    for key in ("before", "after"):
        denied = c.get(PATH, params={key: eid})
        assert denied.status_code == 404 and eid not in denied.text


def test_unassigned_report_does_not_point_to_a_sibling_or_invent_a_case(desk):
    _, c, _ = desk
    standalone = ok(c.post(RUN, json=BASE))["id"]
    cid = open_case(c)
    assert history(c, report_id=standalone)[1]["case_id"] is None
    current = ok(c.post(RUN, json=BASE))["id"]
    assert history(c, report_id=current)[1]["case_id"] == cid
    ok(close(c, cid, 3, current))
    other = open_case(c)
    assert history(c, report_id=current)[1]["case_id"] == cid != other
    open_case(c)
    ambiguous = ok(c.post(RUN, json=BASE))["id"]
    assert history(c, report_id=ambiguous)[1]["case_id"] is None
