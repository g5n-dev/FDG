"""Verify layered assessment plans, snapshot history and matching cases in the UI."""

import json
import re

from playwright.sync_api import expect

from tests.next.test_voice_calls_ui import button, fits_screen, open_demo


def open_evaluations(page, fdg_url):
    open_demo(page, fdg_url)
    page.get_by_role("link", name="TTS 与 Agent 评测", exact=True).click()
    expect(page).to_have_url(re.compile(r"#voice/[^/]+/1/assessments$"))
    _, project, version, _ = page.url.split("#", 1)[1].split("/")
    base = f"{fdg_url}/api/voice/projects/{project}/contracts/{version}/assessments"
    session = page.request.get(fdg_url + "/api/session").json()
    headers = {
        "X-CSRF-Token": session["csrf"],
        "X-Tenant": session["user"]["tenant"],
    }
    button(page, "评测配置与对比").click()
    return base, headers


def read_json(response):
    assert response.ok, response.text()[:300]
    return response.json()


def submit(page, url, label, method="POST"):
    with page.expect_response(
        lambda response: (
            response.request.method == method and response.url.split("?")[0] == url
        )
    ) as event:
        label.click()
    return read_json(event.value)


def create_plan(page, name, adapter):
    form = page.get_by_role("form", name="创建评测配置")
    form.get_by_label("配置名称").fill(name)
    form.get_by_label("数据来源").select_option(adapter)
    return form, button(form, "保存配置")


def run_form(page, plan, name, dataset_name, dataset_version, model_version):
    form = page.get_by_role("form", name="创建评测批次")
    form.get_by_label("评测配置").select_option(plan["id"])
    form.get_by_label("批次名称").fill(name)
    form.get_by_label("数据集名称").fill(dataset_name)
    form.get_by_label("数据集版本").fill(dataset_version)
    form.get_by_label("模型名称").fill("对话 Agent")
    form.get_by_label("模型版本").fill(model_version)
    return form


def test_layered_plan_compares_shared_cases_across_different_datasets(
    logged_page, fdg_url
):
    page = logged_page(width=390, height=844)
    base, headers = open_evaluations(page, fdg_url)
    endpoint = base + "/evaluations"
    intent = "service.reviewed_interruption_intent_accuracy@1"
    recovery = "service.interruption_recovery@1"
    success = "service.task_success@1"

    for sample_id, version, passed in (
        ("left-common", "1.0", True),
        ("left-only", "1.0", False),
        ("right-common", "2.0", False),
        ("right-only", "2.0", True),
    ):
        evidence = {
            "expected_final_state": "BOOKED",
            "observed_final_state": "BOOKED" if passed else "PENDING",
            "outcome_reference": "receipt-" + sample_id,
            "turn_timing_complete": True,
            "turns": [
                {"role": "agent", "text": "合成轮次 A", "start_ms": 0, "end_ms": 700},
                {"role": "user", "text": "合成轮次 B", "start_ms": 500, "end_ms": 800},
            ],
            "predicted_interruption_intents": [{"turn": 2, "intent": "correction"}],
        }
        read_json(
            page.request.post(
                base + "/samples",
                headers=headers,
                data={
                    "id": sample_id,
                    "title": sample_id,
                    "scenario": "service",
                    "model": "对话 Agent",
                    "version": version,
                    "locale": "zh-CN",
                    "duration_ms": 900,
                    "evidence": evidence,
                },
            )
        )
    for sample_id, rating in (("left-common", 4), ("right-common", 2)):
        read_json(
            page.request.post(
                base + f"/samples/{sample_id}/annotations",
                headers=headers,
                data={
                    "previous": 0,
                    "ratings": {"interruption_recovery": rating},
                    "tags": [{"key": "interruption_intent_correction", "turn": 2}],
                },
            )
        )

    legacy_url = base + "/report?scenario=service"
    legacy = read_json(page.request.get(legacy_url, headers=headers))
    form, save = create_plan(page, "按证据层分评", "inhouse@1")
    form.get_by_label("指标场景").select_option("service")
    for name in ("人工标注打断意图准确率", "打断恢复质量", "端到端任务成功率"):
        form.get_by_role("checkbox", name=name, exact=True).check()
    form.get_by_label("端到端任务成功率 阈值方式").select_option("gte")
    form.get_by_label("端到端任务成功率 阈值", exact=True).fill("50")
    plan = submit(page, endpoint + "/plans", save)
    assert set(plan["metric_ids"]) == {intent, recovery, success}
    assert plan["thresholds"][success] == {"op": "gte", "value": 50}

    left_form = run_form(page, plan, "上一代样本", "售前改约", "1", "1.0")
    left_form.get_by_label("共同任务命名空间").fill("booking-v1")
    left_form.get_by_label("任务与样本映射").fill("shared,left-common\nleft,left-only")
    left = submit(page, endpoint + "/runs", button(left_form, "运行并保存"))
    report = page.get_by_role("region", name="评测批次报告")
    expect(report).to_contain_text("上一代样本")
    expect(report).to_contain_text("端到端任务成功率")
    assert left["metrics"][success]["gate"] == "passed"
    assert (left["metrics"][recovery]["value"], left["metrics"][recovery]["known"]) == (
        4,
        1,
    )

    right_form = run_form(page, plan, "候选样本", "售后改约", "2", "2.0")
    right_form.get_by_label("共同任务命名空间").fill("booking-v1")
    right_form.get_by_label("任务与样本映射").fill(
        "shared,right-common\nright,right-only"
    )
    right = submit(page, endpoint + "/runs", button(right_form, "运行并保存"))
    expect(report).to_contain_text("候选样本")
    assert {metric["layer"] for metric in right["metrics"].values()} == {
        "component",
        "conversation",
        "task",
    }
    assert (right["metrics"][intent]["value"], right["metrics"][intent]["total"]) == (
        100,
        2,
    )

    comparison = page.get_by_role("form", name="比较评测批次")
    comparison.get_by_label("基线批次").select_option(left["id"])
    comparison.get_by_label("候选批次").select_option(right["id"])
    compared = submit(
        page, endpoint + "/compare", button(comparison, "比较批次"), "GET"
    )
    table = page.get_by_role("table", name="端到端任务对比")
    task_row = table.get_by_role("row").filter(has_text="端到端任务成功率")
    expect(task_row.get_by_text("50%", exact=True)).to_have_count(2)
    expect(task_row).to_contain_text(re.compile(r"配对差值\s+-100\s*个百分点"))
    expect(task_row).to_contain_text("1 个共同任务 · 100% → 0%")
    # Both overall results are 50%. Plot only the change on the matched task.
    trend = task_row.locator("[data-trend]")
    expect(trend).to_have_attribute("data-trend", "worse")
    expect(trend).to_contain_text("回落")
    endpoints = trend.locator('div[aria-hidden="true"] span').all()
    assert endpoints[-2].bounding_box()["x"] > endpoints[-1].bounding_box()["x"]
    task_row.get_by_text("查看配对任务", exact=True).click()
    expect(task_row.get_by_text("共同任务 1 个", exact=True)).to_be_visible()
    expect(
        task_row.get_by_text(re.compile(r"^shared · -100\s*个百分点$"))
    ).to_be_visible()
    task = next(row for row in compared["rows"] if row["id"] == success)
    assert task["left"]["value"] == task["right"]["value"] == 50
    assert (task["status"], task["matched"], task["delta"], task["paired_delta"]) == (
        "paired",
        1,
        0,
        -100,
    )
    assert (task["paired_left"], task["paired_right"]) == (100, 0)

    result = page.get_by_role("region", name="批次对比结果")
    # Filtering the visible rows must not trim the exported snapshot.
    result.get_by_role("button", name="有变化 2").click()
    expect(result.get_by_role("table", name="单项与轮次对比")).to_have_count(0)
    expect(trend).to_be_visible()
    with page.expect_download() as exported:
        button(result, "导出对比摘要").click()
    content = exported.value.path().read_text(encoding="utf-8")
    for private in ("shared", "left-common", "booking-v1", "对话 Agent", "售前改约"):
        assert private not in content
    exported_rows = {row["id"]: row for row in json.loads(content)["rows"]}
    assert set(exported_rows) == {intent, recovery, success}
    exported_task = exported_rows[success]
    assert (exported_task["matched"], exported_task["paired_delta"]) == (1, -100)
    assert read_json(page.request.get(legacy_url, headers=headers)) == legacy
    fits_screen(page)

    # Later edits change the live legacy report while the evaluated batch retains its original evidence.
    read_json(
        page.request.post(
            base + "/samples/left-common/annotations",
            headers=headers,
            data={"previous": 1, "ratings": {"interruption_recovery": 5}},
        )
    )
    expect(report.get_by_label("已保存批次")).to_be_visible()
    report.get_by_label("已保存批次").select_option(left["id"])
    expect(report).to_contain_text("上一代样本")
    assert (
        read_json(page.request.get(endpoint + "/runs/" + left["id"], headers=headers))
        == left
    )
    updated_legacy = read_json(page.request.get(legacy_url, headers=headers))
    assert updated_legacy["metrics"][recovery]["value"] == 3.5


