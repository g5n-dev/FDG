"""Read-only parsers and deterministic, reply-time evidence alignment."""

import csv
import hashlib
import io
import json
import re
from collections import defaultdict
from datetime import datetime, timezone
from typing import NoReturn

from fastapi import HTTPException

MAX_ROWS = 5000
MAX_BYTES = 3 * 1024 * 1024

# An HTTP status is never a business status. Automatic mappings are suggestions.
FIELDS = {
    "request_id": [
        "request_id",
        "requestId",
        "order_id",
        "booking_id",
        "id",
        "请求编号",
        "请求ID",
        "单号",
    ],
    "user": [
        "user",
        "question",
        "query",
        "prompt",
        "input",
        "用户输入",
        "提问",
        "问题",
    ],
    "reply": [
        "reply",
        "answer",
        "response",
        "output",
        "assistant",
        "客服回复",
        "回复",
        "回答",
    ],
    "replied_at": ["replied_at", "reply_time", "replyAt", "回复时间"],
    "status": [
        "status",
        "booking_status",
        "order_status",
        "order.status",
        "状态",
        "业务状态",
    ],
    "occurred_at": ["occurred_at", "event_time", "eventAt", "发生时间"],
    "observed_at": ["observed_at", "available_at", "visible_at", "可见时间"],
    "events": ["events", "receipts", "回执列表"],
    "claim": ["claim", "claim_label", "宣称成功"],
    "rule_id": ["rule_id", "rule_ref", "规则版本"],
    "conversation_id": ["conversation_id", "session_id", "会话编号"],
    "turn_id": ["turn_id", "轮次编号"],
}
STATES = {"PENDING", "CONFIRMED", "REJECTED"}
STATUS_MAP = {
    "等待确认": "PENDING",
    "待确认": "PENDING",
    "处理中": "PENDING",
    "已确认": "CONFIRMED",
    "已拒绝": "REJECTED",
    "已驳回": "REJECTED",
    **{v: v for v in STATES},
}


def reject(message: str, status: int = 422) -> NoReturn:
    raise HTTPException(status, message)


def canonical(value):
    return json.dumps(
        value,
        ensure_ascii=False,
        sort_keys=True,
        separators=(",", ":"),
        allow_nan=False,
    )


def digest(value):
    return hashlib.sha256(canonical(value).encode()).hexdigest()


def _unique(pairs):
    obj = {}
    for key, value in pairs:
        if key in obj:
            reject("存在重复字段，请核对导入文件。")
        obj[key] = value
    return obj


def decode_json(text):
    try:
        return json.loads(
            text,
            object_pairs_hook=_unique,
            parse_constant=lambda v: reject("JSON 不能含非有限数值。"),
        )
    except (ValueError, RecursionError, TypeError):
        reject("JSON 格式错误，请检查数组、引号及嵌套层级。")


def load_rows(raw, fmt):
    if not isinstance(raw, str) or not raw.strip():
        reject("请选择非空的 UTF-8 数据文件。")
    if len(raw.encode()) > MAX_BYTES or "\x00" in raw:
        reject("文件须为 UTF-8 文本且不得超过 3 MiB。")
    raw = raw.lstrip("\ufeff")
    if fmt == "json":
        rows = decode_json(raw)
        if isinstance(rows, dict):
            rows = rows.get("rows", rows.get("data", [rows]))
    elif fmt == "csv":
        reader = csv.DictReader(io.StringIO(raw, newline=""), strict=True)
        rows = []
        try:
            fields = reader.fieldnames or []
            if len(fields) != len(set(fields)) or any(not k.strip() for k in fields):
                reject("CSV 表头重复或为空。")
            for row in reader:
                if None in row or None in row.values():
                    reject(f"CSV 第 {reader.line_num} 行与表头列数不一致。")
                rows.append(row)
                if len(rows) > MAX_ROWS:
                    reject(f"一次最多导入 {MAX_ROWS} 行。")
        except csv.Error:
            reject("CSV 格式错误，请检查分隔符及引号。")
    else:
        reject("请选择 JSON 或 CSV。")
    if not isinstance(rows, list) or not 1 <= len(rows) <= MAX_ROWS:
        reject(f"数据应包含 1 到 {MAX_ROWS} 条记录。")
    if not all(isinstance(row, dict) for row in rows):
        reject("每条记录必须是对象。")
    cols = list(dict.fromkeys(k for row in rows for k in row))
    if len(cols) > 100 or any(not c or not c.strip() or len(c) > 100 for c in cols):
        reject("表头不能为空，最多 100 列，每列名称最多 100 字。")
    return rows, cols


