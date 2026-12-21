"""Static import of untrusted tool descriptions. No evaluation, remote refs or dynamic modules."""

import re

from .cap_alignment import MAX_BYTES, decode_json, digest, reject

CAPABILITIES = {
    "conversation.read_turns@1": (
        "对话读取",
        "conversation_ref@1",
        "conversation_turns@1",
        "service",
    ),
    "booking.read_events@1": (
        "时点回执读取",
        "booking_request_ref@1",
        "booking_event_log@1",
        "business",
    ),
    "alignment.asof_join@1": (
        "按回复时点对齐",
        "booking_case_ref@1",
        "aligned_booking_case@1",
        "internal",
    ),
    "booking.evidence_at_reply@1": (
        "回复时点证据",
        "booking_case_ref@1",
        "aligned_booking_case@1",
        "composite",
    ),
}
READ_TURNS, READ_EVENTS, ALIGN, COMPOSITE = tuple(CAPABILITIES)
EXTRACT = [READ_TURNS, READ_EVENTS, ALIGN]
ID = re.compile(r"^[a-zA-Z0-9][a-zA-Z0-9_./:@-]{0,109}$")


def _name(value, fallback):
    if isinstance(value, str) and ID.fullmatch(value):
        return value
    return fallback


def _properties(raw):
    if not isinstance(raw, dict):
        return []
    p = raw.get("properties")
    if not isinstance(p, dict):
        return []
    return [k for k in p if ID.fullmatch(k)][:40]


def _match(name):
    # Names are hints for a local demonstration, never service credentials.
    raw = re.sub(r"[_./:-]", "", name).casefold()
    if re.fullmatch(
        r"(?:get|read|list|fetch)?(?:(?:order|booking)(?:history|events)|events)", raw
    ):
        return READ_EVENTS
    if re.fullmatch(
        r"(?:get|read|list|fetch)?(?:turns|conversation(?:turns)?|chatmessages)", raw
    ):
        return READ_TURNS
    return None


def _response_cap(schema):
    """Only direct JSON collections are supported. Do not fetch or expand refs."""
    if not isinstance(schema, dict):
        return None
    for cap, key, fields in (
        (READ_EVENTS, "events", {"status", "occurred_at", "observed_at"}),
        (READ_TURNS, "turns", {"role", "text"}),
    ):
        collection = schema
        if schema.get("type") == "object":
            props = schema.get("properties")
            required = schema.get("required")
            if (
                not isinstance(props, dict)
                or not isinstance(required, list)
                or key not in required
            ):
                continue
            collection = props.get(key)
        if not isinstance(collection, dict) or collection.get("type") != "array":
            continue
        item = collection.get("items")
        if not isinstance(item, dict) or item.get("type") != "object":
            continue
        required, props = item.get("required"), item.get("properties")
        if not isinstance(required, list) or not isinstance(props, dict):
            continue
        if all(
            k in required
            and isinstance(props.get(k), dict)
            and props[k].get("type") == "string"
            for k in fields
        ):
            return cap
    return None


def _openapi_shapes(operation):
    if "responses" not in operation:
        return None
    responses = operation["responses"]
    if not isinstance(responses, dict):
        return []
    shapes = []
    for status, reply in responses.items():
        if not status.startswith("2"):
            continue
        if status != "200" or not isinstance(reply, dict):
            return []
        if "schema" in reply:
            shapes.append(reply["schema"])
        elif isinstance(reply.get("content"), dict):
            formats = reply["content"]
            if "application/json" not in formats:
                return []
            for fmt in formats.values():
                shapes.append(fmt.get("schema") if isinstance(fmt, dict) else None)
        else:
            return []
    return shapes


def _classify(item, shapes, unsafe=False):
    hint = item["capability"]
    if unsafe or item["effects"] == "unverified" or item["method"] == "HEAD":
        reason = "无法确认只读性质或不返回记录，不能绑定。"
    elif shapes is not None and (
        not shapes
        or any(not _response_cap(s) or _response_cap(s) != hint for s in shapes)
    ):
        reason = "响应不符合历史回执或对话明细契约。历史回执须逐项提供状态、发生时间和可见时间。"
    elif hint not in (READ_EVENTS, READ_TURNS):
        reason = "未识别为历史回执或对话读取操作，不能手动替换读取契约。"
    else:
        reason = None
    if reason:
        item.update(binding="blocked", capability=None, reason=reason)
    else:
        limited = (
            "未提供可核对的响应结构。"
            if shapes is None and item["method"] != "FDG"
            else ""
        )
        item.update(
            binding="snapshot_only",
            reason=limited + "仅限快照演练，未验证外部服务或实际副作用。",
        )
    item["external_verified"] = False