def test_external_aggregate_retries_same_batch_after_lost_receipt(logged_page, fdg_url):
    page = logged_page(width=390, height=844)
    base, headers = open_evaluations(page, fdg_url)
    endpoint = base + "/evaluations"
    metric_id = "external.task_success@1"
    form, save = create_plan(page, "供应商汇总口径", "external@1")
    form.get_by_label("方法口径版本").fill("synthetic.offline-v1")
    catalog = read_json(page.request.get(endpoint + "/catalog", headers=headers))
    adapter = next(item for item in catalog["adapters"] if item["id"] == "external@1")
    metric_name = next(
        item["label"] for item in adapter["metrics"] if item["id"] == metric_id
    )
    form.get_by_role("checkbox", name=metric_name, exact=True).check()
    plan = submit(page, endpoint + "/plans", save)
    assert plan["method_profile"] == "synthetic.offline-v1"

    form = run_form(page, plan, "供应商结果 v2", "外部评测集", "2", "2.0")
    form.get_by_label("外部结果 JSON").fill(
        json.dumps(
            {
                "metrics": {
                    metric_id: {
                        "numerator": 8,
                        "denominator": 10,
                        "known": 10,
                        "total": 12,
                    }
                },
            }
        )
    )
    run_button = button(form, "运行并保存")

    def lose_receipt(route):
        assert route.request.method == "POST"
        read_json(route.fetch())
        route.abort()

    page.route("**/assessments/evaluations/runs", lose_receipt, times=1)
    run_button.click()
    expect(form.get_by_role("alert")).to_contain_text("无法连接服务")
    saved = submit(page, endpoint + "/runs", run_button)
    report = page.get_by_role("region", name="评测批次报告")
    expect(report).to_contain_text("供应商结果 v2")
    expect(report).to_contain_text("80%")
    row = saved["metrics"][metric_id]
    assert (row["value"], row["known"], row["total"], row["denominator"]) == (
        80,
        10,
        12,
        10,
    )
    history = read_json(page.request.get(endpoint + "/runs", headers=headers))["items"]
    assert [item["id"] for item in history] == [saved["id"]]
    fits_screen(page)
