"""Mobile τ-Voice task evaluation, saved aggregates and download."""

import json
import re

from playwright.sync_api import expect

from tests.next.test_voice_calls_ui import button, fits_screen, open_demo


def result_file(domain, rewards):
    return {
        "name": "results.json",
        "mimeType": "application/json",
        "buffer": json.dumps(
            {
                "info": {
                    "language": "en",
                    "num_trials": 2,
                    "environment_info": {"domain_name": domain},
                    "audio_native_config": {"model": "test-model"},
                },
                "tasks": [{"id": "example-task", "private": "not-in-export"}],
                "simulation_index": [
                    {
                        "id": f"{domain}-{n}",
                        "task_id": "example-task",
                        "trial": n,
                        "reward": reward,
                        "termination_reason": "user_stop",
                    }
                    for n, reward in enumerate(rewards)
                ],
            }
        ).encode(),
    }


def test_tau_voice_mobile_import_history_and_export(logged_page, fdg_url):
    page = logged_page(width=390, height=844)
    open_demo(page, fdg_url)
    page.get_by_role("link", name="TTS 与 Agent 评测", exact=True).click()
    button(page, "τ-Voice 端到端").click()
    form = page.get_by_role("form", name="导入 τ-Voice 评测")
    files = form.get_by_label(re.compile("^任务结果"))
    name = form.get_by_label("评测名称")
    submit = button(form, "计算并保存报告")
    name.fill("双领域回归")
    submit.click()
    expect(form.get_by_role("alert")).to_contain_text("请选择任务结果或交互轨迹")
    files.set_input_files(
        [result_file("retail", [1, 1]), result_file("airline", [1, 0])]
    )
    submit.click()
    report = page.get_by_role("region", name="τ-Voice 评测报告")
    expect(report.get_by_role("heading", name="双领域回归")).to_be_visible()
    expect(report.get_by_text("en · airline")).to_be_visible()
    expect(report.get_by_text("en · retail")).to_be_visible()
    expect(report.get_by_text("pass^2 50%", exact=True)).to_be_visible()
    fits_screen(page)
    with page.expect_download() as exported:
        button(report, "导出汇总 JSON").click()
    raw = exported.value.path().read_text(encoding="utf-8")
    assert "not-in-export" not in raw and "example-task" not in raw
    saved = json.loads(raw)
    assert saved["task"]["observed_score"] == 0.75
    assert saved["task"]["complete"] is True
    assert saved["interaction"] is None

    name.fill("部分完成")
    files.set_input_files(result_file("retail", [0]))
    submit.click()
    expect(report.get_by_role("heading", name="部分完成")).to_be_visible()
    expect(report.get_by_text("导入范围仍有缺项")).to_be_visible()
    expect(report.get_by_text("pass^1 0%", exact=True)).to_be_visible()
    history = report.get_by_role("combobox", name="历史评测")
    expect(history.locator("option")).to_have_count(2)
    history.select_option(index=1)
    expect(report.get_by_role("heading", name="双领域回归")).to_be_visible()

    # The first response takes two ticks, and the agent yields after one.
    ticks = [
        {
            "user_chunk": {"contains_speech": i in (0, 5, 6)},
            "agent_chunk": {"contains_speech": i in (3, 4, 5)},
        }
        for i in range(8)
    ]
    name.fill("打断让话回归")
    form.get_by_label(re.compile("^交互轨迹")).set_input_files(
        {
            "name": "simulation.json",
            "mimeType": "application/json",
            "buffer": json.dumps({"id": "session", "ticks": ticks}).encode(),
        }
    )

    def lose_receipt(route):
        assert route.request.method == "POST"
        assert route.fetch().ok
        route.abort()

    page.route("**/assessments/benchmarks/tau-voice", lose_receipt, times=1)
    submit.click()
    expect(form.get_by_role("alert")).to_contain_text("无法连接服务")
    submit.click()
    expect(report.get_by_role("heading", name="打断让话回归")).to_be_visible()
    expect(history.locator("option")).to_have_count(3)
    expect(report.get_by_role("region", name="端到端任务结果")).to_have_count(0)
    metrics = report.get_by_role("region", name="全双工交互结果")
    expect(metrics.get_by_text("400 ms", exact=True)).to_be_visible()
    expect(metrics.get_by_text("200 ms", exact=True)).to_be_visible()
    expect(metrics.get_by_text("让话率 · 1 次打断")).to_be_visible()
    fits_screen(page)
