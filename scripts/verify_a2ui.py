"""Offline A2UI v1.0 contract checks against an isolated instance of the real FDG API."""

from __future__ import annotations

import argparse
from collections import Counter
from copy import deepcopy
from datetime import datetime, timezone
import hashlib
import json
import os
from pathlib import Path
import sys
from tempfile import TemporaryDirectory
from urllib.parse import urljoin

import regex
from fastapi.testclient import TestClient
from jsonschema import Draft202012Validator, FormatChecker, ValidationError, validators
from referencing import Registry, Resource
from referencing.jsonschema import DRAFT202012

ROOT = Path(__file__).resolve().parents[1]
VERSION = "https://a2ui.org/specification/v1_0/"
URLS = {
    "agent": VERSION + "agent_to_renderer.json",
    "renderer": VERSION + "renderer_to_agent.json",
    "types": VERSION + "common_types.json",
    "basic": VERSION + "catalogs/basic/catalog.json",
}


def check(condition, message):
    if not condition:
        raise ValueError(message)


def unicode_pattern(validator, pattern, instance, schema):
    # The common component ID pattern uses XID_Start and XID_Continue.
    # Standard-library re does not implement Unicode property escapes.
    if isinstance(instance, str) and not regex.search(pattern, instance, timeout=0.5):
        yield ValidationError(f"值不符合原始正则 {pattern}")


def date_time(value):
    # Verify the RFC 3339 date-time subset FDG emits, including calendar validity.
    if not isinstance(value, str):
        return True
    if not regex.fullmatch(
        r"[0-9]{4}-[0-9]{2}-[0-9]{2}[Tt][0-9]{2}:[0-9]{2}:[0-9]{2}"
        r"(?:\.[0-9]+)?(?:[Zz]|[+-](?:[01][0-9]|2[0-3]):[0-5][0-9])",
        value,
    ):
        return False
    try:
        return datetime.fromisoformat(value.upper()).tzinfo is not None
    except ValueError:
        return False


def load_schemas(directory):
    docs = {}
    registry = Registry()  # No retrieval callback, all unknown references fail closed.
    for key, uri in URLS.items():
        filename = uri.rsplit("/", 1)[1]
        path = directory / filename
        if key == "basic" and not path.exists():
            path = directory / "catalogs/basic/catalog.json"
        content = path.read_bytes()
        doc = json.loads(content)
        check(
            doc.get("$id") == uri
            and doc.get("$schema") == "https://json-schema.org/draft/2020-12/schema",
            f"协议版本或文档 ID 不匹配，文件 {path}",
        )
        # Re-declare the already verified dialect on the Resource. Otherwise jsonschema
        # switches back to stdlib re when crossing a document with its own $schema.
        # No validation keywords, references or patterns are rewritten.
        doc.pop("$schema")
        docs[key] = doc
        registry = registry.with_resource(uri, Resource(doc, DRAFT202012))
        print(f"{filename}  {hashlib.sha256(content).hexdigest()}")
    check(
        docs["basic"]["catalogId"] == URLS["basic"]
        and docs["basic"]["protocolVersion"] == "1.0",
        "Basic 目录与 v1.0 不匹配",
    )
    # The catalog has a nested $id but refers to the shared types by a sibling name.
    registry = registry.with_resource(
        urljoin(URLS["basic"], "common_types.json"),
        Resource(docs["types"], DRAFT202012),
    )
    formats = FormatChecker()
    formats.checks("date-time")(date_time)
    cls = validators.extend(Draft202012Validator, {"pattern": unicode_pattern})
    return {
        name: cls({"$ref": uri}, registry=registry, format_checker=formats)
        for name, uri in {
            "agent": URLS["agent"],
            "renderer": URLS["renderer"],
            "basic": URLS["basic"] + "#/$defs/anyComponent",
        }.items()
    }


def ok(response):
    check(
        response.status_code == 200,
        f"接口请求失败 {response.request.url.path}，状态 {response.status_code}",
    )
    return response.json()


def validate(validator, message, name):
    errors = list(validator.iter_errors(message))
    if errors:
        error = errors[0]
        children = error.context or [error]
        detail = " | ".join(f"{e.json_path} · {e.message[:180]}" for e in children[:5])
        raise ValueError(f"{name} 不符合协议，{detail}")


