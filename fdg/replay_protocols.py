"""Stateless MCP and A2A bindings to the same fixed, delegated replay tools."""

import json
import os
import re
import sqlite3
from typing import Annotated
from urllib.parse import urlsplit
from uuid import uuid4

from fastapi import APIRouter, Depends, HTTPException, Request, Response
from fastapi.responses import JSONResponse

from .core import actor, audit, get_db

router = APIRouter()
_MCP = "/api/agent/replay/mcp"
_A2A = "/api/agent/replay/a2a"
_VERSION = "2025-06-18"
_NAME = "FDG 语音评测助手"
_ID = r"^[A-Za-z0-9_-]{1,128}$"
_OPERATION = r"^[A-Za-z0-9_-]{8,120}$"
_TOOLS = {
    "replay_list": ("列出可见评测任务", {}),
    "replay_get": ("读取评测任务状态和汇总", {"id": _ID}),
    "replay_report": ("读取评测报告汇总", {"id": _ID}),
    "replay_run": (
        "用已授权的模板创建评测",
        {"template_id": _ID, "operation": _OPERATION},
    ),
    "replay_optimize": (
        "用已授权的模板启动沙盒调优",
        {"template_id": _ID, "operation": _OPERATION},
    ),
    "replay_cancel": ("取消可停止的评测任务", {"id": _ID}),
}
_STATES = {
    "queued": "submitted",
    "running": "working",
    "completed": "completed",
    "cancelled": "canceled",
    "failed": "failed",
}
_ERRORS = {
    -32700: "无法解析请求。",
    -32600: "请求格式无效。",
    -32601: "不支持此方法。",
    -32602: "请检查工具名称和请求参数。",
    -32603: "暂时无法处理请求。",
    -32001: "找不到对应的任务。",
    -32002: "当前任务无法取消。",
    -32003: "本服务不支持推送回调。",
    -32004: "不支持此操作。",
    -32005: "仅支持结构化评测请求和结果。",
    -32006: "未取得有效的任务结果。",
}


class _Invalid(Exception):
    def __init__(self, code=-32602):
        self.code = code


def _error(ident, code, status=200):
    return JSONResponse(
        {
            "jsonrpc": "2.0",
            "id": ident,
            "error": {"code": code, "message": _ERRORS[code]},
        },
        status_code=status,
    )


def _ok(ident, result):
    return JSONResponse({"jsonrpc": "2.0", "id": ident, "result": result})


def _unique(pairs):
    obj = dict(pairs)
    if len(obj) != len(pairs):
        raise ValueError
    return obj


async def _body(request: Request):
    """Bound incoming data before taking the write transaction or decoding JSON."""
    headers = request.headers
    origins = headers.getlist("origin")
    if origins and origins != [f"{request.url.scheme}://{request.url.netloc}"]:
        raise HTTPException(403, "请求来源与服务不一致。")
    auth = headers.getlist("authorization")
    if not auth and request.cookies.get("fdg"):
        # Let actor apply and journal the workspace's summary-only restriction.
        # Never consume a browser-only request body or dispatch it as a tool.
        return None
    if len(auth) != 1 or not re.fullmatch(
        r"Bearer [A-Za-z0-9._~+/-]{1,512}={0,2}", auth[0]
    ):
        raise HTTPException(
            401, "需要有效的评测助手委托。", headers={"WWW-Authenticate": "Bearer"}
        )
    if request.query_params:
        raise HTTPException(400, "请勿在地址中传递参数。")
    if (
        headers.get("content-type", "").partition(";")[0].strip().lower()
        != "application/json"
    ):
        raise HTTPException(415, "请使用 JSON 请求。")
    if request.url.path == _MCP:
        versions = headers.getlist("mcp-protocol-version")
        if versions and versions != [_VERSION]:
            raise HTTPException(400, "不支持此协议版本。")
        accepted = {
            v.partition(";")[0].strip().lower()
            for v in headers.get("accept", "*/*").split(",")
        }
        if not accepted.intersection({"application/json", "application/*", "*/*"}):
            raise HTTPException(406, "本服务只返回 JSON。")
    body = bytearray()
    async for part in request.stream():
        if len(body) + len(part) > 65536:
            raise HTTPException(413, "请求过大。")
        body.extend(part)
    return body