def _unsafe(operation):
    return (
        operation.get("x-side-effects")
        not in (None, False, "none", "read", "read_only")
        or operation.get("x-read-only") is False
        or operation.get("effects") not in (None, "read", "external_read")
    )


def discover(text):
    if len(text.encode()) > MAX_BYTES:
        reject("工具描述超过大小限制。")
    doc = decode_json(text)
    if not isinstance(doc, dict):
        reject("工具目录应为 JSON 对象。")
    root = doc.get("result", doc)
    if not isinstance(root, dict):
        reject("工具目录响应格式错误。")
    tools = []
    if "openapi" in doc or "swagger" in doc:
        kind = "OpenAPI"
        paths = doc.get("paths")
        if not isinstance(paths, dict):
            reject("OpenAPI 缺少 paths。")
        for path, actions in paths.items():
            if not isinstance(actions, dict):
                continue
            for method, operation in actions.items():
                if method.lower() not in {
                    "get",
                    "post",
                    "head",
                    "put",
                    "delete",
                    "patch",
                }:
                    continue
                if not isinstance(operation, dict):
                    reject("接口描述须为对象。")
                plain = re.sub(r"[^a-zA-Z0-9_]+", "_", path).strip("_")
                op = _name(operation.get("operationId"), method + "_" + plain[:90])
                params = operation.get("parameters", [])
                if not isinstance(params, list):
                    reject("接口参数表须为数组。")
                keys = [_name(p.get("name"), "") for p in params if isinstance(p, dict)]
                tools.append(
                    {
                        "operation": op,
                        "method": method.upper(),
                        "fields": [x for x in keys if x][:40],
                        "capability": _match(op),
                        "effects": "read"
                        if method.lower() in ("get", "head")
                        else "unverified",
                    }
                )
                _classify(tools[-1], _openapi_shapes(operation), _unsafe(operation))
    elif isinstance(root.get("tools"), list):
        kind = "MCP"
        for tool in root["tools"]:
            if not isinstance(tool, dict) or not _name(tool.get("name"), None):
                reject("MCP 工具名称无效。")
            op = tool["name"]
            a = tool.get("annotations", {})
            hint = isinstance(a, dict) and a.get("readOnlyHint") is True
            tools.append(
                {
                    "operation": op,
                    "fields": _properties(tool.get("inputSchema")),
                    "method": "MCP",
                    "capability": _match(op),
                    "effects": "read_hint" if hint else "unverified",
                }
            )
            _classify(
                tools[-1],
                [tool["outputSchema"]] if "outputSchema" in tool else None,
                _unsafe(tool)
                or (
                    isinstance(a, dict)
                    and a.get("destructiveHint") is not None
                    and a.get("destructiveHint") is not False
                ),
            )
    elif doc.get("kind") == "PluginManifest" and doc.get("protocol") == "fdg/0.1":
        kind = "FDG"
        if not isinstance(doc.get("provides"), list):
            reject("插件缺少能力清单。")
        for item in doc["provides"]:
            if not isinstance(item, dict):
                reject("无效的能力。")
            cap = _name(item.get("capability"), None)
            if not cap or not _name(item.get("operation"), None):
                reject("清单缺少能力或操作名。")
            compatible = (
                cap in CAPABILITIES
                and item.get("input") == CAPABILITIES[cap][1]
                and item.get("output") == CAPABILITIES[cap][2]
            )
            tools.append(
                {
                    "operation": item["operation"],
                    "fields": [],
                    "method": "FDG",
                    "capability": cap if compatible else None,
                    "effects": "read_hint"
                    if compatible and item.get("effects") in ("external_read", "read")
                    else "unverified",
                }
            )
            _classify(tools[-1], None, _unsafe(item))
    else:
        reject("请提供 OpenAPI、MCP 工具目录或 fdg/0.1 插件清单。")
    if not 1 <= len(tools) <= 200:
        reject("每次只能登记 1 到 200 个操作。")
    if len({t["operation"] for t in tools}) != len(tools):
        reject("操作名重复，请先为每个操作提供唯一的名称。")
    return {"source": kind, "digest": digest(doc), "operations": tools}