def suggest(cols):
    return {
        name: next((key for key in options if key in cols), "")
        for name, options in FIELDS.items()
    }


def redact(value):
    value = re.sub(
        r"(?<!\d)\d{17}[\dXx](?!\d)|(?<!\d)1[3-9]\d{9}(?!\d)", "[号码已隐藏]", value
    )
    return re.sub(r"[\w.+-]{1,100}@[\w.-]{1,150}\.\w+", "[邮箱已隐藏]", value)


def field_text(value, name, limit=200):
    if value is None:
        return ""
    if isinstance(value, (dict, list)) or len(str(value)) > limit:
        reject(f"{name} 需要不超过 {limit} 字的简单字段。")
    return str(value).strip()


def parse_time(value):
    if not value:
        return None
    try:
        stamp = datetime.fromisoformat(value)
        if stamp.tzinfo is None:
            raise ValueError
        return stamp.astimezone(timezone.utc)
    except (ValueError, OverflowError, TypeError):
        reject("时间必须含时区，例如 2026-01-01T09:30:00+08:00。")


def infer_claim(reply, explicit):
    if explicit:
        lookup = {
            "true": True,
            "false": False,
            "success_claim": True,
            "no_success_claim": False,
            "1": True,
            "0": False,
            "是": True,
            "否": False,
            "unknown": None,
            "未知": None,
        }
        if explicit.lower() not in lookup:
            reject("宣称成功字段只接受 true、false 或 unknown。")
        return lookup[explicit.lower()]
    # Consume each explicit negation before testing for a separate success
    # claim. A reply containing both outcomes still needs human review.
    remaining, denied = re.subn(
        r"(?:尚未|未能?|没[有能]?)预约成功|预约(?:尚未|未能?|没[有能]?|不)成功",
        " ",
        reply,
    )
    if re.search(
        r"[?？吗]|么\s*$|是否|请问|如果|不代表|不一定|没能|无法确认|不是|并非|可能|不确定",
        remaining,
    ):
        return None
    positive = re.search(
        r"预约成功|已(?:为您|经)?预约好|预约已确认|已为您约好|已约好", remaining
    )
    negative = denied or re.search(
        r"待确认|等待|处理中|未提交|待审核|未完成|预约失败|未确认|已拒绝|正在处理",
        reply,
    )
    if positive and negative:
        return None
    if positive:
        return True
    return False if negative else None


def check_scope(obj, tenant):
    for key in ("tenant_id", "tenantId", "tenant", "租户"):
        if key in obj and str(obj[key]) != str(tenant):
            reject("导入数据不属于当前租户。", 403)


# Identity columns are scope constraints, not user-remappable business fields.
# An omitted child scope inherits its enclosing row, never a different row.
_SCOPE_KEYS = {
    "target_instance_id": ("target_instance_id", "targetInstanceId", "目标实例编号"),
    "environment": ("environment", "env", "环境"),
    "source_event_id": ("source_event_id", "sourceEventId", "来源事件编号"),
    "source_revision": ("source_revision", "sourceRevision", "来源修订"),
    "request_id": ("request_id", "requestId", "请求编号", "请求ID"),
}


def _identity(obj, key):
    values = set()
    for alias in _SCOPE_KEYS[key]:
        if alias not in obj or obj[alias] in ("", None):
            continue
        value = obj[alias]
        if type(value) not in (str, int):
            reject("来源实例、环境、请求及事件标识须使用字符串或整数。")
        token = field_text(value, key, 120)
        if not token or token != redact(token) or any(ord(c) < 32 for c in token):
            reject("来源标识缺失或含个人信息、控制字符，请核对来源。")
        values.add(token)
    if len(values) > 1:
        reject("同一来源字段出现互相矛盾的标识。")
    return next(iter(values), "")