def resolve(model, path):
    check(isinstance(path, str) and path.startswith("/"), "路径必须是绝对 JSON Pointer")
    node = model
    for segment in path.split("/")[1:]:
        node = node[segment.replace("~1", "/").replace("~0", "~")]
    return node


def validate_surface(create, validators_by_type, counts, layout, requested_fields):
    validate(validators_by_type["agent"], create, "createSurface")
    surface = create["createSurface"]
    check(
        surface["catalogId"] == URLS["basic"] and surface["sendDataModel"] is False,
        "目录或回传策略不匹配",
    )
    components = surface["components"]
    tree = {component["id"]: component for component in components}
    check(len(tree) == len(components) and "root" in tree, "树根缺失或组件 ID 冲突")
    seen = set()

    def visit(key):
        check(key in tree and key not in seen, "节点丢失、重复引用或产生循环")
        seen.add(key)
        component = tree[key]
        check(
            component.get("@catalogId", surface["catalogId"]) == URLS["basic"],
            "发现非 Basic 目录组件",
        )
        validate(
            validators_by_type["basic"],
            component,
            f"Basic.{component['component']}/{key}",
        )
        counts[component["component"]] += 1
        for child in component.get("children", []):
            visit(child)
        if "child" in component:
            visit(component["child"])

    visit("root")
    check(seen == set(tree), "存在未连接到 root 的组件")
    facts = tree["facts"]
    check(
        facts["component"] == ("Row" if layout == "compact" else "Column"), "布局未生效"
    )
    paths = [tree[key]["text"]["@path"] for key in facts["children"]]
    check(paths == requested_fields, "字段顺序或投影变化")
    data = surface["dataModel"]
    check(
        set(data) == {"sample", "draft"} and data["draft"] == {"reason": ""},
        "数据模型包含未批准的根节点或草稿资料",
    )
    check(
        isinstance(data["sample"], dict)
        and {"/sample/" + key for key in data["sample"]} == set(requested_fields),
        "数据模型缺少申请字段或携带未获准的样本字段",
    )
    for path in paths:
        check(
            isinstance(resolve(surface["dataModel"], path), str),
            "文字字段没有对应字符串",
        )
    reason_path = tree["reason"]["value"]["@path"]
    event = tree["create"]["action"]["event"]
    check(event["context"]["reason"] == {"@path": reason_path}, "表单与动作绑定不一致")
    check(resolve(surface["dataModel"], reason_path) == "", "表单初始值异常")
    return event


