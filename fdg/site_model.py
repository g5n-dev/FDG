"""Project value-free browser observations into tenant drafts and shared schema keys."""

import re
import unicodedata
from itertools import combinations

from .cap_alignment import digest, redact
from .site_contract import Site, openapi_document
from .site_openapi import page_links, parse_openapi

_KIND = {"home": "首页", "list": "列表", "detail": "详情", "other": "页面"}
_TYPES = {"text", "number", "date", "boolean", "enum", "unknown"}
_SENSITIVE = re.compile(
    r"口令|密码|密钥|验证码|通行码|令牌|password|passwd|token|secret|cookie|authorization|https?://",
    re.IGNORECASE,
)


def _normal(text):
    return " ".join(unicodedata.normalize("NFKC", text).split()).strip(" :：*")


def _fields(raw):
    # Never pass through input elements, values or arbitrary browser properties.
    columns = {}
    for field in raw:
        label = _normal(field["label"])
        if (
            not label
            or len(label) > 48
            or _SENSITIVE.search(label)
            or redact(label) != label
        ):
            continue
        kind = field["type"]
        if kind not in _TYPES:
            raise ValueError("invalid field type")
        key = label.casefold()
        prior = columns.get(key)
        if prior and prior["type"] != kind:
            prior["type"] = "unknown"
        else:
            columns[key] = {"label": label, "type": kind}
    if len(columns) > 80:
        raise ValueError("too many fields")
    return [columns[k] for k in sorted(columns)]


def _links(pages):
    keys: dict[str, set[str]] = {}
    for page in pages:
        for field in page["fields"]:
            name = field["label"]
            if len(name) >= 3 and re.search(r"(编号|编码|单号|号|_id|Id|ID)$", name):
                keys.setdefault(name, set()).add(page["name"])
    return [
        {"source": a, "target": b, "field": label}
        for label, names in sorted(keys.items())
        for a, b in combinations(sorted(names), 2)
    ]


def project_contracts(site, pages):
    """Join an approved schema export to observed pages, never to a login or a record."""
    if not site.openapi_file:
        return None
    try:
        document = openapi_document(site)
        result = parse_openapi(document)
        visible = {p["path"] for p in pages}
        for op in result["operations"]:
            links = page_links(document, op["path"], op["method"])
            op["pages"] = []
            if links is None or not visible.issuperset(links):
                op["gaps"].append("声明关联的页面未读取或不在本次授权中。")
            else:
                op["pages"] = sorted(set(links))
        result["declared"] = len(result["operations"])
        result["modeled"] = sum(not op["gaps"] for op in result["operations"])
        return result
    except (ValueError, RecursionError, TypeError, KeyError, OverflowError):
        # Parse errors can contain paths, examples or malformed input. Do not
        # pass diagnostics from an untrusted document on to the workbench.
        return {
            "operations": [],
            "objects": [],
            "declared": 0,
            "modeled": 0,
            "gaps": [
                "未能读取完整的接口清单，请核对本地 OpenAPI 3 文件、格式和大小限制。"
            ],
        }


def _features(pages, contracts=None):
    # Exclude origin, route spelling, tenant, sample IDs and menu order. Scope by
    # product separately. A page with no fields is still a structural feature.
    for page in pages:
        obj = [_normal(page["name"]).casefold(), page["kind"]]
        title = page["name"] + " · " + _KIND[page["kind"]]
        yield digest(obj), title, "page", None
        for field in page["fields"]:
            label = field["label"]
            yield (
                digest([*obj, label.casefold()]),
                title + " · " + label,
                field["type"],
                field,
            )
    if contracts:
        # One feature per operation/object. Its value covers all parameter,
        # media, response, nested field and local reference definitions.
        # Shared templates have no paths, operation or property names.
        sources = {p["path"]: (_normal(p["name"]).casefold(), p["kind"]) for p in pages}
        for op in contracts["operations"]:
            identity = [op["method"], op["path"]]
            structure = {**op, "pages": sorted(sources[p] for p in op["pages"])}
            yield (
                digest(["api", *identity]),
                "接口 " + " ".join(identity),
                digest(structure),
                None,
            )
        for shape in contracts["objects"]:
            yield (
                digest(["object", shape["name"]]),
                "数据对象 " + shape["name"],
                digest(shape),
                None,
            )


def schema(pages, contracts=None):
    """Only opaque feature keys and their enumerated types cross installations."""
    result = {}
    for key, _, kind, _ in _features(pages, contracts):
        result[key] = kind if result.get(key, kind) == kind else "unknown"
    return result