def _parse(body):
    try:
        packet = json.loads(body.decode("utf-8"), object_pairs_hook=_unique)
        # Reject non-finite numbers and unpaired surrogate escapes.
        json.dumps(packet, ensure_ascii=False, allow_nan=False).encode()
    except (ValueError, RecursionError):
        raise _Invalid(-32700) from None
    if (
        not isinstance(packet, dict)
        or packet.get("jsonrpc") != "2.0"
        or not isinstance(packet.get("method"), str)
        or not packet["method"]
        or packet.keys() - {"jsonrpc", "id", "method", "params"}
    ):
        raise _Invalid(-32600)
    ident = packet.get("id")
    if "id" in packet and not (
        type(ident) is int or isinstance(ident, str) and len(ident) <= 128
    ):
        raise _Invalid(-32600)
    return packet


def _fields(data, required=(), optional=()):
    if (
        not isinstance(data, dict)
        or set(required) - data.keys()
        or data.keys() - set(required) - set(optional)
    ):
        raise _Invalid()
    for key in ("_meta", "metadata"):
        if key in data and not isinstance(data[key], dict):
            raise _Invalid()


def _schema(name):
    description, fields = _TOOLS[name]
    return {
        "name": name,
        "description": description,
        "inputSchema": {
            "type": "object",
            "properties": {
                k: {"type": "string", "pattern": v} for k, v in fields.items()
            },
            "required": list(fields),
            "additionalProperties": False,
        },
    }


def _tool(name, arguments):
    if not isinstance(name, str) or name not in _TOOLS:
        raise _Invalid()
    fields = _TOOLS[name][1]
    _fields(arguments, fields)
    if any(
        not isinstance(arguments[k], str) or not re.fullmatch(pattern, arguments[k])
        for k, pattern in fields.items()
    ):
        raise _Invalid()
    return name, arguments


def _mcp(method, params, tools, ident):
    if method == "initialize":
        _fields(params, ("protocolVersion", "capabilities", "clientInfo"), ("_meta",))
        client = params["clientInfo"]
        if (
            not isinstance(params["protocolVersion"], str)
            or not params["protocolVersion"]
            or not isinstance(params["capabilities"], dict)
            or not isinstance(client, dict)
            or not all(
                isinstance(client.get(k), str) and client[k]
                for k in ("name", "version")
            )
        ):
            raise _Invalid()
        return _ok(
            ident,
            {
                "protocolVersion": _VERSION,
                "capabilities": {"tools": {"listChanged": False}},
                "serverInfo": {
                    "name": "fdg-replay",
                    "title": _NAME,
                    "version": "1.0.0",
                },
            },
        )
    if method == "ping":
        _fields(params, optional=("_meta",))
        return _ok(ident, {})
    if method == "tools/list":
        _fields(params, optional=("_meta",))
        return _ok(
            ident, {"tools": [_schema(name) for name in _TOOLS if name in tools]}
        )
    if method == "tools/call":
        _fields(params, ("name",), ("arguments", "_meta"))
        return _tool(params["name"], params.get("arguments", {}))
    raise _Invalid(-32601)