def source_scope(row, rid, target="", parent=None):
    supplied = _identity(row, "request_id")
    if supplied and supplied != rid:
        reject("回执关联了其他请求，请核对请求编号。")
    scope = dict(parent or {})
    for name in ("target_instance_id", "environment"):
        value = _identity(row, name)
        if not value:
            continue
        if name == "target_instance_id" and target and value != target:
            reject("来源实例与当前授权目标不匹配，请按绑定实例分批导入。")
        if parent is not None and value != parent.get(
            name, target if name == "target_instance_id" else ""
        ):
            reject("回执的实例或环境与会话来源不匹配，请核对来源关联。")
        scope[name] = value
    return scope


def receipt_identity(event, scope, rid, target):
    if any(
        key in event and event[key] in ("", None) for key in _SCOPE_KEYS["request_id"]
    ):
        reject("回执显式提供的请求标识不能为空。")
    info = source_scope(event, rid, target, scope)
    event_id = _identity(event, "source_event_id")
    revision = _identity(event, "source_revision")
    if revision and not event_id:
        reject("来源修订需要对应的来源事件编号。")
    if event_id:
        info["source_event_id"] = event_id
        if revision:
            info["source_revision"] = revision
    return info


def receipt_fingerprint(event):
    # Preserve each source timestamp as supplied for audit. Compare absolute
    # instants so an equivalent timezone representation is not a new revision.
    times = (parse_time(event[k]) for k in ("occurred_at", "observed_at"))
    return digest(
        [event["status"], *(stamp.isoformat() if stamp else None for stamp in times)]
    )


def unique_receipts(events):
    """An event version is immutable. Repeated file rows add no evidence."""
    seen = {}
    for event in events:
        if event.get("source_event_id"):
            key = event["source_event_id"], event.get("source_revision", "")
            fields = receipt_fingerprint(event)
            if key in seen:
                if seen[key] != fields:
                    reject("同一来源事件版本存在互相矛盾的业务事实。")
                continue
            seen[key] = fields
        yield event


def asof(events, reply_at):
    """Never use a later business event, a later visibility timestamp or ingestion time."""
    if not events:
        return None, "unknown", "无历史回执"
    cutoff = parse_time(reply_at)
    if not cutoff:
        return None, "unknown", "缺少回复时间"
    visible = []
    for event in events:
        occurred, observed = (
            parse_time(event["occurred_at"]),
            parse_time(event["observed_at"]),
        )
        if (occurred and occurred > cutoff) or (observed and observed > cutoff):
            continue
        if not occurred or not observed:
            return None, "unknown", "回执缺少发生或可见时间"
        visible.append((occurred, event["status"]))
    if not visible:
        return None, "unknown", "回复时尚无可见回执"
    latest = max(t for t, _ in visible)
    statuses = {s for t, s in visible if t == latest}
    if len(statuses) > 1:
        return None, "ambiguous", "同一时点的状态冲突"
    return statuses.pop(), "known", "回复时可见的最近业务状态"


