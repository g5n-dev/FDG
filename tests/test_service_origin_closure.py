"""Receipts on the same sample must still lead to the exact original request."""

import pytest
from fastapi.testclient import TestClient

from tests.support import client_for, fresh_app
from tests.test_service_closure import form, go, issue, ok


@pytest.fixture
def service():
    app = fresh_app()
    try:
        with client_for(app) as operator, TestClient(app) as customer:
            yield app, operator, customer
    finally:
        app.state.tmpdir.cleanup()


@pytest.mark.parametrize("legacy", [False, True])
@pytest.mark.parametrize("fault", ["swapped", "separate_changed", "same_sample_staff"])
def test_reissued_link_keeps_distinct_customer_cases_apart(service, fault, legacy):
    app, operator, customer = service
    old = issue(operator)
    # Equal comments and the same sample must not make these requests interchangeable.
    one = ok(customer.post(old, json=form()))
    [primary] = ok(operator.get("/api/cases", params={"q": one["receipt"]}))
    ok(go(operator, primary["id"], 1, "diagnosis"))
    link = issue(operator)
    body = form(separate=True)
    receipt = ok(customer.post(link, json=body))
    fid = receipt["receipt"]
    [separate] = ok(operator.get("/api/cases", params={"q": fid}))
    if legacy:
        with app.state.connect(write=True) as db:
            assert (
                db.execute(
                    "UPDATE events SET detail='{}' WHERE action='service.feedback' AND tenant='jc'"
                ).rowcount
                == 2
            )
    assert customer.get(old).status_code == 404
    assert ok(customer.get(link))["progress"] == "待核实"
    staff = ok(
        operator.post(
            "/api/cases",
            json={"sample_id": "MC-01", "title": "内部核对", "reason": body["comment"]},
        )
    )
    ok(go(operator, staff["id"], 1, "diagnosis"))
    with app.state.connect(write=True) as db:
        if fault == "swapped":
            assert (
                db.execute(
                    "UPDATE service_followups SET case_id=CASE WHEN case_id=? THEN ? ELSE ? END WHERE tenant='jc'",
                    (primary["id"], separate["id"], primary["id"]),
                ).rowcount
                == 2
            )
        elif fault == "same_sample_staff":
            assert (
                db.execute(
                    "UPDATE service_followups SET case_id=? WHERE feedback_id=?",
                    (staff["id"], fid),
                ).rowcount
                == 1
            )
        else:
            assert (
                db.execute(
                    "UPDATE service_followups SET separate=0 WHERE feedback_id=?",
                    (fid,),
                ).rowcount
                == 1
            )
    view = ok(customer.get(link))
    assert view["receipt"] == receipt and ok(customer.post(link, json=body)) == receipt
    assert "暂时无法核实" in view["progress"]
    assert ok(operator.get("/api/cases", params={"q": fid})) == []
    assert fid not in str(ok(operator.get("/api/cases")))
    retry = issue(operator)
    response = customer.post(retry, json=form(comment="补充原预约"))
    if fault == "swapped":
        assert response.status_code == 422 and "未登记" in response.json()["detail"]
        assert ok(customer.get(retry))["receipt"] is None
    with app.state.connect(write=True) as db:
        db.execute(
            "UPDATE service_followups SET case_id=?,separate=1 WHERE feedback_id=?",
            (separate["id"], fid),
        )
        db.execute(
            "UPDATE service_followups SET case_id=? WHERE feedback_id=?",
            (primary["id"], one["receipt"]),
        )
    if fault == "swapped":
        response = customer.post(retry, json=form(comment="补充原预约"))
    [continued] = ok(operator.get("/api/cases", params={"q": ok(response)["receipt"]}))
    assert continued["id"] == primary["id"] and continued["version"] == 3
    [other] = ok(operator.get("/api/cases", params={"q": fid}))
    assert other["id"] == separate["id"] and other["version"] == 1


@pytest.mark.parametrize("fault", ["missing", "state", "outdated", "first"])
def test_customer_never_sees_unrecorded_progress_or_appends_to_a_stale_case(
    service, fault
):
    app, operator, customer = service
    link = issue(operator)
    receipt = ok(customer.post(link, json=form()))
    [primary] = ok(operator.get("/api/cases"))
    cid = primary["id"]
    ok(go(operator, cid, 1, "diagnosis"))
    assert ok(customer.get(link))["progress"] == "核实中"
    with app.state.connect(write=True) as db:
        latest = db.execute(
            "SELECT * FROM case_updates WHERE version=?",
            (1 if fault == "first" else 2,),
        ).fetchone()
        assert (
            db.execute(
                {
                    "missing": "DELETE FROM case_updates WHERE version=2",
                    "first": "DELETE FROM case_updates WHERE version=1",
                    "state": "UPDATE cases SET state='closed'",
                    "outdated": "UPDATE cases SET state='new',version=1",
                }[fault]
            ).rowcount
            == 1
        )
    result = ok(customer.get(link))
    assert result["receipt"] == receipt and "暂时无法核实" in result["progress"]
    renewed = issue(operator)
    response = customer.post(renewed, json=form())
    assert response.status_code == 422 and "未登记" in response.json()["detail"]
    with app.state.connect(write=True) as db:
        assert db.execute("SELECT count(*) FROM feedback").fetchone()[0] == 1
        if fault in ("first", "missing"):
            db.execute("INSERT INTO case_updates VALUES(?,?,?,?,?,?,?)", tuple(latest))
        db.execute("UPDATE cases SET state='diagnosis',version=2")
    assert ok(customer.post(renewed, json=form()))["initial_progress"] == "核实中"
    [current] = ok(operator.get("/api/cases"))
    assert current["id"] == cid and current["version"] == 3


def test_old_customer_case_append_and_new_redacted_request_remain_traceable(service):
    app, operator, customer = service
    first = ok(customer.post(issue(operator), json=form()))
    next_link = issue(operator)
    second = ok(customer.post(next_link, json=form(comment="补充说明")))
    with app.state.connect(write=True) as db:
        assert (
            db.execute(
                "UPDATE events SET detail='{}' WHERE action='service.feedback'"
            ).rowcount
            == 2
        )
    assert ok(customer.get(next_link))["progress"] == "待核实"
    redacted = form(comment="预约询问 sample@example.invalid")
    url = issue(operator)
    last = ok(customer.post(url, json=redacted))
    assert ok(customer.post(url, json=redacted)) == last
    assert "sample@example.invalid" not in str(ok(customer.get(url)))
    [case] = ok(operator.get("/api/cases"))
    assert [r["receipt"] for r in case["service_receipts"]] == [
        x["receipt"] for x in (last, second, first)
    ]
    assert case["version"] == 3
