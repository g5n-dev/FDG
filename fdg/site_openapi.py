"""Value-free structural projection of operator-supplied OpenAPI 3 JSON documents.

Only local, typed component references are followed. The projection has no URL
loader, request executor, description fields or instance values. At most 512
operations, 512 component schemas, 12,000 fields + shapes, 20 schema levels,
20 reference hops per node, and 100,000 expanded declaration entries are
accepted. Limit errors discard the projection.
"""

from __future__ import annotations

import re

_METHODS = ("get", "post", "put", "patch", "delete", "head", "options", "trace")
_TYPES = {"object", "array", "string", "integer", "number", "boolean", "null"}
_UNIONS = ("oneOf", "anyOf", "allOf")
_NAME = re.compile(r"[\w$.-]{1,120}")
_LONG_NUMBER = re.compile(r"[0-9]{10}")
_MEDIA = re.compile(
    r"[a-zA-Z0-9*._+-]{1,60}/[a-zA-Z0-9*._+-]{1,120}"
    r"(?:; *charset=(?:utf-?8|utf-?16|us-ascii|iso-8859-1|gbk|gb18030))?",
    re.IGNORECASE,
)
_STATUS = re.compile(r"(?:default|[1-5](?:[0-9]{2}|XX))")
_SLOT = re.compile(r"\{([\w.-]{1,120})\}")
_STRUCTURE = {"properties", "items", "additionalProperties", "prefixItems", *_UNIONS}
_LIMIT = "接口清单超出结构解析上限，请拆分清单后重试。"


def _mapping(value):
    if not isinstance(value, dict) or any(not isinstance(k, str) for k in value):
        raise ValueError("接口清单中的路径或组件格式有误。")
    return value


def _name(value):
    return (
        value
        if (
            isinstance(value, str)
            and _NAME.fullmatch(value)
            and not _LONG_NUMBER.search(value)
        )
        else ""
    )


def _path(path):
    if not isinstance(path, str) or len(path) > 400 or _LONG_NUMBER.search(path):
        return False
    bare = _SLOT.sub("id", path)
    return (
        re.fullmatch(r"/[\w./:~-]*", bare)
        and "//" not in bare
        and ".." not in bare.split("/")
    )


def _child(parent, name):
    return f'{parent}["{name}"]' if "." in name else f"{parent}.{name}"


def _types(node):
    raw = node.get("type")
    if raw is not None:
        values = raw if isinstance(raw, list) else [raw]
        if values and all(isinstance(t, str) and t in _TYPES for t in values):
            kinds = set(values)
            return "|".join(sorted(kinds - {"null"})) or "null", "null" in kinds
        return "unknown", False
    if "properties" in node or "additionalProperties" in node:
        return "object", False
    if "items" in node or "prefixItems" in node:
        return "array", False
    for kind in _UNIONS:
        if kind in node:
            return kind, False
    return "unknown", False