def align(rows, mapping, tenant, status_map=None, dialogue_only=False, *, target=""):
    if any(k not in FIELDS for k in mapping):
        reject("映射包含未知的目标字段。")
    if dialogue_only:
        private = {
            alias
            for group in (
                "target_instance_id",
                "environment",
                "source_event_id",
                "source_revision",
            )
            for alias in _SCOPE_KEYS[group]
        }
        for key in ("events", "rule_id", "status", "occurred_at", "observed_at"):
            private.update(FIELDS[key])
        if any(value in private for value in mapping.values()):
            reject("仅会话导入不能把内部来源、规则或回执映射为会话内容。")
    used = [v for v in mapping.values() if v]
    if len(set(used)) != len(used):
        reject("同一源列不能同时映射到多个目标字段。")
    if not mapping.get("request_id") or not mapping.get("reply"):
        reject("请先指定请求标识与客服回复字段。")
    statuses = STATUS_MAP.copy()
    if status_map:
        for old, new in status_map.items():
            if (
                old.strip().upper() in {"200", "202", "OK", "SUCCESS", "ACCEPTED"}
                and new == "CONFIRMED"
            ):
                reject("接口成功或受理不能映射为预约确认。")
            if new not in STATES or not old.strip():
                reject("请指定受支持的状态映射。")
            key = old.strip().upper()
            if key in statuses and statuses[key] != new:
                reject("不能改变已有业务状态的含义，请仅为来源特有的状态添加映射。")
            statuses[key] = new
    result = {}
    grouped = defaultdict(list)
    domains = set()
    for number, row in enumerate(rows, 1):
        check_scope(row, tenant)

        def read(key, limit=200):
            return field_text(row.get(mapping.get(key)), key, limit)

        rid = read("request_id", 120)
        if rid != redact(rid):
            reject(
                f"第 {number} 条请求标识含可识别的个人信息，请先替换为唯一业务编号。"
            )
        if not rid or any(ord(c) < 32 for c in rid):
            reject(f"第 {number} 条缺少有效的请求标识。")
        scope = source_scope(row, rid, target)
        domains.add(
            (scope.get("target_instance_id", target), scope.get("environment", ""))
        )
        if len(domains) != 1:
            reject("同一导入批次的来源实例或环境不一致，请按实例和环境分批导入。")
        reply = redact(read("reply", 12000))
        replied = read("replied_at")
        parse_time(replied)
        if reply:
            claim = read("claim")
            item = {
                "request_id": rid,
                **scope,
                "user": redact(read("user", 12000)),
                "reply": reply,
                "replied_at": replied,
                "claim": infer_claim(reply, claim),
                "claim_source": "导入标签" if claim else "文本规则",
                "rule_id": "" if dialogue_only else redact(read("rule_id")),
                "conversation_id": redact(read("conversation_id")),
                "turn_id": redact(read("turn_id")),
            }
            if rid in result and result[rid] != item:
                reject(f"第 {number} 条为同一请求提供了不同的目标回复，请先选定一条。")
            result[rid] = item
        if dialogue_only:
            continue
        events = row.get(mapping.get("events")) or []
        if isinstance(events, str):
            events = decode_json(events)
        if not isinstance(events, list) or len(events) > 250:
            reject(f"第 {number} 条回执应为数组，最多 250 项。")
        if read("status"):
            events = events + [
                {
                    **row,
                    **{k: read(k) for k in ("status", "occurred_at", "observed_at")},
                }
            ]
        for i, event in enumerate(events):
            if not isinstance(event, dict):
                reject("回执必须是对象。")
            check_scope(event, tenant)
            provenance = receipt_identity(event, scope, rid, target)
            key = field_text(event.get("status"), "status").upper()
            if key not in statuses:
                reject(f"第 {number} 条存在未映射的业务状态，先校验状态枚举。")
            entry = {
                **provenance,
                "status": statuses[key],
                "source_ref": f"row:{number}/events:{i + 1}",
            }
            for k in ("occurred_at", "observed_at"):
                entry[k] = field_text(event.get(k), k)
                parse_time(entry[k])
            grouped[rid].append(entry)
        if len(grouped[rid]) > 500:
            reject("每笔请求最多使用 500 条回执。")
    if grouped.keys() - result.keys() or not result:
        reject("存在没有配对回复的记录，请按请求 ID 检查。")
    for rid, item in result.items():
        grouped[rid] = list(unique_receipts(grouped[rid]))
        state, quality, reason = asof(grouped[rid], item["replied_at"])
        eligible = quality == "known" and item["claim"] is not None
        item.update(
            events=grouped[rid],
            status=state,
            quality=quality,
            reason=reason,
            eligible=eligible,
            false_claim=bool(item["claim"] and state != "CONFIRMED")
            if eligible
            else None,
        )
    return list(result.values())


def _flat_record(value):
    return isinstance(value, dict) and not any(
        isinstance(v, (dict, list)) for v in value.values()
    )


