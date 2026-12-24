"""Same request number from two environments must remain independently identifiable."""

import pytest
from playwright.sync_api import expect

from tests.browser.test_cap_browser import go
from tests.browser.test_opt_browser import fits
from tests.next.test_optimization_evidence import screenshot
from tests.test_capabilities import PENDING, request_body, sample


def sources(page, url):
    session = page.request.get(url + "/api/session").json()
    headers = {"X-Tenant": "jc", "X-CSRF-Token": session["csrf"]}
    base = url + "/api/capabilities/imports/"
    batches = []
    for env, rid in (
        ("test", "UI-SAME"),
        ("production", "UI-SAME"),
        ("production", "UI-SEPARATE"),
    ):
        payload = request_body(
            sample(
                rid,
                user="合成预约",
                environment=env,
                target_instance_id="booking",
                rule_id="UI-SCOPE",
                events=[dict(PENDING, environment=env)],
            )
        )
        preview = page.request.post(base + "preview", data=payload, headers=headers)
        assert preview.ok and "preview_digest" in preview.json(), preview.text()
        body = dict(
            payload,
            preview_digest=preview.json()["preview_digest"],
            confirmed_mapping=True,
        )
        batch = page.request.post(base + "commit", data=body, headers=headers)
        assert batch.ok, batch.text()
        batches.append(batch.json())
    return batches


def test_rule_impact_scopes_can_be_reconciled_in_graph(logged_page, fdg_url):
    page = logged_page(width=1440)
    batches = sources(page, fdg_url)
    # The workspace mounts before the graph and catalog have both loaded.
    # Match the selected sample too: both environments use the same request ID.
    go(page, fdg_url, "ontology/batch/" + batches[1]["id"], "证据关系")
    selected = page.locator("[name=selected]")
    expect(selected).to_have_value(batches[1]["first_sample"])
    page.locator('[data-node="rule"]').click()
    impact = page.locator("[data-impact]")
    expect(impact).to_contain_text("本批次 1 笔")
    expect(impact).to_contain_text("同实例同环境 2 笔")
    expect(impact).to_contain_text("全局 3 笔")
    expect(impact.locator("tbody tr")).to_have_count(3)
    expect(impact).to_contain_text("production")
    expect(impact).to_contain_text("test")
    fits(page)
    screenshot(page, "round4-graph-scopes")
    page.set_viewport_size({"width": 390, "height": 844})
    fits(page)
    go(page, fdg_url, "ontology/" + batches[0]["first_sample"], "证据关系")
    expect(selected).to_have_value(batches[0]["first_sample"])
    page.locator('[data-node="rule"]').click()
    expect(impact).to_contain_text("同实例同环境 1 笔")
    expect(impact).not_to_contain_text("本批次 1 笔")


@pytest.mark.parametrize("automated", [False, True])
def test_cross_scope_comparison_is_explicit_and_read_only(
    logged_page, fdg_url, automated
):
    page = logged_page(width=390 if automated else 1440)
    batches = sources(page, fdg_url)
    if automated:
        go(page, fdg_url, "automation", "开发样本")
    else:
        page.goto(fdg_url + "/#optimization/new")
    compare = page.get_by_label("跨来源只读比较", exact=True)
    expect(compare).not_to_be_checked()
    if not automated:
        expect(page.locator("[data-plan] button[type=submit]")).to_be_disabled()
    compare.check()
    if automated:
        page.get_by_role("button", name="清空", exact=True).click()
    else:
        page.locator("[data-all]").uncheck()
    for row in batches[:2]:
        page.locator('[data-scope-sample="' + row["first_sample"] + '"]').check()
    expect(page.locator("[data-scope-sample]:checked")).to_have_count(2)
    fits(page)
    path = "**/api/optimization/automated-runs" if automated else "**/api/optimization"
    with page.expect_response(path) as reply:
        page.get_by_role("button", name="生成只读比较", exact=True).click()
    assert reply.value.ok, reply.value.text()
    run = reply.value.json()
    assert (
        run["state"] == "handoff"
        and run["config"]["compare_only"]
        and not run.get("automation")
    )
    info = page.locator("[data-source-scopes]")
    expect(info).to_contain_text("仅供比较")
    expect(info).to_contain_text("production")
    expect(info).to_contain_text("test")
    expect(page.get_by_text("查看审批与实验", exact=True)).to_have_count(0)
    expect(
        page.locator("[data-opt=gate], [data-opt=search], [data-opt=approve]")
    ).to_have_count(0)
    fits(page)
    screenshot(page, "round4-compare-" + ("auto" if automated else "manual"))

    scopes = run["source_scopes"]
    assert len(scopes) == 2 and sorted(x["count"] for x in scopes) == [1, 1]
    for index, scope in enumerate(scopes):
        assert scope["sample_ids"] == [
            batches[0 if scope["environment"] == "test" else 1]["first_sample"]
        ]
        info.get_by_role("link", name="按此来源新建", exact=True).nth(index).click()
        expect(page.locator("[data-scope-sample]:checked")).to_have_count(1)
        expect(page.locator("[data-scope-sample]:checked")).to_have_value(
            scope["sample_ids"][0]
        )
        expect(page.get_by_label("跨来源只读比较", exact=True)).not_to_be_checked()
        expect(page.locator("[data-plan] button[type=submit]")).to_be_enabled()
        page.goto(
            fdg_url + ("/#automation/" if automated else "/#optimization/") + run["id"]
        )
        expect(info).to_contain_text("仅供比较")


