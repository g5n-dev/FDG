"""Reopen an interrupted registration after the originating tabs closed."""

import json

import pytest
from playwright.sync_api import expect

from fdg.core import connect
from tests.browser.test_cap_browser import button, fits
from tests.browser.test_manual_case_handoff import MODE, OUT, compose


def fill(page, title):
    page.locator("[name=title]").fill(title)
    page.locator("[name=reason]").fill("核实办理进展 " + title)


def interrupted(page, base, count):
    tabs = [page] + [page.context.new_page() for _ in range(count - 1)]
    forms = []
    url = base + "/api/cases"

    def hold(route):
        forms.append(route.request.post_data_json)
        route.fulfill(status=503, json={"detail": "写入延迟"})

    for tab, title in zip(tabs, ["合成日期改期", "合成退款进度"]):
        compose(tab, base)
        expect(button(tab, "创建问题单")).to_be_enabled()
        fill(tab, title)
        tab.route(url, hold)
        tab.route(
            url + "/creation-receipt",
            lambda route: route.fulfill(status=503, json={"detail": "核对中断"}),
        )
    for tab in tabs:
        button(tab, "创建问题单").click()
        expect(button(tab, "核对建单回执")).to_be_visible()
    assert len(forms) == len({x["operation_id"] for x in forms}) == count
    opened = page.context.new_page()
    opened.set_default_timeout(5000)
    for tab in tabs:
        op = forms[tabs.index(tab)]["operation_id"]
        expect(tab.locator("form .err")).to_contain_text(op[:8])
        tab.close()
    compose(opened, base)
    expect(opened.locator("form .err").filter(has_text="未")).to_be_visible()
    return opened, forms


@pytest.mark.parametrize("width", [390, 1440])
@pytest.mark.parametrize("scenario", ["same", "different", "unreadable", "independent"])
def test_reopened_manual_registration_keeps_late_and_current_intents_separate(
    logged_page, fdg_url, tmp_path, width, scenario
):
    count = 2 if scenario in ("same", "independent") else 1
    page, forms = interrupted(logged_page(width=width), fdg_url, count)
    old = forms[-1]
    title = old["title"] if scenario == "same" else "核实另一笔差价"
    other = scenario == "independent"
    url = fdg_url + "/api/cases"
    sent = []
    proofs = []
    reply = []

    def late(route):
        if route.request.method != "POST":
            return route.continue_()
        body = route.request.post_data_json
        if not sent:
            original = route.fetch(post_data=old)
            assert original.ok
            reply.append(original.json())
        actual = route.fetch()
        sent.append((actual.status, body))
        if scenario == "unreadable" and len(sent) == 1:
            return route.fulfill(status=408, json={"detail": "原响应未收到"})
        route.fulfill(response=actual)

    def read(route):
        checked = route.fetch()
        assert checked.ok
        result = checked.json()
        proofs.append(result)
        if scenario == "unreadable" and len(proofs) == 1:
            result.pop("draft_matches")
            return route.fulfill(json=result)
        route.fulfill(response=checked)

    page.route(url, late)
    page.route(url + "/creation-receipt", read)
    choices = [button(page, "继续登记 " + form["operation_id"][:8]) for form in forms]
    for choice in choices:
        expect(choice).to_be_visible()
    assert not sent
    fits(page)
    (button(page, "另建新诉求") if other else choices[-1]).click()
    fill(page, title)
    button(page, "创建问题单").click()
    alert = page.locator("form .err")
    if scenario == "unreadable":
        expect(button(page, "核对建单回执")).to_be_visible()
        expect(page.locator("[name=reason]")).to_have_value("核实办理进展 " + title)
        button(page, "核对建单回执").click()
    evidence = OUT / f"round25-reentry-{MODE}-{scenario}-{width}"
    OUT.mkdir(exist_ok=True, parents=True)
    if scenario in ("different", "unreadable"):
        expect(alert).to_contain_text("当前填写的内容尚未登记")
        expect(button(page, "查看问题单 " + reply[0]["id"])).to_be_visible()
        assert (
            len(sent) == 1
            and sent[0][0] == 409
            and proofs[-1]["draft_matches"] is False
        )
        assert len(proofs) == (2 if scenario == "unreadable" else 1)
        expect(page.locator("[name=title]")).to_have_value(title)
        expect(page.locator("[name=reason]")).to_have_value("核实办理进展 " + title)
        fits(page)
        page.screenshot(
            path=evidence.with_name(evidence.name + "-conflict.png"),
            animations="disabled",
        )
        button(page, "另建新诉求").click()
        button(page, "创建问题单").click()
    expect(page.get_by_role("heading", name=title, exact=True)).to_be_visible()
    expected = 1 if scenario == "same" else 2
    assert len(sent) == (2 if scenario in ("different", "unreadable") else 1)
    assert (sent[0][1]["operation_id"] == old["operation_id"]) is (not other)
    assert (sent[-1][1]["operation_id"] == old["operation_id"]) is (scenario == "same")
    assert sent[-1][0] == 200
    page.reload()
    expect(page.get_by_role("heading", name=title, exact=True)).to_be_visible()
    with connect(tmp_path / "browser.sqlite3") as db:
        rows = db.execute(
            "SELECT title,id,version,state FROM cases WHERE tenant='jc' AND sample_id='MC-01'"
        ).fetchall()
        assert len(rows) == expected
        by_title = {r[0]: r[1] for r in rows}
        assert by_title[old["title"]] == reply[0]["id"]
        assert page.url.endswith("#cases/" + by_title[title])
        assert all(tuple(r)[2:] == (1, "new") for r in rows)
        assert (
            db.execute(
                "SELECT count(*) FROM events WHERE action='case.create'"
            ).fetchone()[0]
            == expected
        )
        assert db.execute("SELECT count(*) FROM case_updates").fetchone()[0] == expected
    dashboard = page.request.get(
        fdg_url + "/api/dashboard", headers={"X-Tenant": "jc"}
    ).json()
    assert (
        next(t for t in dashboard["portfolio"] if t["id"] == "jc")["open"] == expected
    )
    storage = page.evaluate("JSON.stringify([sessionStorage,localStorage])")
    assert all(
        value not in storage for value in [title, old["title"], "MC-01", "核实办理进展"]
    )
    assert (forms[0]["operation_id"] in storage) == (count == 2)
    if other:
        # A new intent cannot acknowledge an unrelated late receipt for us.
        assert old["operation_id"] in storage
        page.unroute(url + "/creation-receipt", read)
        compose(page, fdg_url)
        expect(choices[0]).to_be_visible()
        expect(choices[-1]).to_have_count(0)
        button(page, "查看问题单 " + reply[0]["id"]).click()
        expect(
            page.get_by_role("heading", name=old["title"], exact=True)
        ).to_be_visible()
        assert page.url.endswith("#cases/" + reply[0]["id"]) and len(sent) == 1
        storage = page.evaluate("JSON.stringify([sessionStorage,localStorage])")
        assert forms[0]["operation_id"] in storage
    assert old["operation_id"] not in storage
    fits(page)
    page.screenshot(path=evidence.with_suffix(".png"), animations="disabled")
    evidence.with_suffix(".json").write_text(
        json.dumps(
            dict(
                scenario=scenario,
                original=reply[0]["id"],
                current=by_title[title],
                tenant="jc",
                sample="MC-01",
                revision=1,
                history=expected,
                audit=expected,
                open=expected,
                unexpected_writes=0,
                submitted_statuses=[x[0] for x in sent],
                receipt_reads=len(proofs),
                other_pending=count - 1,
            ),
            indent=2,
        )
    )