def exercise(app, tenant, sid, layout, fields, validators_by_type, counts, number):
    from tests.support import client_for

    with client_for(app, tenant=tenant) as client, TestClient(app) as bot:
        grant = ok(
            client.post(
                "/api/delegates",
                json={
                    "name": "本地协议校验",
                    "hours": 1,
                    "scopes": ["surface.propose"],
                },
            )
        )
        bot.headers.update({"Authorization": "Bearer " + grant["key"]})
        request = {
            "tool": "surface.propose",
            "operation_id": f"schema_test_{number}",
            "arguments": {"sample_id": sid, "layout": layout, "fields": fields},
        }
        proposal = ok(bot.post("/api/agent/invoke", json=request))
        uri = "/api/surfaces/" + proposal["id"]
        view = ok(client.get(uri))
        check(
            view["receipt"] is None and view["sample_id"] == sid,
            "初始界面已被消费或样本不匹配",
        )
        create = view["message"]
        event = validate_surface(create, validators_by_type, counts, layout, fields)
        model = create["createSurface"]["dataModel"]
        check(
            create["createSurface"]["surfaceId"] == proposal["id"],
            "提案和渲染消息的标识不匹配",
        )
        if tenant == "hl":
            check(
                "仅可核对输入输出" in model["sample"]["evidence"],
                "仅会话范围描述不匹配",
            )
        if sid == "LC-07":
            check("缺口" in model["sample"]["evidence"], "缺证范围描述不匹配")
        ctx = deepcopy(event["context"])
        ctx["reason"] = "请核对本轮日期与原文中的时刻。"
        action = {
            "version": "1.0",
            "action": {
                "surfaceId": proposal["id"],
                "name": event["name"],
                "sourceComponentId": "create",
                "timestamp": datetime.now(timezone.utc).isoformat(),
                "context": ctx,
            },
        }
        validate(validators_by_type["renderer"], action, "action")
        answer = ok(client.post(uri + "/actions", json=action))
        validate(validators_by_type["agent"], answer["message"], "updateDataModel")
        update = answer["message"]["updateDataModel"]
        check(
            update["surfaceId"] == proposal["id"]
            and update["path"] == "/receipt"
            and update["value"]["id"] == answer["case_id"],
            "回执未绑定原界面和问题单",
        )
        check(
            ok(client.post(uri + "/actions", json=action)) == answer,
            "重复请求产生了不同回执",
        )
        check(
            ok(client.get(uri))["receipt"] == answer, "重新读取的回执与即时回执不一致"
        )
        print(
            f"通过  {tenant}/{sid}  {layout}  {len(fields)} 个动态字段，创建、动作、更新及幂等重试"
        )
        if number != 1:
            return []
        malformed = deepcopy(create)
        malformed["createSurface"]["components"][0]["id"] = "wrong-id"
        check(
            not validators_by_type["agent"].is_valid(malformed), "反例未拦截非法组件 ID"
        )
        malformed_button = deepcopy(
            next(
                c
                for c in create["createSurface"]["components"]
                if c["component"] == "Button"
            )
        )
        malformed_button["variant"] = "unsupported"
        check(
            not validators_by_type["basic"].is_valid(malformed_button),
            "反例未拦截非法按钮变体",
        )
        problems = []
        for stamp in ("2026-01-09T10:04:09", "not-a-date", "2026-02-30T12:00:00Z", 123):
            invalid = deepcopy(action)
            invalid["action"]["timestamp"] = stamp
            check(
                not validators_by_type["renderer"].is_valid(invalid),
                "反例未拦截错误时间戳",
            )
            response = client.post(uri + "/actions", json=invalid)
            if response.status_code != 422:
                problems.append(
                    f"非法 timestamp={stamp!r}，端点返回 {response.status_code}，期望 422"
                )
        return problems


def main():
    parser = argparse.ArgumentParser(
        description="用本地 A2UI v1.0 架构离线验证 FDG 动态消息"
    )
    parser.add_argument("directory", type=Path, help="四份官方 JSON 文件所在的目录")
    args = parser.parse_args()
    checks = load_schemas(args.directory)
    sys.path.insert(0, str(ROOT))
    all_fields = ["/sample/title", "/sample/score", "/sample/turns", "/sample/evidence"]
    cases = [
        ("jc", "MC-01", "evidence", all_fields),
        ("jc", "MC-02", "compact", ["/sample/evidence", "/sample/title"]),
        ("jc", "LC-07", "evidence", ["/sample/evidence"]),
        (
            "hl",
            "MC-01",
            "compact",
            ["/sample/turns", "/sample/title", "/sample/evidence"],
        ),
    ]
    counts = Counter()
    failures = []
    with TemporaryDirectory(prefix="fdg-a2ui-check-") as tmp:
        os.environ["FDG_DATA_DIR"] = tmp
        from fdg.main import create_app

        app = create_app(Path(tmp) / "validation.sqlite3", testing=True)
        for i, (tenant, sid, layout, fields) in enumerate(cases, 1):
            failures.extend(
                exercise(app, tenant, sid, layout, fields, checks, counts, i)
            )
    print(
        f"共校验 {len(cases) * 3} 条协议消息、{sum(counts.values())} 个组件，{dict(counts)}"
    )
    if failures:
        for message in failures:
            print(f"失败  {message}", file=sys.stderr)
        return 1
    print("通过  6 个 Schema 反例均被拒绝，服务端拒绝了 4 个错误时间戳。")
    return 0


if __name__ == "__main__":
    try:
        raise SystemExit(main())
    except (ValueError, KeyError, TypeError, OSError) as exc:
        print(f"校验失败  {exc}", file=sys.stderr)
        raise SystemExit(1) from None
