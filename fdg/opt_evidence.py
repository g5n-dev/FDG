"""Reusable, tenant-local composite tools bound to a frozen workflow."""

from fastapi import HTTPException

from . import capabilities
from .cap_plugins import COMPOSITE, EXTRACT
from .opt_rules import fingerprint


def binding(db, tenant, ident):
    """Pin every adapter, target and contract, not just the friendly tool name."""
    mode = db.execute("SELECT mode FROM tenants WHERE id=?", (tenant,)).fetchone()
    if not mode or mode[0] != "full":
        raise HTTPException(403, "只允许全轨迹工作区绑定回执工具。")
    tool = capabilities._entry(db, tenant, ident)
    manifest = tool["manifest"]
    if tool["capability"] != COMPOSITE or tool["origin"] != "subflow":
        raise HTTPException(422, "仅支持已提取的时点回执组合工具。")
    capabilities._verify_tool(db, {"tenant": tenant, "mode": mode[0]}, tool)
    deps = [capabilities._entry(db, tenant, key) for key in manifest["dependencies"]]
    if (
        [x["capability"] for x in deps] != EXTRACT
        or deps[0]["target"] != "service"
        or not deps[1]["target"]
        or manifest.get("versions") != {x["id"]: x["revision"] for x in deps}
        or any(x["manifest"].get("replay") != "snapshot_only" for x in [tool, *deps])
    ):
        raise HTTPException(409, "组合工具的来源或版本发生变化，请重新提取。")
    # A target can be rebound under the same ID between worker checkpoints.
    # Only its digest enters the workflow and the public catalog.
    targets = [
        tuple(row)
        for row in db.execute(
            """SELECT id,kind,mode,config,created_at FROM targets
               WHERE tenant=? AND id IN (?,?) ORDER BY id""",
            (tenant, deps[0]["target"], deps[1]["target"]),
        )
    ]
    if {row[0]: row[1] for row in targets} != {
        deps[0]["target"]: "service",
        deps[1]["target"]: "business",
    }:
        raise HTTPException(409, "组合工具的目标类型已变化，请重新绑定。")
    return {
        "id": ident,
        "name": tool["name"],
        "revision": tool["revision"],
        "target_id": deps[1]["target"],
        "binding_digest": fingerprint([tenant, tool, deps, targets]),
        "mode": "snapshot_only",
    }


def available(db, tenant):
    tools = []
    for row in db.execute(
        "SELECT id FROM cap_registry WHERE tenant=? AND capability=? AND enabled=1 ORDER BY rowid",
        (tenant, COMPOSITE),
    ):
        try:
            tools.append(binding(db, tenant, row[0]))
        except HTTPException as exc:
            if exc.status_code not in (403, 404, 409, 422):
                raise
    return tools


def verify_flow(db, tenant, flow):
    for node in flow["nodes"]:
        if node["use"] == COMPOSITE:
            params = node["params"]
            tool = binding(db, tenant, params["tool_id"])
            if tool["binding_digest"] != params["binding_digest"]:
                raise HTTPException(409, "组合工具绑定已变化，请重新选择并校验流程。")
            return tool
    return None


def verify_binding(db, tenant, run):
    tool = verify_flow(db, tenant, run["workflow"])
    receipt = run.get("evidence_receipt")
    if tool is None and receipt is None:
        return
    if (
        not receipt
        or not tool
        or receipt.get("binding_digest") != tool["binding_digest"]
        or receipt.get("snapshot_digest") != run["snapshot_digest"]
        or receipt.get("verified") != len(run["snapshot"])
        or run["workflow"]["digest"]
        != fingerprint({k: run["workflow"][k] for k in ("name", "protocol", "nodes")})
    ):
        raise HTTPException(409, "组合工具未通过当前快照的时点核对，请重新冻结。")


def reconcile(run, context):
    """Execute the same local tool used in the graph within the snapshot transaction."""
    db, tenant, actor = context["db"], context["tenant"], context["actor"]
    tool = verify_flow(db, tenant, run["workflow"])
    results = []
    missing = []
    if not tool or actor["tenant"] != tenant:
        raise HTTPException(409, "缺少有效的组合工具绑定。")
    for row in context["rows"]:
        result = capabilities.invoke(
            tool["id"], capabilities.Invoke(sample_id=row["id"]), actor, db
        )
        output = result["output"]
        if (
            result["mode"] != "snapshot_only"
            or result.get("external_calls") != 0
            or result.get("external_verified") is not False
            or result.get("recording") != ("present" if output["events"] else "missing")
            or result["capability"] != COMPOSITE
            or result["revision"] != tool["revision"]
            or output["sample_id"] != row["id"]
            or output["request_ref"] != row["request_id"]
            or output["replied_at"] != row["replied_at"]
        ):
            raise HTTPException(409, "时点证据与冻结请求不一致，请重新核验。")
        results.append(fingerprint(output))
        if (
            output["evidence_quality"] != "known"
            or not output["events"]
            or output["status_at_reply"] != row["status"]
            or row.get("response_index") is None
        ):
            missing.append(
                {
                    "sample_id": row["id"],
                    "request_id": row["request_id"],
                    "need": "核对原始回复、回复时点回执及冻结状态，补齐后重新冻结。",
                }
            )
    verified = len(results) - len(missing)
    run["evidence_receipt"] = {
        **tool,
        "verified": verified,
        "missing": len(missing),
        "snapshot_digest": run["snapshot_digest"],
        "result_digest": fingerprint(results),
        "external_calls": 0,
    }
    summary = f"{tool['name']} · {tool['revision']}，按快照核对回复时点，可核验 {verified} 笔，缺证或不一致 {len(missing)} 笔，外部调用 0 次。"
    if missing:
        run.update(state="handoff", reason=summary, evidence_requests=missing)
        return "blocked", summary
    return "ok", summary