def report_version(binding, report):
    return digest([binding, {k: v for k, v in report.items() if k != "model_version"}])[
        :16
    ]


def build_report(
    site: Site, raw, binding, previous=None, template=None, contracts=None
):
    rules = {p.path: p for p in site.pages}
    pages = []
    names = {}
    for item in raw["pages"]:
        path = item["path"]
        if path not in rules:
            raise ValueError("unexpected page")
        menu = item.get("menu", "")
        if rules[path].name:
            names[path] = rules[path].name
        elif (
            re.fullmatch(r"[^\W\d]+(?:[ -][^\W\d]+)*", menu)
            and len(menu) <= 31
            and not _SENSITIVE.search(menu)
        ):
            names[path] = menu
    seen = set()
    identities = set()
    gaps = list(dict.fromkeys(raw["gaps"]))
    for item in raw["pages"]:
        path = item["path"]
        if path in seen or path not in rules:
            raise ValueError("invalid page observation")
        seen.add(path)
        rule = rules[path]
        fields = _fields(item["fields"])
        # A numbered detail may inherit its visible list's menu caption,
        # never the actual detail link text (which can contain a customer value).
        parent = path.removesuffix("/{id}")
        name = names.get(path) or names.get(parent) or parent or path
        kind = rule.kind or ("detail" if "{id}" in path else item.get("kind", "other"))
        if kind not in _KIND:
            raise ValueError("unexpected page kind")
        identity = (_normal(name).casefold(), kind)
        if identity in identities:
            gaps.append(f"{name} · {_KIND[kind]}存在同名页面，请在授权清单中区分名称")
        identities.add(identity)
        if not fields and kind != "home":
            gaps.append(f"{name} · {_KIND[kind]}未读到可用字段")
        pages.append({"name": name, "kind": kind, "path": path, "fields": fields})
    for path in sorted(rules.keys() - seen):
        gaps.append(
            f"未读取 {rules[path].name} · {path}"
            if rules[path].name
            else f"未读取 {path}"
        )
    if not pages:
        raise ValueError("no visible pages")
    pages.sort(key=lambda page: page["path"])
    if contracts is not None:
        missing_contracts = contracts["declared"] - contracts["modeled"]
        if missing_contracts:
            gaps.append(f"{missing_contracts} 个接口的请求、响应或页面关联尚待核对。")
        if contracts["gaps"]:
            gaps.append("接口清单或数据对象不完整，请查看接口建模缺口。")
    current = schema(pages, contracts)
    fingerprint = digest(["fdg/site@1", site.product, site.version, current])[:16]
    prior = (
        schema(previous["pages"], previous.get("contracts")) if previous else template
    )
    basis = "tenant" if previous else "template" if template else "none"
    diff: dict = {"added": [], "changed": [], "missing": [], "reused": 0}
    match = "new"
    if prior:
        before = (
            {
                key: title
                for key, title, *_ in _features(
                    previous["pages"], previous.get("contracts")
                )
            }
            if previous
            else {}
        )
        titles = {key: title for key, title, *_ in _features(pages, contracts)}
        diff["added"] = sorted(titles[k] for k in current.keys() - prior.keys())
        missing = prior.keys() - current.keys()
        # A participant cannot enumerate another installation's missing labels.
        if missing:
            diff["missing"] = (
                sorted(before[k] for k in missing)
                if previous
                else [f"通用模板有 {len(missing)} 项未在本次读取到"]
            )
        same = current.keys() & prior.keys()
        diff["changed"] = sorted(titles[k] for k in same if current[k] != prior[k])
        diff["reused"] = len(same) - len(diff["changed"])
        for key, _, kind, field in _features(pages):
            if field and kind == "unknown" and prior.get(key) in _TYPES - {"unknown"}:
                field["suggestion"] = prior[key]
        if same:
            match = "exact" if current == prior and not gaps else "partial"
    candidates = _links(pages)
    if len(candidates) > 200:
        gaps.append("候选关联超过 200 条，请缩小范围后重试")
        if match == "exact":
            match = "partial"
    report = {
        "product": site.product,
        "version": site.version,
        "fingerprint": fingerprint,
        "basis": basis,
        "match": match,
        "pages": pages,
        "candidates": candidates[:200],
        "gaps": gaps,
        "diff": diff,
    }
    if contracts is not None:
        report["contracts"] = contracts
    report["model_version"] = report_version(binding, report)
    return report
