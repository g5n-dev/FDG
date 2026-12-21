"""FDE selection, invitations and adjudication on synthetic, disposable tenants only.

Run from project root:
.venv/bin/python -B manual/intent-audit/probe_expert_depth.py

All business operations use in-process authenticated HTTP clients. No network,
external delivery, user database changes, or direct fixture edits are involved.
A successful exit means observations were collected, not product acceptance.
"""

import json
import os
import sys
from contextlib import contextmanager
from pathlib import Path

# Resolve test helpers only after removing any live deployment overrides.
BASE = Path(__file__).resolve().parents[2]
sys.path.insert(0, str(BASE))
sys.dont_write_bytecode = True
for name in tuple(os.environ):
    if name.startswith("FDG_"):
        del os.environ[name]

from tests.support import client_for, fresh_app  # noqa: E402
from tests.test_capabilities import commit, request_body  # noqa: E402
from tests.test_cross_flow import assessment  # noqa: E402
from tests.test_review_extra import long_sample  # noqa: E402
from tests.test_reviews import ROOT, invitation, ok, plan, publish, sheet  # noqa: E402


@contextmanager
def local():
    app = fresh_app()
    try:
        yield app, client_for(app)
    finally:
        app.state.tmpdir.cleanup()


def missing_priority():
    cases = {}
    with local() as (_, fde):
        for tag, values in (
            ("below_threshold", {"score": 79.99, "uncertainty": 0.9}),
            ("one", {"score": 80, "uncertainty": 0.599}),
            ("two", {"score": 80, "uncertainty": 0.60}),
            ("no_score", {"uncertainty": 0.91}),
            ("no_uncertainty", {"score": 97}),
            ("neither", {}),
        ):
            sample = long_sample()
            del sample["score"], sample["uncertainty"]
            sample.update(values, id="case-" + tag)
            sample["meta"]["family"] = "family-" + tag
            source = dict(request_body(sample), format="dialogue")
            sid = commit(fde, source)["first_sample"]
            row = ok(fde.get(ROOT + "/samples/" + sid))
            preview = fde.post(ROOT + "/preview", json=plan(samples=[sid]))
            cases[tag] = {
                "sent": values,
                "score": row["score"],
                "uncertainty": row["uncertainty"],
                "blocked": row["blocked"],
                "preview_http": preview.status_code,
                "assigned": len(preview.json()["items"][0]["assigned"])
                if preview.status_code == 200
                else 0,
            }
            if tag == "neither" and preview.status_code == 200:
                assigned = publish(fde, samples=[sid])
                cases[tag]["inbox_packets_created"] = assigned["effective_packets"]
        return {
            "scope": "126 轮同构合成样本，各用独立请求号和来源族，盲标检查点为第 91 轮。",
            "controls_valid": [
                cases[k]["assigned"] for k in ("below_threshold", "one", "two")
            ]
            == [0, 1, 2],
            "reproduced": any(
                cases[k]["assigned"] for k in ("no_score", "no_uncertainty", "neither")
            ),
            "cases": cases,
        }


def submit(app, packet, day, relation=None):
    expert = client_for(app, packet["expert"])
    path = invitation(packet)
    doc = ok(expert.post(path + "/claim"))
    body = sheet(doc, day)
    question = doc["questions"][0]
    label = assessment(question, day)
    explanation = (
        "以第一轮为参照，日期顺延。" if day == "周日" else "按第一轮记录保留原日期。"
    )
    label["reason"] = explanation
    if relation:
        anchor = label["anchors"][1]
        anchor["reference"] = {
            "key": question["messages"][0]["key"],
            "field": "时刻",
            "relation": relation,
        }
        label["reason"] = (
            explanation + {"keep": "时刻保持。", "negate": "时刻不再沿用。"}[relation]
        )
    body["answers"][question["id"]] = label
    first = ok(expert.post(path + "/submit", json=body))
    repeat = ok(expert.post(path + "/submit", json=body))
    assert first["receipt"] and first["receipt"] == repeat["receipt"]
    return first["status"]