def _a2a(method, params):
    if method.startswith("tasks/pushNotificationConfig/"):
        raise _Invalid(-32003)
    if method in ("tasks/get", "tasks/cancel"):
        _fields(
            params,
            ("id",),
            ("metadata", "historyLength") if method == "tasks/get" else ("metadata",),
        )
        length = params.get("historyLength", 0)
        if type(length) is not int or length < 0:
            raise _Invalid()
        return _tool(
            "replay_get" if method == "tasks/get" else "replay_cancel",
            {"id": params["id"]},
        )
    if method != "message/send":
        raise _Invalid(-32601)
    _fields(params, ("message",), ("configuration", "metadata"))
    config = params.get("configuration", {})
    if isinstance(config, dict) and "pushNotificationConfig" in config:
        raise _Invalid(-32003)
    _fields(config, optional=("acceptedOutputModes", "blocking", "historyLength"))
    if config.get("blocking", False) is not False:
        raise _Invalid(-32004)
    length = config.get("historyLength", 0)
    if type(length) is not int or length < 0:
        raise _Invalid()
    modes = config.get("acceptedOutputModes", ["application/json"])
    if (
        not isinstance(modes, list)
        or not all(isinstance(mode, str) for mode in modes)
        or not set(modes).intersection({"application/json", "application/*", "*/*"})
    ):
        raise _Invalid(-32005)
    msg = params["message"]
    _fields(msg, ("role", "kind", "parts", "messageId"), ("metadata",))
    if (
        msg["role"] != "user"
        or msg["kind"] != "message"
        or not isinstance(msg["messageId"], str)
        or not 1 <= len(msg["messageId"].strip()) <= 128
    ):
        raise _Invalid()
    parts = msg["parts"]
    if (
        not isinstance(parts, list)
        or len(parts) != 1
        or not isinstance(parts[0], dict)
        or parts[0].get("kind") != "data"
    ):
        raise _Invalid(-32005)
    _fields(parts[0], ("kind", "data"), ("metadata",))
    data = parts[0]["data"]
    _fields(data, ("tool",), ("arguments",))
    return _tool(data["tool"], data.get("arguments", {}))


def _result(name: str, result: object, is_mcp: bool) -> dict:
    if not isinstance(result, dict):
        raise _Invalid(-32603 if is_mcp else -32006)
    if is_mcp:
        return {
            "isError": False,
            "structuredContent": result,
            "content": [
                {
                    "type": "text",
                    "text": json.dumps(
                        result, ensure_ascii=False, separators=(",", ":")
                    ),
                }
            ],
        }
    parts = [{"kind": "data", "data": result}]
    message = {
        "kind": "message",
        "role": "agent",
        "messageId": uuid4().hex,
        "parts": parts,
    }
    if name == "replay_list":
        return message
    job = result.get("id")
    status = result.get("status")
    state = _STATES.get(status) if isinstance(status, str) else None
    if not isinstance(job, str) or not re.fullmatch(_ID, job) or not state:
        raise _Invalid(-32006)
    context = "replay-" + job
    task: dict = {
        "kind": "task",
        "id": job,
        "contextId": context,
        "status": {"state": state},
    }
    if state == "completed":
        task["artifacts"] = [
            {"artifactId": "result-" + job, "name": "评测汇总", "parts": parts}
        ]
    else:
        task["status"]["message"] = {**message, "taskId": job, "contextId": context}
    return task


def _execute(request, db, u, ident, command, is_mcp):
    from .replay_assistant import invoke_agent

    name, arguments = command
    # Returning an RPC error is a normal HTTP return. Explicitly undo partial
    # writes on tool failure before letting the surrounding transaction commit.
    db.execute("SAVEPOINT replay_protocol")
    try:
        result = invoke_agent(db, u, name, arguments)
        response = _ok(ident, _result(name, result, is_mcp))
    except Exception as exc:
        db.execute("ROLLBACK TO replay_protocol")
        db.execute("RELEASE replay_protocol")
        if isinstance(exc, _Invalid):
            raise
        if not isinstance(exc, HTTPException) or exc.status_code >= 500:
            return _error(ident, -32603)
        if exc.status_code in (401, 403):
            raise HTTPException(exc.status_code, "当前委托无权执行此操作。") from None
        audit(
            db,
            u,
            "access.denied",
            u["delegate_id"],
            {
                "route": request.url.path,
                "status": exc.status_code,
                "tool": name,
                "reason": "access_or_validation",
            },
        )
        if is_mcp:
            return _ok(
                ident,
                {
                    "isError": True,
                    "content": [
                        {
                            "type": "text",
                            "text": "任务不可用或操作未完成，请检查授权范围、任务状态和幂等编号。",
                        }
                    ],
                },
            )
        if exc.status_code in (404, 410):
            return _error(ident, -32001)
        if name == "replay_cancel" and exc.status_code == 409:
            return _error(ident, -32002)
        return _error(ident, -32004 if exc.status_code == 409 else -32602)
    db.execute("RELEASE replay_protocol")
    return response


