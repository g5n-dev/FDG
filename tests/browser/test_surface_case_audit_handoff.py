"""After a competing confirmation, continue explicitly on the existing case."""

import json

import pytest
from playwright.sync_api import expect

from fdg.core import connect
from tests.browser.test_cap_browser import button, go
from tests.browser.test_case_verification_handoff import move
from tests.browser.test_surface_confirmation import CONFIRM, DRAFT, prepare
from tests.browser.test_surface_receipt_handoff import ALTERNATE, MODE, OUT, capture
from tests.test_dashboard_review_closure import add_manager


@pytest.mark.parametrize("width", [390, 1440])
def test_rejected_explanation_enters_history_only_as_deliberate_followup(
    logged_page, fdg_url, tmp_path, width
):
    path = tmp_path / "browser.sqlite3"
    with connect(path, write=True) as db:
        add_manager(db)
    creator = logged_page(width=width)
    sid, ident = prepare(creator, fdg_url, "CARRY-1703")
    peer = logged_page("second-fde", width=width)
    peer.goto(fdg_url + "/#ai/" + ident)
    peer.get_by_label("问题依据").fill(ALTERNATE)
    creator.get_by_label("问题依据").fill(DRAFT)
    endpoint = fdg_url + "/api/surfaces/" + ident
    with creator.expect_response(endpoint + "/receipt") as response:
        button(creator, CONFIRM).click()
    initial = response.value.json()
    assert initial["status"] == "recorded" and initial["sample_id"] == sid
    cid = initial["case_id"]
    with peer.expect_response(endpoint + "/receipt") as result:
        button(peer, CONFIRM).click()
    conflict = result.value.json()
    assert conflict["status"] == "by_other" and conflict["case_id"] == cid
    text = peer.get_by_label("未写入的问题依据").input_value()
    assert text == ALTERNATE
    peer.locator(f"#surface a[href='#cases/{cid}']").click()
    expect(peer.locator(".wb-view")).to_contain_text(DRAFT)
    expect(peer.locator(".wb-view")).not_to_contain_text(text)
    with connect(path) as db:
        assert (
            db.execute(
                "SELECT count(*) FROM case_updates WHERE tenant='jc' AND case_id=?",
                (cid,),
            ).fetchone()[0]
            == 1
        )
    move(peer, cid, "转为诊断中", text)
    go(peer, fdg_url, "audit", "操作审计")
    peer.locator("input[name=q]").fill(cid)
    with peer.expect_response("**/api/audit?*") as audit:
        button(peer, "搜索").click()
    assert (
        audit.value.ok
        and DRAFT not in audit.value.text()
        and text not in audit.value.text()
    )
    links = peer.locator(f"#auditRows a[href='#cases/{cid}']")
    expect(links).to_have_count(2)
    links.first.click()
    expect(peer.locator(".wb-view")).to_contain_text(text)
    peer.reload()
    expect(peer.locator(".wb-view")).to_contain_text(text)
    expect(peer.locator(".wb-view")).to_contain_text(DRAFT)
    capture(peer, "followup", width)
    with connect(path) as db:
        history = [
            list(row)
            for row in db.execute(
                "SELECT version,state,actor,note FROM case_updates WHERE case_id=? AND tenant='jc' ORDER BY version",
                (cid,),
            )
        ]
        assert history == [
            [1, "new", "fde", DRAFT],
            [2, "diagnosis", "second-fde", text],
        ]
        assert (
            db.execute(
                "SELECT count(*) FROM cases WHERE tenant='jc' AND sample_id=?", (sid,)
            ).fetchone()[0]
            == 1
        )
        assert (
            db.execute(
                "SELECT count(*) FROM agent_ops WHERE tenant='jc' AND caller='surface' AND op=?",
                (ident,),
            ).fetchone()[0]
            == 1
        )
    stats = peer.request.get(
        fdg_url + "/api/dashboard", headers={"X-Tenant": "jc"}
    ).json()
    assert [c["id"] for c in stats["cases"]] == [cid]
    opened = next(t["open"] for t in stats["portfolio"] if t["id"] == "jc")
    assert opened == 1
    creator.reload()
    expect(creator.locator(f"#surface a[href='#cases/{cid}']")).to_be_visible()
    (OUT / f"round17-surface-{MODE}-carry-{width}.json").write_text(
        json.dumps(
            dict(
                tenant="jc",
                sample=sid,
                source_revision=initial["source_revision"],
                surface=ident,
                case=cid,
                first=initial["status"],
                second=conflict["status"],
                history=[h[:3] for h in history],
                open_cases=opened,
                audit_links=2,
                audit_includes_note=False,
            ),
            indent=2,
        )
    )
