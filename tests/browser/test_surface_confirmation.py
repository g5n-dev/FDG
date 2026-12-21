"""Human confirmation must match the visible card, even after stale network replies."""

import json

import pytest
from playwright.sync_api import expect

from fdg.core import connect
from tests.browser.test_cap_browser import button, fits, go, save
from tests.next.test_optimization_evidence import screenshot
from tests.test_capabilities import sample

CONFIRM = "确认创建问题单"
DRAFT = "核对预约当时的可见状态，保留人工判断。"
KNOWN = "已提供对话及业务资料"
LIMITED = "仅可核对输入输出"


def prepare(page, url, ref="R7-001"):
    go(page, url, "connections", "数据接入与工具")
    page.locator("#cap-source select[name=target]").select_option("booking")
    page.get_by_label("数据内容").fill(
        json.dumps([sample(ref, user="请预约下周")], ensure_ascii=False)
    )
    button(page, "探测字段").click()
    expect(page.locator("#cap-preview")).to_contain_text("1 条误报")
    with page.expect_response("**/imports/commit") as reply:
        save(page)
    sid = reply.value.json()["first_sample"]
    go(page, url, "ai", "AI 委托")
    page.locator("#propose select[name=sample_id]").select_option(sid)
    with page.expect_response("**/api/agent/invoke") as create:
        button(page, "生成受控界面").click()
    surface = create.value.json()["id"]
    expect(page.locator("#surface form")).to_contain_text(KNOWN)
    return sid, surface


def revoke(tmp_path):
    with connect(tmp_path / "browser.sqlite3", write=True) as db:
        assert (
            db.execute(
                "UPDATE targets SET mode='io' WHERE id='booking' AND tenant='jc' AND mode='full'"
            ).rowcount
            == 1
        )


def cases(tmp_path, sid):
    with connect(tmp_path / "browser.sqlite3") as db:
        return [
            tuple(r)
            for r in db.execute(
                "SELECT id,reason FROM cases WHERE tenant='jc' AND sample_id=?", (sid,)
            )
        ]


@pytest.mark.parametrize("width", [390, 1440])
def test_late_surface_requires_new_human_confirmation(
    logged_page, fdg_url, tmp_path, width
):
    page = logged_page(width=width)
    sid, surface = prepare(page, fdg_url)
    peer = logged_page(width=width)
    path = fdg_url + "/api/surfaces/" + surface
    old = page.request.get(path, headers={"X-Tenant": "jc"})
    assert old.ok and KNOWN in old.text()
    revoke(tmp_path)
    # Deliver a previously valid read after an independent session already sees the downgrade.
    peer.goto(fdg_url + "/#ai/" + surface)
    expect(peer.locator("#surface form")).to_contain_text(LIMITED)
    page.route(path, lambda route: route.fulfill(response=old), times=1)
    page.reload()
    expect(page.locator("#surface form")).to_contain_text(KNOWN)
    reason = page.get_by_label("问题依据")
    reason.fill(DRAFT)
    posts = []
    page.on(
        "request",
        lambda req: (
            posts.append(req.post_data_json["action"]["context"]["operationId"])
            if req.url == path + "/actions"
            else None
        ),
    )
    with page.expect_response(path + "/actions") as failed:
        button(page, CONFIRM).click()
    assert failed.value.status == 409
    assert not cases(tmp_path, sid)
    expect(page.locator("#surface form")).to_contain_text(LIMITED, timeout=2000)
    expect(page.locator("#surface")).not_to_contain_text(KNOWN)
    expect(page.locator("#surface")).to_contain_text("重新核对")
    expect(reason).to_have_value(DRAFT)
    assert len(posts) == 1
    fits(page)
    screenshot(page, "round7-ui-downgraded-" + str(width))
    with page.expect_response(path + "/actions") as done:
        button(page, CONFIRM).click()
    assert done.value.ok and len(posts) == 2 and posts[0] != posts[1]
    cid = done.value.json()["case_id"]
    expect(page.locator("#surface")).to_contain_text("问题单已创建")
    page.reload()
    expect(page.locator("#surface a[href='#cases/" + cid + "']")).to_be_visible()
    expect(button(page, CONFIRM)).to_have_count(0)
    assert cases(tmp_path, sid) == [(cid, DRAFT)]
    page.locator("#surface a[href='#cases/" + cid + "']").click()
    expect(page.locator(".wb-view")).to_contain_text(DRAFT)
    fits(page)