@router.post(_MCP, include_in_schema=False)
@router.post(_A2A, include_in_schema=False)
def protocol(
    request: Request,
    body: Annotated[bytearray | None, Depends(_body)],
    u: Annotated[dict, Depends(actor)],
    db: Annotated[sqlite3.Connection, Depends(get_db)],
):
    from .replay_assistant import authorize_agent

    if body is None:
        raise HTTPException(
            401, "需要有效的评测助手委托。", headers={"WWW-Authenticate": "Bearer"}
        )
    if not u.get("is_agent"):
        raise HTTPException(403, "需要评测助手委托。")
    try:
        tools = authorize_agent(db, u)["tools"]
        if not isinstance(tools, list) or not all(
            isinstance(name, str) for name in tools
        ):
            raise ValueError
    except HTTPException as exc:
        raise HTTPException(exc.status_code, "请检查评测助手授权。") from None
    except Exception:  # noqa: BLE001 - Authorization must fail closed.
        # Treat corrupt grant records and backend errors as authorization failure.
        raise HTTPException(500, "暂时无法校验评测助手授权。") from None
    is_mcp = request.url.path == _MCP
    ident = None
    try:
        packet = _parse(body)
        ident = packet.get("id")
        method, params = packet["method"], packet.get("params", {})
        if ident is None:
            if is_mcp and method == "notifications/initialized":
                _fields(params, optional=("_meta",))
                return Response(status_code=202)
            raise _Invalid(-32600)
        if is_mcp:
            command = _mcp(method, params, tools, ident)
            if isinstance(command, Response):
                return command
        else:
            command = _a2a(method, params)
        request.state.agent_tool = command[0]
        if command[0] not in tools:
            raise HTTPException(403, "此委托未开放该工具。")
        return _execute(request, db, u, ident, command, is_mcp)
    except _Invalid as exc:
        return _error(ident, exc.code, 400 if ident is None else 200)


def _public_url():
    # Never reflect an untrusted Host, forwarded header, or query into discovery.
    base = os.environ.get("FDG_REPLAY_AGENT_BASE_URL", "").rstrip("/")
    if base:
        try:
            url = urlsplit(base)
            if (
                re.fullmatch(r"https://[a-zA-Z0-9.-]+(?::[0-9]{1,5})?", base)
                and url.hostname
                and (url.port is None or url.port > 0)
            ):
                return base + _A2A
        except ValueError:
            pass
    port = os.environ.get("FDG_PORT", "8417")
    if not re.fullmatch(r"[0-9]{1,5}", port) or not 1 <= int(port) <= 65535:
        port = "8417"
    return f"http://127.0.0.1:{port}" + _A2A


@router.get("/.well-known/agent-card.json", include_in_schema=False)
def card():
    url = _public_url()
    return {
        "protocolVersion": "0.3.0",
        "name": _NAME,
        "version": "1.0.0",
        "description": "通过委托查询评测汇总，使用已授权的模板运行评测与调优。仅接收单个包含 tool 和 arguments 的结构化数据部分。",
        "url": url,
        "preferredTransport": "JSONRPC",
        "additionalInterfaces": [{"url": url, "transport": "JSONRPC"}],
        "capabilities": {
            "streaming": False,
            "pushNotifications": False,
            "stateTransitionHistory": False,
        },
        "defaultInputModes": ["application/json"],
        "defaultOutputModes": ["application/json"],
        "securitySchemes": {"delegate": {"type": "http", "scheme": "bearer"}},
        "security": [{"delegate": []}],
        "skills": [
            {
                "id": name,
                "name": description,
                "description": description,
                "tags": ["replay"],
            }
            for name, (description, _) in _TOOLS.items()
        ],
    }