class _Parser:
    def __init__(self, components):
        self.components = components
        self.gaps: list[str] = []
        self.budget = 12000
        self.work = 100000

    def _visit(self, entries):
        # A small input can fan out via references, even with no valid fields.
        self.work -= len(entries)
        if self.work < 0:
            raise ValueError(_LIMIT)
        return entries

    def _use(self, n=1):
        self.budget -= n
        if self.budget < 0:
            raise ValueError(_LIMIT)

    def _gap(self, text):
        if text not in self.gaps:
            self.gaps.append(text)

    def _resolve(self, node, section):
        """Reject remote, cross-category and alias-only circular references."""
        prefix = "#/components/" + section + "/"
        refs: list[str] = []
        while isinstance(node, dict) and "$ref" in node:
            ref = node["$ref"]
            if not isinstance(ref, str) or not ref.startswith(prefix):
                self._gap("仅支持同一清单中的同类组件引用。")
                return {}, ""
            name = _name(ref[len(prefix) :])
            if not name or name in refs:
                self._gap("组件引用无效或发生循环别名。")
                return {}, ""
            if len(refs) >= 20:
                raise ValueError(_LIMIT)
            if (
                _STRUCTURE.intersection(node)
                or "type" in node
                or (section == "pathItems" and node.keys() & {*_METHODS, "parameters"})
            ):
                self._gap("引用旁的附加结构需要核对。")
            refs.append(name)
            pool = self.components.get(section)
            node = pool.get(name) if isinstance(pool, dict) else None
        if not isinstance(node, dict):
            self._gap("组件缺失或结构声明无效。")
            return {}, ""
        return node, refs[0] if refs else ""

    def _fields(self, raw, path, required, *, depth=1, seen=frozenset(), omit=None):
        self._use()
        if depth > 20 or len(path) > 768:
            raise ValueError(_LIMIT)
        node, ref = self._resolve(raw, "schemas")
        kind, nullable = _types(node)
        if kind == "unknown":
            self._gap("部分字段未声明可识别的数据类型。")
        fmt = _name(node.get("format"))
        if "format" in node and not fmt:
            self._gap("部分字段格式无法安全展示。")
        field = {
            "path": path,
            "type": kind,
            "format": fmt,
            "required": required,
            "nullable": nullable
            or node.get("nullable") is True
            or (isinstance(raw, dict) and raw.get("nullable") is True),
            "ref": ref,
        }
        result = [field]
        if ref and ref in seen:
            # Recursive objects retain a typed edge back to the component.
            return result
        branch = seen | {ref} if ref else seen

        def extend(child, location, mandatory=False):
            children = self._fields(
                child, location, mandatory, depth=depth + 1, seen=branch, omit=omit
            )
            result.extend(children)
            return children[0]

        props, keys = node.get("properties", {}), node.get("required", [])
        if not isinstance(props, dict):
            self._gap("字段定义应为对象。")
            props = {}
        if not isinstance(keys, list) or not all(
            _name(key) for key in self._visit(keys)
        ):
            self._gap("必填字段清单格式有误。")
            keys = []
        required_names = set(keys)
        if required_names.difference(props) and "allOf" not in node:
            self._gap("部分必填字段缺少对应定义。")
        for name in sorted(_mapping(self._visit(props))):
            prop = props[name]
            if omit and isinstance(prop, dict) and prop.get(omit) is True:
                continue
            if _name(name):
                extend(prop, _child(path, name), name in required_names)
            else:
                self._gap("部分字段名称无法安全展示。")
        extra = node.get("additionalProperties", False)
        if isinstance(extra, dict):
            extend(extra, path + ".*")
        elif not isinstance(extra, bool):
            self._gap("动态字段定义无法识别。")
        if "items" in node:
            extend(node["items"], path + "[]")
        elif "array" in kind.split("|") and "prefixItems" not in node:
            self._gap("数组缺少元素类型定义。")
        for key in (*_UNIONS, "prefixItems"):
            if key not in node:
                continue
            parts = node[key]
            if not isinstance(parts, list) or not parts:
                self._gap("组合分支或元组定义无效。")
                continue
            for index, part in enumerate(parts):
                child = extend(part, f"{path}.{key}[{index}]")
                if kind in ("oneOf", "anyOf") and child["nullable"]:
                    field["nullable"] = True
        if node.keys() & {
            "not",
            "if",
            "then",
            "else",
            "patternProperties",
            "dependentSchemas",
            "$dynamicRef",
            "unevaluatedProperties",
        }:
            self._gap("部分条件或动态结构未展开。")
        return result

    def _parameter_schema(self, param):
        if "content" not in param:
            return param.get("schema")
        media = param["content"]
        if isinstance(media, dict) and len(media) == 1 and "schema" not in param:
            body = next(iter(media.values()))
            if isinstance(body, dict):
                return body.get("schema")
        self._gap("参数的媒体或结构声明不明确。")
        return None

    def _shapes(self, item, *, status="", method=""):
        request = not status
        item, _ = self._resolve(item, "requestBodies" if request else "responses")
        content = item.get("content", {})
        if not isinstance(content, dict):
            self._gap("请求或响应的媒体清单格式有误。")
            content = {}
        heads = []
        if not request:
            headers = item.get("headers", {})
            if not isinstance(headers, dict):
                self._gap("响应头定义格式有误。")
            else:
                for key in sorted(_mapping(self._visit(headers))):
                    if not _name(key):
                        self._gap("部分响应头名称无法安全展示。")
                        continue
                    header, _ = self._resolve(headers[key], "headers")
                    heads.extend(
                        self._fields(
                            self._parameter_schema(header),
                            _child("header", key),
                            header.get("required") is True,
                        )
                    )
        mandatory = not request or item.get("required") is True
        result = []
        for media in sorted(_mapping(self._visit(content))):
            if not _MEDIA.fullmatch(media):
                self._gap("部分媒体类型无法安全展示。")
                continue
            spec = content[media]
            schema = spec.get("schema") if isinstance(spec, dict) else None
            fields = self._fields(
                schema, "$", mandatory, omit="readOnly" if request else "writeOnly"
            )
            self._use(1 + len(heads))
            result.append(
                {
                    "name": fields[0]["ref"],
                    "media": media,
                    "status": status,
                    "fields": fields + heads,
                }
            )
        if not result:
            if request or not (
                method == "head"
                or status.startswith("1")
                or status in {"204", "205", "304"}
            ):
                self._gap("请求或响应缺少媒体与数据结构声明。")
            self._use()
            result.append({"name": "", "media": "", "status": status, "fields": heads})
        return result

    def _parameters(self, path, path_item, operation):
        # Operation-level parameters override path-level entries by (in, name).
        merged = {}
        slots = set(_SLOT.findall(path))
        for owner in (path_item, operation):
            params = owner.get("parameters", [])
            if not isinstance(params, list):
                self._gap("参数清单格式有误。")
                continue
            local = set()
            for raw in self._visit(params):
                param, _ = self._resolve(raw, "parameters")
                where, name = param.get("in"), _name(param.get("name"))
                if where not in ("path", "query", "header", "cookie") or not name:
                    self._gap("参数位置或名称无法识别。")
                    continue
                key = where, name.lower() if where == "header" else name
                if key in local:
                    self._gap("同一层级存在重名参数。")
                local.add(key)
                merged[key] = param
        fields = []
        for (where, _), param in sorted(merged.items()):
            name = param["name"]
            mandatory = param.get("required") is True
            if where == "path":
                if name not in slots or not mandatory:
                    self._gap("路径模板与必填参数声明不一致。")
                slots.discard(name)
                mandatory = True
            schema = self._parameter_schema(param)
            fields.extend(self._fields(schema, _child(where, name), mandatory))
        if slots:
            self._gap("路径模板缺少对应的参数声明。")
            for slot in sorted(slots):
                if _name(slot):
                    fields.extend(self._fields({}, _child("path", slot), True))
        return fields

    def _operation(self, path, path_item, method):
        raw = path_item[method]
        if not isinstance(raw, dict):
            self._gap("接口定义格式有误。")
            raw = {}
        op_id = _name(raw.get("operationId"))
        if "operationId" in raw and not op_id:
            self._gap("接口标识无法安全展示。")
        params = self._parameters(path, path_item, raw)
        request = self._shapes(raw["requestBody"]) if "requestBody" in raw else []
        responses = []
        replies = raw.get("responses")
        if not isinstance(replies, dict) or not replies:
            self._gap("接口未声明响应。")
        else:
            for status in sorted(_mapping(self._visit(replies))):
                if status.startswith("x-"):
                    continue
                if not _STATUS.fullmatch(status):
                    self._gap("部分响应状态无法识别。")
                    continue
                responses.extend(
                    self._shapes(replies[status], status=status, method=method)
                )
            if not responses:
                self._gap("接口未声明有效响应。")
        if raw.get("callbacks"):
            self._gap("回调接口需要单独的契约。")
        return {
            "method": method.upper(),
            "path": path,
            "operation_id": op_id,
            "parameters": params,
            "request": request,
            "responses": responses,
            "gaps": sorted(self.gaps),
        }

    def parse(self, paths):
        objects: list[dict] = []
        operations: list[dict] = []
        schemas = _mapping(self.components.get("schemas", {}))
        if len(schemas) > 512:
            raise ValueError(_LIMIT)
        for name in sorted(schemas):
            if not _name(name):
                self._gap("部分组件名称无法安全展示。")
                continue
            self._use()
            fields = self._fields(schemas[name], "$", True, seen=frozenset({name}))
            objects.append({"name": name, "status": "", "media": "", "fields": fields})
        for path in sorted(self._visit(paths)):
            if path.startswith("x-"):
                continue
            if not _path(path):
                self._gap("部分路径不是可展示的业务路径模板。")
                continue
            item, _ = self._resolve(paths[path], "pathItems")
            if not any(key in item for key in _METHODS):
                self._gap("路径缺少有效接口定义。")
            for method in _mapping(self._visit(item)):
                if method not in (
                    *_METHODS,
                    "summary",
                    "description",
                    "parameters",
                    "servers",
                ) and not method.startswith("x-"):
                    self._gap("部分接口方法或路径属性不受支持。")
            for method in _METHODS:
                if method not in item:
                    continue
                if len(operations) >= 512:
                    raise ValueError(_LIMIT)
                shared, self.gaps = self.gaps, []
                operations.append(self._operation(path, item, method))
                self.gaps = shared
        if not operations:
            self._gap("未找到可建模的接口声明。")
        return {"operations": operations, "objects": objects, "gaps": sorted(self.gaps)}


def parse_openapi(document: dict) -> dict:
    """Project a local OpenAPI 3.0/3.1 JSON document without resolving external references."""
    if not isinstance(document, dict) or not re.fullmatch(
        r"3\.[01]\.\d+", str(document.get("openapi", ""))
    ):
        raise ValueError("需要 OpenAPI 3.0 或 3.1 的 JSON 清单。")
    components = _mapping(document.get("components", {}))
    paths = _mapping(document.get("paths", {}))
    parser = _Parser(components)
    if document.get("webhooks"):
        parser._gap("独立事件通知需要单独的契约。")
    return parser.parse(paths)


def page_links(document: dict, path: str, method: str) -> list[str] | None:
    """Read declared mappings only. The caller checks each against observed pages."""
    components, paths = document.get("components", {}), document.get("paths", {})
    if not isinstance(components, dict) or not isinstance(paths, dict):
        return None
    parser = _Parser(components)
    item, _ = parser._resolve(paths.get(path), "pathItems")
    operation = item.get(method.lower())
    if parser.gaps or not isinstance(operation, dict):
        return None
    links = operation.get("x-fdg-pages", [])
    if not isinstance(links, list) or not all(isinstance(p, str) for p in links):
        return None
    return links
