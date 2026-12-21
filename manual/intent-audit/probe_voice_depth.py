"""仅使用现有测试客户端和四个独立临时库复核语音流程。标准输出是脱敏 JSON。"""

import json
import sys
from base64 import b64encode
from pathlib import Path

sys.dont_write_bytecode = True
ROOT = Path(__file__).resolve().parents[2]
sys.path.insert(0, str(ROOT))

from tests.support import client_for, fresh_app  # noqa: E402
from tests.test_voice_calls import payload  # noqa: E402
from tests.test_voice_contract import path  # noqa: E402
from tests.test_voice_cycles import call, ok, project  # noqa: E402
from tests.test_voice_flows import node  # noqa: E402
from tests.test_voice_progress import confirm, groups  # noqa: E402
from tests.test_voice_quality import edit, replay, save, speech  # noqa: E402
from tests.test_voice_work import fact, publish, work  # noqa: E402


def one_step(client, contract, intent, step, *, trigger="predicted", previous=0):
    base = path(contract) + "/flows"
    definition = {"name": intent + "核对", "trigger": trigger, "steps": [step]}
    publish(client, base, definition, previous=previous, intent=intent)
    return base


def receipt(client):
    """同一占位符经两种路径进入回执核验和项目指标。"""
    doc = project(client, min_coverage=100)
    name = "退费退款"
    fields = {
        "title": "退款到账核实",
        "segments": [
            speech(0, 1200, "我的退款到了吗"),
            speech(1400, 4000, "我核实一下。", "agent"),
        ],
        "resolved": True,
    }
    base = one_step(
        client, doc, name, node("ref", "receipt", "call.receipt", yes="done")
    )
    empty = client.post("/api/voice/calls", json=payload(doc, receipt="", **fields))
    placeholder = client.post(
        "/api/voice/calls", json=payload(doc, receipt="待补充", **fields)
    )
    metric = ok(client.get(path(doc)))["report"]["north_star"]
    records = work(client, base, name)["items"]
    result = records[0]["result"]["status"] if records else None
    one_step(
        client, doc, name, node("ref", "receipt", "退款凭证", yes="done"), previous=1
    )
    ref = call(
        client,
        doc,
        "reference-test",
        None,
        **{k: fields[k] for k in ("title", "segments")},
    )
    url = base + "/work/" + ref["id"]
    invalid = client.post(
        url, json=fact("ref", intent=name, active_version=2, value="待补充")
    )
    valid = client.post(
        url,
        json=fact(
            "ref",
            intent=name,
            active_version=2,
            value="RF-2031",
            operation="manual-check-02",
        ),
    )
    return {
        "observed": placeholder.status_code == 200
        and metric["status"] == "pass"
        and result == "verified"
        and invalid.status_code == 422,
        "scenario": "已解决=true，未转人工，凭证为「待补充」。先读取合同，随后另建对照通话。",
        "blank_import_http": empty.status_code,
        "placeholder_import_http": placeholder.status_code,
        "imported_receipt_step": result,
        "autonomous_metric": {
            k: metric[k] for k in ("known", "total", "value", "status")
        },
        "manual_placeholder_http": invalid.status_code,
        "manual_reference_http": valid.status_code,
        "scope": "verified 仅表示本地存在性条件满足，不代表真实到账。",
    }


def publish_rule(client, doc, rules, previous=0):
    url = path(doc) + "/intents"
    trial, body = replay(
        client,
        url,
        {"previous": previous, "rules": rules},
        "voice-depth-" + str(previous),
    )
    ok(client.post(url + "/publish", json=body))
    return {k: trial[k] for k in ("fixed", "regressed", "changed")}


def copied_audio(client):
    """同一段项目自带合成 WAV 跨过规则启用时点，保持所有业务字段相同。"""
    doc = project(
        client,
        min_calls=2,
        min_coverage=100,
        north_star={"key": "response_p95_ms", "threshold": 2500},
        clause="独立通话至少 2 通，首响 P95 不超过 2500 毫秒",
    )
    name = "故障报修"
    fields = dict(
        title="空调报修",
        segments=[
            speech(200, 3111, "我报修的空调还没修好，能帮我查一下吗？"),
            speech(
                5511, 9064, "工单还在处理中，我帮您转接人工客服，继续跟进。", "agent"
            ),
        ],
        duration_ms=9364,
        audio_authorized=True,
        audio_wav=b64encode((ROOT / "fdg/assets/voice-demo.wav").read_bytes()).decode(),
        transferred=True,
        receipt="TKT-711",
    )
    original = call(client, doc, "recording-01", False, **fields)
    confirm(client, original, name)
    rules = ok(client.get(path(doc) + "/intents"))["rules"]
    rules.sort(key=lambda r: r["intent"] != name)
    changes = publish_rule(client, doc, rules)
    repeated = call(client, doc, "recording-01", False, **fields)
    same = groups(client, doc)[name]["retest"]["calls"]
    statuses = []
    for external in ("copy-a", "copy-b"):
        raw = call(client, doc, external, False, **fields)
        confirm(client, raw, name)
        row = groups(client, doc)[name]
        statuses.append({"status": row["status"], "calls": row["retest"]["calls"]})
    return {
        "observed": repeated["id"] == original["id"]
        and same == 0
        and statuses[-1] == {"status": "passed", "calls": 2},
        "scenario": "同一合成录音、业务时间、回执、转写和标注。仅修改来源编号，再次导入并人工确认。",
        "changed_import_fields": ["external_id"],
        "unique_source_recordings": 1,
        "required_independent_calls": 2,
        "rule_trial": changes,
        "same_id_reused": repeated["id"] == original["id"],
        "retest_calls_after_same_id": same,
        "after_renaming": statuses,
        "scope": "检查同源复制是否计入独立复测，实际采集中重复率未知。",
    }