def test_rule_impact_pages_reconcile_without_losing_batch(logged_page, fdg_url):
    page = logged_page(width=390)
    session = page.request.get(fdg_url + "/api/session").json()
    headers = {"X-Tenant": "jc", "X-CSRF-Token": session["csrf"]}
    base = fdg_url + "/api/capabilities/imports/"
    payload = request_body(
        *(
            sample(f"UI-PAGE-{i:02d}", user="合成", rule_id="UI-MANY", events=[PENDING])
            for i in range(21)
        )
    )
    preview = page.request.post(base + "preview", data=payload, headers=headers)
    assert preview.ok
    batch = page.request.post(
        base + "commit",
        data=dict(
            payload,
            preview_digest=preview.json()["preview_digest"],
            confirmed_mapping=True,
        ),
        headers=headers,
    )
    assert batch.ok
    batch_id = batch.json()["id"]
    go(page, fdg_url, "ontology/batch/" + batch_id, "证据关系")
    expect(page.locator("[name=batch]")).to_have_value(batch_id)
    page.locator('[data-node="rule"]').click()
    section = page.locator("[data-impact]")
    links = section.locator("tbody a")
    expect(links).to_have_count(20)
    first = links.all_text_contents()
    section.get_by_role("button", name="下一页").click()
    expect(links).to_have_count(1)
    assert sorted(first + links.all_text_contents()) == [
        f"UI-PAGE-{i:02d}" for i in range(21)
    ]
    expect(section).to_contain_text("本批次 21 笔")
    fits(page)
    section.get_by_role("button", name="上一页").click()
    expect(links).to_have_count(20)
    assert links.all_text_contents() == first


def test_compare_mode_never_expands_a_frozen_selection(logged_page, fdg_url):
    page = logged_page(width=390)
    batches = sources(page, fdg_url)
    # Wait for the actual workspace to mount before selecting an imported
    # batch. The initial hash can change during the session recheck.
    go(page, fdg_url, "automation", "开发样本")
    source = page.get_by_label("样本来源", exact=True)
    expect(
        source.get_by_role("option", name=batches[0]["id"], exact=True)
    ).to_have_count(1)
    source.select_option(batches[0]["id"])
    chosen = page.locator("[data-scope-sample]:checked")
    expect(chosen).to_have_count(1)
    expect(chosen).to_have_attribute("data-scope-sample", batches[0]["first_sample"])
    control = page.get_by_label("跨来源只读比较", exact=True)
    control.check()
    expect(chosen).to_have_count(1)
    expect(chosen).to_have_attribute("data-scope-sample", batches[0]["first_sample"])
    page.locator('[data-scope-sample="' + batches[1]["first_sample"] + '"]').check()
    expect(chosen).to_have_count(2)
    control.uncheck()
    expect(chosen).to_have_count(1)
    expect(chosen).to_have_attribute("data-scope-sample", batches[0]["first_sample"])
    page.get_by_role("button", name="清空", exact=True).click()
    control.check()
    expect(chosen).to_have_count(0)
    expect(page.get_by_role("button", name="生成只读比较", exact=True)).to_be_disabled()


@pytest.mark.parametrize("automated", [True, False])
def test_access_loss_is_not_mislabeled_as_holdout(
    logged_page, fdg_url, tmp_path, automated
):
    import sqlite3

    page = logged_page(width=390 if automated else 1440)
    batch = sources(page, fdg_url)[0]
    session = page.request.get(fdg_url + "/api/session").json()
    headers = {"X-Tenant": "jc", "X-CSRF-Token": session["csrf"]}
    api = fdg_url + "/api/optimization"
    created = page.request.post(
        api, data={"sample_ids": [batch["first_sample"]]}, headers=headers
    )
    assert created.ok, created.text()
    rid = created.json()["id"]
    with sqlite3.connect(tmp_path / "browser.sqlite3") as db:
        assert (
            db.execute(
                "UPDATE targets SET mode='io' WHERE id='booking' AND tenant='jc'"
            ).rowcount
            == 1
        )
    before = page.request.get(api + "/" + rid, headers=headers)
    assert before.ok and before.json()["restricted"] and "snapshot" not in before.json()
    page.goto(fdg_url + ("/#automation/" if automated else "/#optimization/") + rid)
    expect(page.get_by_role("button", name="停止任务", exact=True)).to_be_visible()
    text = page.locator("body").inner_text()
    assert "来源授权" in text and "划入留出集" not in text and "UI-SAME" not in text
    fits(page)
    screenshot(page, "round4-access-" + ("auto" if automated else "manual"))
