"""Resolve the customer's exact receipt inside the original visible work queue."""

import pytest
from fastapi.testclient import TestClient

from tests.support import client_for, fresh_app
from tests.test_dashboard_review_closure import add_manager
from tests.test_service_closure import form, issue, ok


@pytest.fixture
def service_desk():
    app = fresh_app()
    try:
        with app.state.connect(write=True) as db:
            add_manager(db)
        with (
            client_for(app) as first,
            client_for(app, "second-fde") as second,
            TestClient(app) as customer,
        ):
            yield app, first, second, customer
    finally:
        app.state.tmpdir.cleanup()


def lookup(client, fid, **values):
    return ok(client.get("/api/cases", params={"q": fid, **values}))


@pytest.mark.parametrize("change", ["removed", "summary", "inactive"])
def test_departing_issuer_receipts_match_only_the_right_primary_or_separate_case(
    service_desk, change
):
    app, first, second, customer = service_desk
    before = issue(first)
    initial = ok(customer.post(before, json=form()))["receipt"]
    primary = ok(first.get("/api/cases"))[0]
    link = issue(first)
    with client_for(app, "admin") as admin:
        if change == "removed":
            ok(admin.delete("/api/members/fde"))
        elif change == "summary":
            ok(
                admin.post(
                    "/api/members/fde/fde-scope",
                    json={"previous": "fde", "role": "fde_summary"},
                )
            )
        else:
            with app.state.connect(write=True) as db:
                db.execute("UPDATE users SET active=0 WHERE id='fde'")
    duplicate = form(separate=True)
    other = ok(customer.post(link, json=duplicate))["receipt"]
    assert ok(customer.post(link, json=duplicate))["receipt"] == other
    queued = next(
        row for row in ok(second.get("/api/cases")) if row["id"] != primary["id"]
    )
    assert queued["owner"] == "服务跟进队列"
    assert queued["title"] == primary["title"] and queued["reason"] == primary["reason"]
    followup = issue(second)
    last = ok(customer.post(followup, json=form()))["receipt"]
    assert customer.get(link).status_code == 404
    ok(
        second.post(
            "/api/cases",
            json={
                "title": other,
                "reason": "客户回执写进另一个标题",
                "sample_id": "MC-01",
            },
        )
    )
    for fid, cid, ids, who in (
        (initial, primary["id"], [last, initial], "second-fde"),
        (last, primary["id"], [last, initial], "second-fde"),
        (other, queued["id"], [other], "服务跟进队列"),
    ):
        items = lookup(second, fid)
        assert [item["id"] for item in items] == [cid]
        assert items[0]["owner"] == who
        assert items[0]["service_receipts"] == [
            {"receipt": receipt, "separate": receipt == other} for receipt in ids
        ]
        assert lookup(second, fid, limit=1, offset=1) == []
        assert lookup(second, fid, state="closed") == []
        assert lookup(second, fid, id="other") == []
    assert len(lookup(second, "MC-01")) == 3
    assert lookup(second, other.replace("fb_", "fb%")) == []
    assert lookup(second, other[:-1]) == []
    assert lookup(second, other.swapcase()) == []
    assert len(ok(second.get("/api/insights"))["feedback"]) == 3
    scope = ok(second.get("/api/dashboard"))["portfolio"][0]
    assert scope["feedback"] == 3 and scope["open"] == 3
    assert "service_receipts" not in str(ok(customer.get(followup)))
    if change == "summary":
        with client_for(app) as downgraded:
            assert downgraded.get("/api/cases", params={"q": other}).status_code == 403
    if change != "inactive":
        with client_for(app, tenant="hl") as peer:
            assert lookup(peer, other) == []
    with app.state.connect(write=True) as db:
        db.execute(
            "UPDATE samples SET meta=json_set(meta,'$.holdout',1) WHERE tenant='jc' AND id='MC-01'"
        )
    assert lookup(second, other) == []


def test_no_case_guess_from_matching_receipt_text_or_broken_origin(service_desk):
    app, first, second, customer = service_desk
    original = ok(customer.post(issue(first), json=form()))["receipt"]
    none = ok(customer.post(issue(first), json=form(followup=False)))["receipt"]
    assert lookup(second, none) == []
    assert len(lookup(second, original)) == 1
    with app.state.connect(write=True) as db:
        db.execute("UPDATE feedback SET sample_id='MC-02' WHERE id=?", (original,))
    assert lookup(second, original) == []
    assert original not in str(ok(second.get("/api/cases")))


def test_same_receipt_and_case_numbers_stay_in_the_current_workspace(
    service_desk, monkeypatch
):
    from fdg import workbench
    from fdg.core import uid

    app, first, _, customer = service_desk
    shared = {"fb_": "fb_SameVisitorReceipt19", "BC_": "BC_SameCustomerIssue019"}
    monkeypatch.setattr(
        workbench,
        "uid",
        lambda prefix="": shared[prefix] if prefix in shared else uid(prefix),
    )
    with client_for(app, tenant="hl") as other:
        for client, separate in [(first, False), (other, True)]:
            response = ok(
                customer.post(
                    issue(client),
                    json=form(
                        separate=separate,
                        comment="单独反馈" if separate else "原事项核实",
                    ),
                )
            )
            assert response["receipt"] == shared["fb_"]
        for client, tenant, separate in [(first, "jc", False), (other, "hl", True)]:
            [item] = lookup(client, shared["fb_"])
            assert item["id"] == shared["BC_"] and item["tenant"] == tenant
            assert item["reason"] == ("单独反馈" if separate else "原事项核实")
            assert item["service_receipts"] == [
                {"receipt": shared["fb_"], "separate": separate}
            ]
        with app.state.connect(write=True) as db:
            db.execute(
                "UPDATE samples SET meta=json_set(meta,'$.holdout',1) WHERE tenant='hl' AND id='MC-01'"
            )
        assert lookup(other, shared["fb_"]) == []
        assert len(lookup(first, shared["fb_"])) == 1
