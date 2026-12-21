"""Reproduce six product gaps, using disposable fixtures and loopback Chromium only.

Run from the FDG root after make build and installing the test browser with
.venv/bin/python -m playwright install chromium --only-shell

.venv/bin/python -B manual/intent-audit/probe_experience.py > manual/intent-audit/experience.json

No live workspace or customer data is read. The browser stops at preview. The
API checks run on separate disposable applications. A zero exit status means
the observations were collected. Inspect the observations for acceptance.
"""

import json
import os
import socket
import sys
import time
from contextlib import contextmanager
from pathlib import Path
from threading import Thread

import uvicorn
from fastapi.testclient import TestClient
from playwright.sync_api import expect, sync_playwright

ROOT = Path(__file__).resolve().parents[2]
sys.dont_write_bytecode = True
sys.path.insert(0, str(ROOT))
for key in tuple(os.environ):
    if key.startswith("FDG_") and key != "FDG_VERIFY_BUILD":
        del os.environ[key]
os.environ["FDG_FRONTEND"] = "next"

from tests.support import client_for, fresh_app
from tests.test_compare_surface import ACTIONS, action
from tests.test_cross_flow import launch
from tests.test_reviews import first_task, publish, submit_all


@contextmanager
def isolated():
    app = fresh_app()
    try:
        yield app
    finally:
        app.state.tmpdir.cleanup()


@contextmanager
def loopback(app):
    with socket.socket(socket.AF_INET, socket.SOCK_STREAM) as sock:
        sock.bind(("127.0.0.1", 0))
        port = sock.getsockname()[1]
        config = uvicorn.Config(
            app,
            host="127.0.0.1",
            port=port,
            access_log=False,
            log_level="error",
            ws="none",
        )
        server = uvicorn.Server(config)
        thread = Thread(target=server.run, kwargs={"sockets": [sock]}, daemon=True)
        thread.start()
        try:
            deadline = time.monotonic() + 12
            while (
                not server.started and thread.is_alive() and time.monotonic() < deadline
            ):
                time.sleep(0.02)
            if not server.started:
                raise RuntimeError("Loopback server unavailable")
            yield f"http://127.0.0.1:{port}"
        finally:
            server.should_exit = True
            thread.join(12)
            if thread.is_alive():
                raise RuntimeError("Loopback server did not stop")


def read(response):
    if not 200 <= response.status_code < 300:
        raise RuntimeError(f"Unexpected test response {response.status_code}")
    return response.json()


def preview(page):
    btn = page.locator("[data-preview]")
    expect(btn).to_be_visible()
    count = page.locator("input[name=sample]:checked").count()
    if btn.is_disabled():
        return {"selected": count, "preview_enabled": False}, []
    with page.expect_response("**/api/reviews/preview") as sent:
        btn.click()
    result = sent.value
    samples = result.request.post_data_json["samples"]
    return {
        "selected": count,
        "preview_enabled": True,
        "submitted_for_preview": len(samples),
        "preview_http": result.status,
        "preview_has_only_generic_samples_error": result.status == 422
        and result.json().get("detail") == "请检查输入格式、取值与必填项。 samples",
    }, samples