def unrelated_release(client):
    """已知复测失败时，仅为其他意图补词，检查待处理是否保留。"""
    doc = project(client)
    name = "预约改期"
    base = one_step(client, doc, name, node("transfer", "handoff"), trigger="confirmed")
    rules = ok(client.get(path(doc) + "/intents"))["rules"]
    for i in (1, 2):
        row = call(
            client,
            doc,
            f"move-{i}",
            i == 1,
            title="预约时间调整",
            started_at=f"2026-05-{10 + i}T08:00:00+08:00",
            receipt=f"MOVE-{i}",
            segments=[
                speech(0, 1700, f"原预约能调整到周{'四' if i == 1 else '五'}吗？"),
                speech(1800, 4500, "已办理。" if i == 1 else "当前无法办理。", "agent"),
            ],
        )
        confirm(client, row, name)
        if i == 1:
            next(r for r in rules if r["intent"] == name)["keywords"].append("调整到")
            first = publish_rule(client, doc, rules)

    def snapshot():
        item = groups(client, doc)[name]
        flows = ok(client.get(base))["items"]
        flow = next(x for x in flows if x["intent"] == name)
        return {
            "status": item["status"],
            "retest_calls": item["retest"]["calls"],
            "retest_verdict": (item["retest"]["report"] or {}).get("verdict"),
            "adverse_calls": item["adverse"],
            "whole_contract": ok(client.get(path(doc)))["report"]["verdict"],
            "active_flow": flow["active_version"],
            "has_draft": bool(flow["draft"]),
            "pending_by_ui_predicate": item["status"] not in ("passed", "clean")
            or not flow["active"]
            or bool(flow["draft"]),
        }

    before = snapshot()
    next(r for r in rules if r["intent"] == "保修咨询")["keywords"].append("保固期限")
    change = publish_rule(client, doc, rules, previous=1)
    after = snapshot()
    return {
        "observed": before["status"] == "failed"
        and change["changed"] == 0
        and not after["pending_by_ui_predicate"]
        and after["whole_contract"] == "fail",
        "scenario": "预约改期识别已纠正，新增通话未解决。仅给保修咨询增加「保固期限」关键词。",
        "initial_trial": first,
        "before": before,
        "unrelated_trial": change,
        "after": after,
        "scope": "待处理按 Next Progress.tsx 的 pending() 推算。未断言旧版本应算作新版有效证据。",
    }


def regroup(client):
    """相同发言和时间，仅合并轮号，再恢复。记录质检及机筛跟进数量。"""
    doc = project(client)
    name = "退费退款"
    base = one_step(client, doc, name, node("transfer", "handoff"))
    raw = call(
        client,
        doc,
        "compound-request",
        None,
        title="投诉和退款",
        duration_ms=4700,
        segments=[
            speech(200, 1200, "我要投诉。"),
            speech(1400, 2300, "投诉已登记。", "agent"),
            speech(2600, 4200, "另外我还要申请退款。"),
        ],
    )

    def snapshot():
        qa = ok(client.get("/api/voice/calls/" + raw["id"] + "/quality"))
        row = groups(client, doc)[name]
        return {
            "quality": qa["status"],
            "risks": qa["risks"],
            "flags": [flag for turn in qa["turns"] for flag in turn["flags"]],
            "machine_intents": [turn["intent"] for turn in qa["turns"]],
            "refund_work": work(client, base, name)["total"],
            "refund_secondary_hits": row["alternatives"],
        }

    before = snapshot()
    states = []
    for turn in (1, 2):
        change = edit(client, raw)
        change["segments"][-1]["turn"] = turn
        save(client, raw, change)
        states.append(snapshot())
    merged, restored = states
    if not (
        before == restored
        and before["quality"] == "fail"
        and before["flags"] == ["未见坐席回复"]
        and before["refund_work"] == 1
    ):
        raise ValueError("V04 原始与拆分对照不一致，无法确认追加诉求的去向")
    return {
        "observed": merged["quality"] != "fail"
        or "未见坐席回复" not in merged["flags"]
        or merged["refund_work"] != 1,
        "scenario": "客户投诉、坐席答复投诉、客户追加退款后结束。仅将最后一句由第 2 轮改到第 1 轮，再还原。",
        "before": before,
        "merged": merged,
        "restored": restored,
        "scope": "已开启机器预测触发。分别核对未回复标记和退款待办，不因其中一项恢复而忽略另一项。未产生真实派单。",
    }


def run():
    result = {"scope": "原生测试客户端，四个独立临时数据库，合成通话，无外部请求。"}
    for key, check in [
        ("V01", receipt),
        ("V02", copied_audio),
        ("V03", unrelated_release),
        ("V04", regroup),
    ]:
        app = fresh_app()
        try:
            with client_for(app) as client:
                result[key] = check(client)
        finally:
            app.state.tmpdir.cleanup()
    return result


if __name__ == "__main__":
    print(json.dumps(run(), ensure_ascii=False, indent=2))
