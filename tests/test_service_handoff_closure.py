"""Customer follow-up must be attributed to the submitting operation and live case."""

from concurrent.futures import ThreadPoolExecutor

import pytest
from fastapi.testclient import TestClient

from tests.support import client_for, fresh_app
from tests.test_service_closure import form, go, issue, ok


@pytest.mark.parametrize("separate", [False, True])
def test_concurrent_service_links_identify_the_winning_request_only(separate):
    app = fresh_app()
    try:
        with (
            client_for(app) as operator,
            TestClient(app) as customer,
            TestClient(app) as peer,
        ):
            initial = issue(operator)
            ok(customer.post(initial, json=form()))
            prior = ok(operator.get("/api/cases"))[0]
            url = issue(operator)
            payloads = [
                form(operation="service-main-10", comment="原预约仍未确认。"),
                form(
                    operation="service-other-10",
                    comment="另一笔费用需核对。",
                    separate=True,
                ),
            ]

            def send(index):
                return (customer if index else peer).post(url, json=payloads[index])

            winner = int(separate)
            # Duplicate deliveries for one request cannot create duplicate updates.
            with ThreadPoolExecutor(max_workers=2) as pool:
                requests = list(
                    pool.map(
                        lambda actor: actor.post(url, json=payloads[winner]),
                        [customer, peer],
                    )
                )
            assert requests[0].json() == requests[1].json() and [
                r.status_code for r in requests
            ] == [200, 200]
            accepted = requests[0].json()
            rejected = send(1 - winner)
            assert rejected.status_code == 409 and "本次" in rejected.json()["detail"]

            def view(index):
                return ok(
                    customer.get(
                        url,
                        headers={
                            "X-FDG-Feedback-Operation": payloads[index]["operation"]
                        },
                    )
                )

            assert view(winner)["submission"] == "matched"
            assert view(1 - winner)["submission"] == "other"
            assert "submission" not in ok(customer.get(url))
            cases = ok(operator.get("/api/cases"))
            assert len(cases) == 1 + winner
            active = next(x for x in cases if (x["id"] != prior["id"]) == separate)
            assert active["owner"] == "fde" and active["version"] == 2 - winner
            ok(go(operator, active["id"], active["version"], "diagnosis"))
            assert (
                view(winner)["progress"] == "核实中"
                and view(winner)["receipt"] == accepted
            )
            assert all(
                token not in str(view(1 - winner))
                for token in (
                    "预约仍",
                    "另一笔费用",
                    "fde",
                    active["id"],
                    "service-main-10",
                    "重核客户问题",
                )
            )
            assert len(ok(operator.get("/api/insights"))["feedback"]) == 2
            with client_for(app, tenant="hl") as other:
                assert not ok(other.get("/api/cases"))
            issue(operator)
            assert (
                customer.get(
                    url,
                    headers={"X-FDG-Feedback-Operation": payloads[winner]["operation"]},
                ).status_code
                == 404
            )
    finally:
        app.state.tmpdir.cleanup()


def test_racing_primary_and_separate_feedback_keep_one_receipt_and_an_explicit_loser():
    app = fresh_app()
    try:
        with (
            client_for(app) as operator,
            TestClient(app) as first,
            TestClient(app) as second,
        ):
            url = issue(operator)
            payloads = [
                form(
                    operation=f"race-link-{i}",
                    separate=bool(i),
                    comment=f"合成反馈内容 {i}",
                )
                for i in range(2)
            ]
            with ThreadPoolExecutor(max_workers=2) as pool:
                jobs = [
                    pool.submit(client.post, url, json=payloads[i])
                    for i, client in enumerate((first, second))
                ]
                responses = [j.result() for j in jobs]
            assert sorted(r.status_code for r in responses) == [200, 409]
            for i, response in enumerate(responses):
                status = ok(
                    first.get(
                        url,
                        headers={"X-FDG-Feedback-Operation": payloads[i]["operation"]},
                    )
                )
                assert status["submission"] == (
                    "matched" if response.status_code == 200 else "other"
                )
                assert status["progress"] == "待核实"
            with app.state.connect() as db:
                row = db.execute(
                    """SELECT c.owner,f.comment,h.separate FROM service_followups h JOIN cases c ON c.tenant=h.tenant AND c.id=h.case_id JOIN feedback f ON f.tenant=h.tenant AND f.id=h.feedback_id"""
                ).fetchall()
                assert len(row) == 1
                idx = next(i for i, r in enumerate(responses) if r.status_code == 200)
                assert tuple(row[0]) == ("fde", payloads[idx]["comment"], idx)
    finally:
        app.state.tmpdir.cleanup()