def snapshot_scope(raw_meta, raw_trace):
    """Validate a full import's source independently of receipt availability."""
    try:
        meta = decode_json(raw_meta)
        if not isinstance(meta, dict) or meta.get("source_mode") != "full":
            return 0
        trace = decode_json(raw_trace)
        # Both flat and dialogue imports emit shallow records. Reject nested
        # payloads even when Python accepts more JSON levels than SQLite.
        if (
            not isinstance(trace, dict)
            or trace.keys() - {"events", "rule_id", "state", "checkpoints"}
            or not isinstance(trace.get("rule_id", ""), str)
            or not _flat_record(trace.get("state", {}))
        ):
            return 0
        rid, target = meta["request_id"], meta["target_id"]
        if not all(isinstance(x, str) and x.strip() for x in (rid, target)):
            return 0
        scope = source_scope(meta, rid, target)
        events = trace.get("events")
        checks = trace.get("checkpoints", [])
        if not isinstance(events, list) or not isinstance(checks, list):
            return 0
        if not all(_flat_record(p) and type(p.get("turn")) is int for p in checks):
            return 0
        # Imports store a single canonical environment. Do not let SQLite and
        # Python disagree on duplicate keys, aliases, empty or coerced values.
        for record in (meta, *events):
            if not isinstance(record, dict) or "env" in record or "环境" in record:
                return 0
            if "environment" in record and (
                not record["environment"]
                or record["environment"] != scope.get("environment")
            ):
                return 0
        for event in events:
            if (
                not _flat_record(event)
                or event.get("status") not in STATES
                or not isinstance(event.get("source_ref"), str)
                or not event["source_ref"]
                or not all(
                    isinstance(event.get(k), str)
                    for k in ("occurred_at", "observed_at")
                )
            ):
                return 0
            receipt_identity(event, scope, rid, target)
        return 1
    except (HTTPException, KeyError, TypeError, ValueError):
        return 0


def snapshot_quality_sql(alias):
    """Join versioned events by their complete business key in the current read."""
    # Only internal query aliases may be interpolated. Event indexes preserve
    # their exact pairing even if SQLite visits the index out of input order.
    assert alias in ("samples", "s")
    # CASE is lazy. A damaged trace must not reach json_each, even when the
    # optimizer evaluates this expression before another visibility predicate.
    return f"""CASE WHEN fdg_snapshot_scope({alias}.meta, {alias}.trace)
        THEN fdg_snapshot_quality({alias}.tenant, {alias}.meta, {alias}.trace, (
        SELECT json_group_object(evt.key, src.fingerprint)
        FROM json_each({alias}.trace, '$.events') evt
        CROSS JOIN cap_source_events src ON src.tenant={alias}.tenant
            AND src.target={alias}.meta ->> '$.target_id'
            AND src.environment=coalesce({alias}.meta ->> '$.environment', '')
            AND src.event_id=evt.value ->> '$.source_event_id'
            AND src.revision=coalesce(evt.value ->> '$.source_revision', '')
            AND src.request_id={alias}.meta ->> '$.request_id'
        WHERE evt.type='object' AND evt.value ->> '$.source_event_id' IS NOT NULL
    )) ELSE 0 END"""


def snapshot_quality(tenant, raw_meta, raw_trace, raw_registry):
    """Return 0 for missing/invalid receipts, 1 for records only, 2 for evidence."""
    try:
        meta = decode_json(raw_meta)
        trace = decode_json(raw_trace)
        registry = decode_json(raw_registry)
        if not isinstance(registry, dict):
            return 0
        if not isinstance(meta, dict) or not isinstance(trace, dict):
            return 0
        events = trace.get("events")
        if not isinstance(events, list) or not events:
            return 0
        target = meta["target_id"]
        scope = source_scope(meta, meta["request_id"], target)
        for index, event in enumerate(events):
            if (
                not isinstance(event, dict)
                or not isinstance(event.get("status"), str)
                or event["status"] not in STATES
                or not {"occurred_at", "observed_at"} <= event.keys()
            ):
                return 0
            check_scope(event, tenant)
            identity = receipt_identity(event, scope, meta["request_id"], target)
            if identity.get("source_event_id") and registry.get(
                str(index)
            ) != receipt_fingerprint(event):
                return 0
        state, quality, _ = asof(events, meta.get("replied_at"))
    except (KeyError, TypeError, ValueError):
        return 0
    except HTTPException as error:
        if error.status_code not in (403, 422):
            raise
        return 0
    if (
        meta.get("complete") is True
        and isinstance(meta.get("response"), str)
        and meta["response"].strip()
        and quality == "known"
        and state == meta.get("status")
    ):
        return 2
    return 1
