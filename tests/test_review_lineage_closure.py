"""Reissued campaigns must link both ways within the visible, explicit chain only."""

import pytest

from fdg import reviews
from tests.support import client_for
from tests.test_dashboard_review_closure import desk as manager_desk
from tests.test_dashboard_review_closure import work
from tests.test_review_partition import hold_out_family
from tests.test_reviews import ROOT, ok, publish

desk = manager_desk


@pytest.mark.parametrize("kind", ["label", "rating"])
def test_reissued_campaign_links_only_its_immediate_visible_predecessor(
    desk, kind, monkeypatch
):
    app, fde, colleague = desk
    path = ROOT + "/campaigns"
    plan = {"kind": kind, "title": "跟踪同一版题面"}
    # A tied timestamp must not let random IDs put the oldest survey first.
    uid = reviews.uid
    names = iter(f"campaign{n:02d}_sameTail" for n in range(4))
    monkeypatch.setattr(
        reviews, "uid", lambda key: next(names) if key == "campaign" else uid(key)
    )
    old = publish(fde, **plan)
    chain = [old["id"]]
    for revision in (2, 3):
        ok(fde.post(path + "/" + chain[-1] + "/actions", json={"action": "revoke"}))
        with app.state.connect(write=True) as db:
            assert (
                db.execute(
                    "UPDATE samples SET revision=? WHERE tenant='jc' AND id='MC-01'",
                    (revision,),
                ).rowcount
                == 1
            )
        new = publish(fde, **plan, reissue_for=chain[-1])
        chain.append(new["id"])
    # Neither the title, the order of the returned rows nor the time is a link.
    sibling = publish(fde, **plan, samples=["LC-07"])
    with app.state.connect(write=True) as db:
        assert (
            db.execute(
                "UPDATE rev_campaigns SET created_at=? WHERE tenant='jc' AND creator='fde'",
                (old["created_at"],),
            ).rowcount
            == 4
        )
    rows = {row["id"]: row for row in ok(fde.get(path))["items"]}
    assert set(rows) == {*chain, sibling["id"]}
    assert list(rows) == [sibling["id"], *reversed(chain)]
    assert "reissued_from" not in rows[sibling["id"]]
    assert "reissued_to" not in rows[sibling["id"]]
    for i, cid in enumerate(chain):
        row = rows[cid]
        assert row["items"][0]["revision"] == i + 1
        assert row.get("reissued_to") == (chain[i + 1] if i < 2 else None)
        assert row.get("reissued_from") == (chain[i - 1] if i else None)
        assert bool(row["revoked_at"]) == (i < 2)
    assert work(fde)["pending"] == new["required"] + sibling["required"]
    assert not ok(colleague.get(path))["items"]
    with client_for(app, tenant="hl") as other:
        assert not ok(other.get(path))["items"]
    hold_out_family(app, "MC-01")
    assert ok(fde.get(path))["items"] == [rows[sibling["id"]]]
