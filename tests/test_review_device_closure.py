"""A packet receipt must be correlated with the exact submitted content."""

from copy import deepcopy

import pytest

from tests.support import client_for, fresh_app
from tests.test_review_surface import setup
from tests.test_reviews import ok, sheet


@pytest.mark.parametrize("surface", [True, False])
def test_sealed_receipt_matches_only_its_own_answers_and_invitation(surface):
    app = fresh_app()
    try:
        expert, path, action, _, packet = setup(app)
        draft = ok(expert.get(path))
        payload = action if surface else sheet(draft)
        check_url = path + "/receipt-check"
        other = client_for(
            app, "expert2" if packet["expert"] == "expert1" else "expert1"
        )
        assert other.post(check_url, json=payload).status_code == 404
        assert ok(expert.post(check_url, json=payload)) == {"submission": "missing"}
        assert ok(expert.get(path)) == draft
        sent = ok(
            expert.post(
                path + ("/surface/actions" if surface else "/submit"), json=payload
            )
        )
        receipt = sent["receipt"] if surface else sent
        assert ok(expert.post(check_url, json=payload)) == {
            "submission": "matched",
            "receipt": receipt,
        }
        changed = deepcopy(payload)
        if surface:
            changed["action"]["context"]["field0"] = "另一天"
        else:
            changed["answers"][draft["questions"][0]["id"]]["reason"] = "另一份说明"
        assert ok(expert.post(check_url, json=changed)) == {
            "submission": "other",
            "receipt": receipt,
        }
        assert ok(expert.get(path)) == receipt
        other_payload = sheet(draft) if surface else action
        assert ok(expert.post(check_url, json=other_payload))["submission"] == "other"
        assert other.post(check_url, json=payload).status_code == 404
        assert "questions" not in receipt
        with app.state.connect() as db:
            assert (
                db.execute(
                    "SELECT count(*) FROM rev_packets WHERE status='submitted'"
                ).fetchone()[0]
                == 1
            )
    finally:
        app.state.tmpdir.cleanup()