def questionnaire_probe(app):
    # Add a distinct high-priority item sharing the below-threshold item's ID
    # prefix, plus 50 unrelated eligible records. Never submit an invitation.
    original = "MC-03"
    other = original + "-A"
    with app.state.connect(write=True) as db:
        for i in range(51):
            key = other if not i else f"fixture-{i:02d}"
            db.execute(
                """INSERT INTO samples
                   SELECT tenant,?, ?,turns,98,0.2,tags,chat,outputs,trace,
                     json_set(meta,'$.family',?,'$.request_id',?),revision,created_at
                   FROM samples WHERE tenant='jc' AND id='MC-01'""",
                (key, f"另一项合成业务 {i}", key, "fixture-request-" + key),
            )
    with loopback(app) as host, sync_playwright() as pw:
        browser = pw.chromium.launch(headless=True)
        try:
            page = browser.new_page(locale="zh-CN")
            page.set_default_timeout(12000)
            page.goto(host)
            page.get_by_label("账号", exact=True).fill("fde")
            page.get_by_label("密码", exact=True).fill("Fdg-test-2026!")
            page.get_by_role("button", name="登录").click()
            page.locator(".wb-view").wait_for()
            page.goto(host + "/#samples/" + original)
            go = page.get_by_role("link", name="发起问卷评测").first
            expect(go).to_have_attribute("href", "#reviews/" + original)
            go.click()
            single, submitted = preview(page)
            single.update(
                original_priority=74,
                threshold=80,
                unrelated_priority=98,
                silently_substituted_other_sample=submitted == [other],
            )
            # Force a new document, not just a hash change with an open modal.
            page.goto("about:blank")
            page.goto(host + "/#reviews")
            bulk, _ = preview(page)
            bulk["server_limit"] = 50
            with app.state.connect() as db:
                created = db.execute("SELECT count(*) FROM rev_campaigns").fetchone()[0]
            return {
                "detail_to_questionnaire": single,
                "bulk": bulk,
                "campaigns_created": created,
            }
        finally:
            browser.close()


def workflow_probe(app):
    fde = client_for(app)
    owner = client_for(app, "owner")
    expert = client_for(app, "expert1")
    visitor = TestClient(app)
    tasks = "/api/reviews/tasks"
    submission = read(fde.post(ACTIONS, json=action(fde)))
    review = {
        "sent_state": submission["receipt"]["status"],
        "special_pending": len(
            read(owner.get("/api/compare-surfaces/pending"))["items"]
        ),
        "ordinary_owner_inbox": len(read(owner.get(tasks))["items"]),
    }
    # The marker is a reserved-domain dummy email, never a person's details.
    marker = "probe-contact@example.invalid"
    previous = None
    followup = {}
    for index in range(2):
        nonce = read(fde.post("/api/samples/MC-01/service-link"))["token"]
        path = "/api/service/" + nonce
        if previous:
            followup["old_link_after_reissue_http"] = visitor.get(previous).status_code
        read(
            visitor.post(
                path,
                json={
                    "operation": f"fixture-operation-{index}",
                    "comment": "请帮我查询进度，测试邮箱 " + marker,
                    "followup": True,
                    "effort": "跳过",
                },
            )
        )
        previous = path
    cases = read(fde.get("/api/cases"))
    feedback = read(fde.get("/api/insights"))["feedback"]
    after = read(visitor.get(path))
    followup.update(
        issued_links=2,
        open_cases=sum(c["state"] != "closed" for c in cases),
        owned_by_visitor=sum(c["owner"] == "visitor" for c in cases),
        case_reason_contains_raw_synthetic_email=any(
            marker in c["reason"] for c in cases
        ),
        insights_contains_raw_synthetic_email=any(
            marker in r["comment"] for r in feedback
        ),
        customer_response_fields=sorted(after),
        customer_receipt_fields=sorted(after["receipt"]),
    )
    launch(fde)

    def counts():
        dashboard = read(fde.get("/api/dashboard"))["portfolio"]
        row = next(r for r in dashboard if r["id"] == "jc")
        return {
            "visible_samples": row["samples"],
            "visible_campaigns": len(read(fde.get("/api/reviews/campaigns"))["items"]),
            "dashboard_campaigns": row["campaigns"],
            "dashboard_pending": row["pending"],
            "expert_inbox": len(read(expert.get(tasks))["items"]),
        }

    old_invite = read(expert.get(tasks))["items"][0]["token"]
    prior = counts()
    # Deliberate data-partition transition, only inside this disposable fixture.
    with app.state.connect(write=True) as db:
        db.execute("""UPDATE samples SET meta=json_set(meta,'$.holdout',1)
                      WHERE tenant='jc' AND id='MC-01'""")
    invite = "/api/reviews/invite/" + old_invite
    holdout = {
        "before": prior,
        "after": counts(),
        "old_invite_http": expert.get(invite).status_code,
        "old_claim_http": expert.post(invite + "/claim").status_code,
    }
    return {"compare_review": review, "service_followup": followup, "holdout": holdout}