def test_missing_action_reply_recovers_receipt_without_a_second_write(
    logged_page, fdg_url, tmp_path
):
    page = logged_page(width=390)
    sid, surface = prepare(page, fdg_url)
    path = fdg_url + "/api/surfaces/" + surface
    committed = []

    def lost(route):
        real = route.fetch()
        assert real.ok
        committed.append(real.json()["case_id"])
        route.fulfill(status=503, json={"detail": "模拟提交后丢失响应"})

    page.route(path + "/actions", lost)
    page.get_by_label("问题依据").fill(DRAFT)
    button(page, CONFIRM).click()
    expect(page.locator("#surface")).to_contain_text("问题单已创建", timeout=2200)
    assert len(committed) == 1 and cases(tmp_path, sid) == [(committed[0], DRAFT)]
    expect(button(page, CONFIRM)).to_have_count(0)
    expect(
        page.locator("#surface a[href='#cases/" + committed[0] + "']")
    ).to_be_visible()
    fits(page)


def test_failed_confirmation_and_recheck_retain_draft_but_clear_stale_facts(
    logged_page, fdg_url, tmp_path
):
    page = logged_page(width=390)
    sid, surface = prepare(page, fdg_url)
    path = fdg_url + "/api/surfaces/" + surface
    calls = []

    def unavailable(route):
        calls.append(route.request.method)
        route.fulfill(status=503, json={"detail": "合成网络中断"})

    page.route(path + "/actions", unavailable, times=1)
    page.route(path, unavailable, times=1)
    page.get_by_label("问题依据").fill(DRAFT)
    button(page, CONFIRM).click()
    recover = button(page, "重新核对状态")
    expect(recover).to_be_visible(timeout=2200)
    expect(page.locator("#surface")).not_to_contain_text(KNOWN)
    expect(button(page, CONFIRM)).to_have_count(0)
    assert calls == ["POST", "GET"] and not cases(tmp_path, sid)
    screenshot(page, "round7-ui-recover-390")
    recover.click()
    expect(page.get_by_label("问题依据")).to_have_value(DRAFT)
    expect(page.locator("#surface form")).to_contain_text(KNOWN)
    assert not cases(tmp_path, sid)
    button(page, CONFIRM).click()
    expect(page.locator("#surface")).to_contain_text("问题单已创建")
    assert len(cases(tmp_path, sid)) == 1


def test_unrelated_receipt_never_asserts_completion(logged_page, fdg_url, tmp_path):
    page = logged_page(width=390)
    sid, surface = prepare(page, fdg_url)
    path = fdg_url + "/api/surfaces/" + surface
    unrelated = {
        "case_id": "BC_wrong",
        "message": {
            "version": "1.0",
            "updateDataModel": {
                "surfaceId": surface,
                "path": "/receipt",
                "value": {"status": "created", "id": "BC_unrelated"},
            },
        },
    }
    page.route(
        path + "/actions", lambda r: r.fulfill(status=200, json=unrelated), times=1
    )
    page.get_by_label("问题依据").fill(DRAFT)
    with page.expect_response(path + "/actions") as sent:
        button(page, CONFIRM).click()
    assert sent.value.ok
    expect(page.locator("#surface")).to_contain_text("重新核对", timeout=1800)
    expect(page.locator("#surface")).not_to_contain_text("问题单已创建")
    expect(page.get_by_label("问题依据")).to_have_value(DRAFT)
    assert not cases(tmp_path, sid)


