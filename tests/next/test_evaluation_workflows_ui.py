"""Exercise saved automatic extraction and a real worker on the exported workbench."""

from playwright.sync_api import expect

from tests.next.test_evaluation_runs_ui import open_evaluations, read_json, submit
from tests.next.test_voice_calls_ui import button, fits_screen
from tests.test_voice_assessment_workflows import LEFT, RIGHT, SUCCESS


def test_workflow_selects_common_cases_and_renders_worker_comparison(
    logged_page, fdg_url
):
    page = logged_page(width=390, height=844)
    base, headers = open_evaluations(page, fdg_url)
    evaluations = base + "/evaluations"
    endpoint = evaluations + "/workflows"
    for sample_id, dataset, version, case_id, observed in (
        ("base-common", LEFT, "v1", "ticket", "DONE"),
        ("base-only", LEFT, "v1", "base-specific", "PENDING"),
        ("candidate-common", RIGHT, "v2", "ticket", "PENDING"),
        ("candidate-only", RIGHT, "v2", "candidate-specific", "DONE"),
    ):
        read_json(
            page.request.post(
                base + "/samples",
                headers=headers,
                data={
                    "id": sample_id,
                    "title": sample_id,
                    "scenario": "service",
                    "locale": "zh-CN",
                    "model": "模拟客服",
                    "version": version,
                    "collection": {"dataset": dataset, "case_id": case_id},
                    "evidence": {
                        "expected_final_state": "DONE",
                        "observed_final_state": observed,
                        "outcome_reference": "synthetic-receipt-" + sample_id,
                    },
                },
            )
        )
    plan = read_json(
        page.request.post(
            evaluations + "/plans",
            headers=headers,
            data={
                "id": "auto-receipt-plan",
                "name": "任务成功率",
                "adapter": "inhouse@1",
                "metric_ids": [SUCCESS],
            },
        )
    )
    button(page, "自动评测编排").click()
    editor = page.get_by_role("form", name="新建评测编排")
    editor.get_by_label("编排名称").fill("预约自动回归")
    editor.get_by_label("选数方式").select_option("common")
    editor.get_by_label("每侧样本上限").fill("10")
    editor.get_by_label("自动运行间隔（分钟）").fill("15")
    for label, dataset, version in (
        ("基线来源", LEFT, "v1"),
        ("候选来源", RIGHT, "v2"),
    ):
        panel = editor.get_by_role("group", name=label, exact=True)
        panel.get_by_label("评测配置").select_option(plan["id"])
        panel.get_by_label("场景").select_option("service")
        panel.get_by_label("数据集名称").fill(dataset["name"])
        panel.get_by_label("数据集版本").fill(dataset["version"])
        panel.get_by_label("任务命名空间").fill(dataset["case_namespace"])
        panel.get_by_label("模型名称").fill("模拟客服")
        panel.get_by_label("模型版本").fill(version)
        panel.get_by_label("语言或地区").fill("zh-CN")

    saved = submit(page, endpoint, button(editor, "保存评测编排"))
    assert saved["enabled"] and saved["interval_minutes"] == 15
    purpose = endpoint + "/" + saved["id"]
    execute = page.get_by_role("region", name="执行评测编排")
    with page.expect_response(
        lambda response: response.url == purpose + "/preview"
    ) as response:
        button(execute, "预览选数").click()
    preview = read_json(response.value)["selection"]
    assert preview["shared_available"] == 1
    assert all(preview[side]["available"] == 2 for side in ("left", "right"))
    assert all(preview[side]["selected"] == 1 for side in ("left", "right"))
    paused = submit(page, purpose + "/toggle", button(execute, "暂停定时运行"))
    assert paused["next_due"] is None and not paused["enabled"]
    expect(button(execute, "启用定时运行")).to_be_visible()

    queued = submit(page, purpose + "/runs", button(execute, "运行编排"))
    assert queued["status"] == "queued"
    history = page.get_by_role("region", name="编排运行记录")
    expect(history.locator('[data-status="completed"]').first).to_be_visible(
        timeout=18000
    )
    comparison = page.get_by_role("region", name="批次对比结果")
    expect(comparison.get_by_text("100%", exact=True)).to_be_visible(timeout=10000)
    expect(comparison.get_by_text("0%", exact=True)).to_be_visible()
    result = read_json(
        page.request.get(purpose + "/runs/" + queued["id"], headers=headers)
    )
    row = result["comparison"]["rows"][0]
    assert (row["id"], row["matched"], row["paired_delta"]) == (SUCCESS, 1, -100)
    assert row["left"]["denominator"] == row["right"]["denominator"] == 1
    assert (
        len(read_json(page.request.get(purpose + "/runs", headers=headers))["items"])
        == 1
    )
    fits_screen(page)