def reassign():
    with local() as (app, fde):
        original = publish(fde)
        new_group = ["expert3", "expert4"]
        result = {
            "scope": "MC-01 同一版本、同类盲标，逐份撤回原邀请后另开活动，再从原活动改派。两组给出相反日期，均由负责人独立操作冻结。",
            "ordinary_duplicate_preview_http": fde.post(
                ROOT + "/preview", json=plan(experts=new_group)
            ).status_code,
        }
        action = ROOT + "/campaigns/" + original["id"] + "/actions"
        for packet in original["packets"]:
            ok(fde.post(action, json={"action": "revoke", "packet": packet["id"]}))
        result["old_invite_status_http"] = [
            client_for(app, p["expert"]).get(invitation(p) + "/status").status_code
            for p in original["packets"]
        ]
        newer = publish(fde, experts=new_group)
        result["reassign_old_packets_http"] = [
            fde.post(
                action, json={"action": "reassign", "packet": p["id"], "expert": expert}
            ).status_code
            for p, expert in zip(original["packets"], ["expert5", "expert6"])
        ]
        campaigns = ok(fde.get(ROOT + "/campaigns"))["items"]
        result["active_for_one_target"] = sum(c["effective_packets"] for c in campaigns)
        result["required_for_one_target"] = newer["required"]
        result["reproduced"] = result["active_for_one_target"] > newer["required"]
        result["controls_valid"] = result[
            "ordinary_duplicate_preview_http"
        ] == 409 and result["old_invite_status_http"] == [404, 404]
        if result["reproduced"]:
            for campaign in campaigns:
                for packet in campaign["packets"]:
                    if packet["status"] == "invited":
                        submit(
                            app,
                            packet,
                            "周日" if campaign["id"] == newer["id"] else "周六",
                        )
            owner, arbiter = client_for(app, "owner"), client_for(app, "arbiter")
            tasks = ok(owner.get(ROOT + "/tasks"))["items"]
            result["owner_states"] = [r["state"] for r in tasks]
            result["arbiter_tasks"] = len(ok(arbiter.get(ROOT + "/tasks"))["items"])
            result["freeze_http"] = [
                owner.post(
                    ROOT + "/items/" + item["id"] + "/decision",
                    json={"action": "freeze"},
                ).status_code
                for item in tasks
            ]
            result["new_gold"] = [
                {"version": g["revision"], "day": g["expectation"]["日期"]}
                for g in ok(fde.get("/api/samples/MC-01"))["gold"]
                if g["revision"] > 1
            ]
        return result


def compare_relations(day, relation):
    with local() as (app, fde):
        campaign = publish(fde)
        first, second = campaign["packets"]
        submit(app, first, "周日", "keep")
        submit(app, second, day, relation)
        arbiter, owner = client_for(app, "arbiter"), client_for(app, "owner")
        current = ok(fde.get(ROOT + "/campaigns"))["items"][0]["items"][0]
        url = ROOT + "/items/" + current["id"]
        result = {
            "days": ["周日", day],
            "time_relations": ["keep", relation],
            "state": current["state"],
            "arbiter_tasks": len(ok(arbiter.get(ROOT + "/tasks"))["items"]),
            "owner_tasks": len(ok(owner.get(ROOT + "/tasks"))["items"]),
        }
        if current["state"] == "ready":
            original = ok(owner.get(url))["answers"]
            result["relations_seen_by_owner"] = [
                a["anchors"][1]["reference"]["relation"] for a in original
            ]
            result["freeze_http"] = owner.post(
                url + "/decision", json={"action": "freeze"}
            ).status_code
            gold = ok(fde.get("/api/samples/MC-01"))["gold"][0]
            result["frozen_time_relations"] = [
                a["reference"]["relation"]
                for a in gold["evidence"]
                if a.get("reference", {}).get("field") == "时刻"
            ]
        return result


def relations():
    same = compare_relations("周日", "keep")
    mismatch = compare_relations("周六", "keep")
    opposite = compare_relations("周日", "negate")
    return {
        "scope": "MC-01 第 2 轮「还是这个点」引用第 1 轮，时刻期望都为 09:00。只改变第二位专家的日期值或时刻关系。",
        "note": "答卷按随机 ID 排序，重跑时首份关系可能不同。这里核查相反关系能否未经仲裁直接冻结。",
        "controls_valid": same["state"] == "ready" and mismatch["state"] == "disputed",
        "reproduced": opposite["arbiter_tasks"] == 0
        and opposite.get("freeze_http") == 200,
        "control_agreement": same,
        "control_value_conflict": mismatch,
        "relation_conflict": opposite,
    }


if __name__ == "__main__":
    print(
        json.dumps(
            {
                "scope": "江城合成数据，独立临时库，正式 HTTP 路由，未接触飞书，未对外投递。",
                "E01": missing_priority(),
                "E02": reassign(),
                "E03": relations(),
            },
            ensure_ascii=False,
            indent=2,
        )
    )