def test_another_surface_read_cannot_replace_requested_card(logged_page, fdg_url):
    page = logged_page(width=390)
    _, first = prepare(page, fdg_url, "R7-OLD")
    old = page.request.get(
        fdg_url + "/api/surfaces/" + first, headers={"X-Tenant": "jc"}
    )
    assert old.ok
    _, second = prepare(page, fdg_url, "R7-NEW")
    assert first != second
    page.route(
        fdg_url + "/api/surfaces/" + second, lambda r: r.fulfill(response=old), times=1
    )
    page.reload()
    expect(page.locator(".wb-view")).to_contain_text("与当前任务不符", timeout=2200)
    expect(button(page, CONFIRM)).to_have_count(0)
    expect(page.locator(".wb-view")).not_to_contain_text("R7-OLD")


def test_revoked_delegate_warns_before_independent_review(
    logged_page, fdg_url, tmp_path
):
    import httpx

    page = logged_page(width=390)
    sid, _ = prepare(page, fdg_url)
    session = page.request.get(fdg_url + "/api/session").json()
    headers = {"X-CSRF-Token": session["csrf"], "X-Tenant": session["user"]["tenant"]}
    grant = page.request.post(
        fdg_url + "/api/delegates",
        headers=headers,
        data={"name": "合成演练委托", "hours": 1, "scopes": ["surface.propose"]},
    )
    assert grant.ok
    delegate = grant.json()
    with httpx.Client(
        base_url=fdg_url,
        trust_env=False,
        headers={"Authorization": "Bearer " + delegate["key"]},
    ) as bot:
        proposed = bot.post(
            "/api/agent/invoke",
            json={
                "operation_id": "scope_recheck_01",
                "tool": "surface.propose",
                "arguments": {"sample_id": sid},
            },
        )
        assert proposed.status_code == 200
        surface = proposed.json()["id"]
    page.goto(fdg_url + "/#ai/" + surface)
    expect(page.locator("#surface form")).to_contain_text(KNOWN)
    page.get_by_label("问题依据").fill(DRAFT)
    assert page.request.delete(
        fdg_url + "/api/delegates/" + delegate["id"], headers=headers
    ).ok
    with page.expect_response("**/api/surfaces/" + surface + "/actions") as failed:
        button(page, CONFIRM).click()
    assert failed.value.status == 409
    expect(page.locator("#surface")).to_contain_text("原委托已失效")
    expect(page.locator(".wb-table")).to_contain_text("已撤销", timeout=1200)
    expect(button(page, "撤销授权")).to_have_count(0)
    expect(page.get_by_label("问题依据")).to_have_value(DRAFT)
    assert not cases(tmp_path, sid)
    fits(page)
    screenshot(page, "round7-ui-revoked-delegate-390")
    button(page, CONFIRM).click()
    expect(page.locator("#surface")).to_contain_text("问题单已创建")
    expect(page.locator("#surface")).not_to_contain_text("原委托已失效")
    assert len(cases(tmp_path, sid)) == 1


def test_surface_keeps_original_selection_and_links_after_confirmation(
    logged_page, fdg_url, tmp_path
):
    page = logged_page(width=390)
    sid, surface = prepare(page, fdg_url)
    assert page.url.endswith("#ai/" + surface)
    expect(page.locator("#propose select[name=sample_id]")).to_have_value(
        sid, timeout=1200
    )
    page.get_by_label("问题依据").fill(DRAFT)
    button(page, CONFIRM).click()
    expect(page.locator("#surface")).to_contain_text("问题单已创建")
    expect(page.locator("#surface a[href='#samples/" + sid + "']")).to_be_visible(
        timeout=1200
    )
    rows = cases(tmp_path, sid)
    assert len(rows) == 1 and rows[0][1] == DRAFT
    expect(page.locator("#surface a[href='#cases/" + rows[0][0] + "']")).to_be_visible()
    page.reload()
    expect(page.locator("#propose select[name=sample_id]")).to_have_value(sid)
    expect(button(page, CONFIRM)).to_have_count(0)
    fits(page)