def stale_gold_probe(app, change_goal):
    """Inject a revision into the isolated database, not a live ingestion API.

    The control corrects the candidate's output but leaves the user's goal and
    evidence untouched. The second experiment changes the request and invalidates
    the exact frozen anchor. Both candidates answer Sunday.
    """
    fde = client_for(app)
    owner = client_for(app, "owner")
    campaign = publish(fde)
    submit_all(app, campaign)
    task = first_task(owner)
    read(
        owner.post(
            "/api/reviews/items/" + task["id"] + "/decision", json={"action": "freeze"}
        )
    )
    sample_path = "/api/samples/MC-01"
    gold = read(fde.get(sample_path))["gold"][0]
    anchor = gold["evidence"][0]
    case = read(
        fde.post(
            "/api/cases",
            json={
                "sample_id": "MC-01",
                "title": "预约日期错误",
                "reason": "根据第二轮确认用户目标",
            },
        )
    )
    with app.state.connect(write=True) as db:
        db.execute("""UPDATE samples SET revision=2,
                      trace=replace(trace,'周六','周日'), meta=replace(meta,'周六','周日'),
                      chat=json_set(chat,'$[5].text','周日上午九点，还未提交。')
                      WHERE tenant='jc' AND id='MC-01'""")
        if change_goal:
            db.execute("""UPDATE samples SET
                          chat=json_set(chat,'$[2].text','改到周一，不要周日。',
                                             '$[6].text','我要的是周一。')
                          WHERE tenant='jc' AND id='MC-01'""")
    current = read(fde.get(sample_path))["sample"]
    source = current["chat"][int(anchor["key"][1:])]["text"]
    observed = {
        "frozen_gold_revision": gold["revision"],
        "gold_source_revision": anchor["source_revision"],
        "current_source_revision": current["revision"],
        "old_anchor_matches_current_text": source[anchor["start"] : anchor["end"]]
        == anchor["quote"],
        "customer_goal": "周一" if change_goal else "周日",
        "gold_day": gold["expectation"]["日期"],
        "candidate_day": "周日",
    }
    evaluation = fde.post(
        sample_path + "/evaluate",
        json={
            "gold_version": gold["revision"],
            "sample_revision": current["revision"],
            "mode": "full",
        },
    )
    observed["evaluation_http"] = evaluation.status_code
    if evaluation.status_code == 200:
        report = evaluation.json()["report"]
        observed["passed"] = report["passed"]
        observed["total"] = report["total"]
    for version, state in enumerate(("diagnosis", "verification", "closed"), 1):
        response = fde.post(
            "/api/cases/" + case["id"],
            json={"state": state, "version": version, "note": "回看复验报告。"},
        )
        observed[state + "_http"] = response.status_code
        if response.status_code != 200:
            break
    observed["case_state"] = read(fde.get("/api/cases"))[0]["state"]
    return observed


if __name__ == "__main__":
    export = "out-verify" if os.getenv("FDG_VERIFY_BUILD") == "1" else "out"
    if not (ROOT / "frontend" / export / "index.html").is_file():
        raise SystemExit("请先在项目根目录执行 make build。")
    with isolated() as app:
        result = questionnaire_probe(app)
    with isolated() as app:
        result.update(workflow_probe(app))
    with isolated() as app:
        result["output_only_control"] = stale_gold_probe(app, False)
    with isolated() as app:
        result["changed_request_with_stale_gold"] = stale_gold_probe(app, True)
    print(json.dumps(result, ensure_ascii=False, indent=2))
