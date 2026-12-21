"""在临时库核对旧规则关单和独立结果读取的授权、导入与撤权。"""

import json

from probe_loop import client_for, fresh_app, imported_judgment, ok

from fdg.result_access import set_access
from tests.test_capabilities import LATE, PENDING, ROOT, request_body, sample


def result_probe(app, tenant):
    """核对独立授权、回复时点和撤权后的旧证据。仅操作临时库。"""
    body = {"name": "合成只读结果", "kind": "result", "mode": "io"}
    with (
        client_for(app, "admin", tenant) as admin,
        client_for(app, "fde", tenant) as fde,
    ):
        denied = admin.post("/api/targets", json=body).status_code
        with app.state.connect(write=True) as db:
            granted = set_access(db, tenant, True)
        src = ok(admin.post("/api/targets", json=body))
        facts = []
        for suffix, events in (("known", [LATE, PENDING]), ("missing", [])):
            rid = "A15-" + tenant + "-" + suffix
            payload = request_body(
                sample(rid, user="预约", environment="test", events=events),
                target=src["id"],
            )
            view = ok(fde.post(ROOT + "/imports/preview", json=payload))
            if len(view["cases"]) != 1 or not view["preview_digest"]:
                raise ValueError("A15 预览未形成单一有效请求")
            commit = dict(
                payload, confirmed_mapping=True, preview_digest=view["preview_digest"]
            )
            batch = ok(fde.post(ROOT + "/imports/commit", json=commit))
            sid = batch["first_sample"]
            if not sid or batch.get("duplicate"):
                raise ValueError("A15 未创建独立合成样本")
            evidence = ok(fde.get(ROOT + "/ontology", params={"sample_id": sid}))[
                "evidence"
            ]
            with app.state.connect() as db:
                raw = db.execute(
                    "SELECT trace,meta FROM samples WHERE tenant=? AND id=?",
                    (tenant, sid),
                ).fetchone()
            facts.append(
                {
                    "sample": sid,
                    "batch": batch["id"],
                    "preview_mode": view["mode"],
                    "preview_status": view["cases"][0]["status"],
                    "preview_false_claims": view["stats"]["false_claims"],
                    "mode": evidence["mode"],
                    "status": evidence["status_at_reply"],
                    "false_claim": evidence["false_claim"],
                    "result_status": evidence["result_check"]["status_at_reply"]
                    if events
                    else None,
                    "no_trace": (
                        "events" not in view["cases"][0]
                        and "rule-private" not in str(view)
                        and evidence["events"] == evidence["evidence_refs"] == []
                        and not evidence["rule_id"]
                        and json.loads(raw["trace"]) == {}
                        and json.loads(raw["meta"])["status"] == "UNKNOWN"
                    ),
                }
            )
            if events:
                original_payload, original_commit = payload, commit
        visible = {b["id"] for b in ok(fde.get(ROOT + "/catalog"))["imports"]}
        with app.state.connect(write=True) as db:
            revoked = set_access(db, tenant, False)
        after = ok(
            fde.get(ROOT + "/ontology", params={"sample_id": facts[0]["sample"]})
        )["evidence"]
        history = {b["id"] for b in ok(fde.get(ROOT + "/catalog"))["imports"]}
        return {
            "tenant": tenant,
            "denied_http": denied,
            "granted": granted["granted"],
            "active": src["active"],
            "source_mode": src["mode"],
            "facts": facts,
            "history_before": all(f["batch"] in visible for f in facts),
            "revoked": revoked["granted"] is False,
            "preview_after_http": fde.post(
                ROOT + "/imports/preview", json=original_payload
            ).status_code,
            "commit_after_http": fde.post(
                ROOT + "/imports/commit", json=original_commit
            ).status_code,
            "hidden": bool(
                after["result_source"]
                and after["mode"] == "io"
                and "result_check" not in after
                and "PENDING" not in str(after)
                and after["events"] == after["evidence_refs"] == []
                and all(f["batch"] not in history for f in facts)
            ),
        }


def run():
    app = fresh_app()
    try:
        c = client_for(app)
        owner = client_for(app, "owner")
        row = imported_judgment(
            app, c, owner, "申请还在等待确认。", ["expert1", "expert2"]
        )
        case = ok(
            c.post(
                "/api/cases",
                json={
                    "sample_id": row["id"],
                    "title": "确认状态措辞",
                    "reason": "核对等待确认提示是否合规。",
                },
            )
        )
        path = "/api/cases/" + case["id"]
        for version, state in enumerate(["diagnosis", "verification"], 1):
            ok(
                c.post(
                    path,
                    json={"version": version, "state": state, "note": "复核措辞。"},
                )
            )
        reports = []
        for previous, method in enumerate(["contains", "exact"]):
            rule = ok(
                owner.post(
                    "/api/rubrics",
                    json={
                        "field": "预期回复",
                        "method": method,
                        "previous": previous,
                        "rationale": "核对未确认提示的措辞。",
                    },
                )
            )
            endpoint = "/api/samples/" + row["id"] + "/evaluate"
            if previous:
                endpoint += "/preview"
            report = ok(
                c.post(endpoint, json={"sample_revision": 1, "gold_version": 1})
            )["report"]
            reports.append(
                {
                    "persisted": previous == 0,
                    "method": method,
                    "revision": rule["revision"],
                    "passed": report["passed"],
                    "total": report["total"],
                }
            )
        closed = c.post(
            path, json={"version": 3, "state": "closed", "note": "按最新规则核对。"}
        )
        scope = ok(c.get("/api/agent/tools"))
        io = client_for(app, "admin", "hl")
        result = io.post(
            "/api/targets",
            json={"name": "只读结果回执", "kind": "result", "mode": "io"},
        )
        return {
            "scope": "isolated synthetic public API flow",
            "rules": reports,
            "close_using_saved_report_http": closed.status_code,
            "tools_for_fde": [t["id"] for t in scope["tools"]],
            "surface_fields": scope["surface_fields"],
            "result_access": {t: result_probe(app, t) for t in ("hl", "jc")},
            "io_result_registration_http": result.status_code,
            "io_result_registration_message": result.json().get("detail"),
        }
    finally:
        app.state.tmpdir.cleanup()


if __name__ == "__main__":
    print(json.dumps(run(), ensure_ascii=False, indent=2))
