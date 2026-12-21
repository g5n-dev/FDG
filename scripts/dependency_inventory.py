"""Compare FDG declarations, locks and local package metadata without network access."""

import argparse
import json
import re
import stat
from collections import deque
from html.parser import HTMLParser
from importlib import metadata
from pathlib import Path, PurePosixPath
from urllib.parse import urlsplit

from packaging.requirements import Requirement
from packaging.utils import canonicalize_name

NPM_PATH = re.compile(
    r"(?:node_modules/(?:@[\w.-]+/)?[\w.-]+/)*node_modules/(?:@[\w.-]+/)?[\w.-]+"
)
DIRECT_KEYS = ("dependencies", "devDependencies", "optionalDependencies")
CHILD_KEYS = ("dependencies", "optionalDependencies")
PEER_KEYS = ("peerDependencies", "peerDependenciesMeta")
EXACT_NPM = re.compile(r"\d+\.\d+\.\d+(?:[-+][\w.+-]+)?")
NOTICE = re.compile(
    r"^(?:licen[sc]e|notice|copying|copyright|authors)(?:[_.-]|$)", re.IGNORECASE
)
RESOURCE_NOTICE = re.compile(r"(.+)\.(?:legal|licen[sc]e|notice)\.txt", re.IGNORECASE)


def _label(value):
    if not isinstance(value, str) or len(value) > 240 or "\n" in value:
        return None
    value = value.strip()
    if value.upper() in {"", "UNKNOWN", "NONE", "NOASSERTION", "UNLICENSED"}:
        return None
    return value


def _regular(path):
    try:
        info = path.lstat()
    except FileNotFoundError:
        return False
    return stat.S_ISREG(info.st_mode) and info.st_size > 0


def _json(path):
    def unique(pairs):
        result = dict(pairs)
        if len(result) != len(pairs):
            raise ValueError("元数据中有重复字段。")
        return result

    if not _regular(path):
        raise ValueError("元数据必须是非空的普通文件。")
    return json.loads(path.read_text(encoding="utf-8"), object_pairs_hook=unique)


def _metadata_path(root, relative):
    # Lockfile entries and RECORD rows are data. Do not follow links into another tree.
    path = root
    for part in relative.split("/"):
        if part in ("", ".", "..") or "\\" in part or ":" in part:
            raise ValueError("无效的元数据路径。")
        path = path / part
        if path.is_symlink():
            raise ValueError("请使用无符号链接的独立安装目录。")
    return path


def _python_notices(distribution):
    candidates = []
    for entry in distribution.files or ():
        parts = entry.parts
        if (
            len(parts) < 2
            or not parts[0].endswith(".dist-info")
            or not NOTICE.match(entry.name)
        ):
            continue
        relative = "/".join(parts)
        if _regular(_metadata_path(Path(distribution.locate_file("")), relative)):
            candidates.append(relative)
    return sorted(candidates)


def _python(line):
    req = Requirement(line)
    pins = list(req.specifier)
    if len(pins) != 1 or pins[0].operator != "==" or "*" in pins[0].version or req.url:
        raise ValueError("需要精确锁定的 Python 包版本。")
    entry = {"name": req.name, "version": pins[0].version}
    if req.marker and not req.marker.evaluate():
        return {**entry, "state": "other_platform", "marker": str(req.marker)}
    if req.extras:
        entry["extras"] = sorted(req.extras)
    try:
        installed = metadata.distribution(req.name)
    except metadata.PackageNotFoundError:
        return {**entry, "state": "missing"}
    if installed.version != entry["version"]:
        return {**entry, "state": "mismatch", "installed": installed.version}
    info = installed.metadata
    classifiers = [
        v for v in info.get_all("Classifier", []) if v.startswith("License :: ")
    ]
    label = _label(info.get("License-Expression")) or _label(" / ".join(classifiers))
    raw = info.get("License", "")
    if not label and len(raw) <= 120:
        label = _label(raw)
    return {
        **entry,
        "state": "matched",
        "license": label,
        "declared_license_files": info.get_all("License-File", []),
        "notice_candidates": _python_notices(installed),
    }


def _lines(path):
    for line in path.read_text(encoding="utf-8").splitlines():
        if line.strip() and not line.lstrip().startswith("#"):
            yield line.strip()


def _check_python(root, python, issues):
    pins = {}
    installed = {}
    pending = deque()
    for item in python:
        if item["state"] != "other_platform":
            name = canonicalize_name(item["name"])
            if name in pins:
                raise ValueError("同平台 Python 依赖重复锁定。")
            pins[name] = item["version"]
            if item["state"] == "matched":
                installed[name] = item["name"]
                pending.append((name, ""))
                pending.extend(
                    (name, canonicalize_name(x)) for x in item.get("extras", ())
                )

    checked = set()

    def check(source, raw, extra=""):
        if (source, raw) in checked:
            return
        req = Requirement(raw)
        if req.marker and not req.marker.evaluate({"extra": extra}):
            return
        checked.add((source, raw))
        target = canonicalize_name(req.name)
        version = pins.get(target)
        if req.url or not version or version not in req.specifier:
            issues.append(
                {"source": source, "name": req.name, "reason": "lock_conflict"}
            )
        elif target in installed:
            pending.extend((target, canonicalize_name(x)) for x in sorted(req.extras))

    for name in ("requirements.txt", "requirements-dev.txt"):
        path = _metadata_path(root, name)
        if not path.exists():
            issues.append({"source": name, "name": name, "reason": "missing_manifest"})
            continue
        for text in _lines(path):
            if name == "requirements-dev.txt" and text == "-r requirements.txt":
                continue
            check(name, text)
    # An extra can be selected by a later dependency, including through a
    # cycle. Evaluate only requested extras and each active edge once.
    visited = set()
    while pending:
        name, extra = pending.popleft()
        if (name, extra) in visited:
            continue
        visited.add((name, extra))
        for raw in metadata.requires(installed[name]) or ():
            check(installed[name], raw, extra)


def _validate_peer_flags(manifest):
    # JSON number 1 compares equal to True in Python. Validate both records
    # before comparing a package's declarations with its lock entry.
    for entry in manifest.get("peerDependenciesMeta", {}).values():
        if not isinstance(entry.get("optional", False), bool):
            raise TypeError("同级依赖的可选标记无效。")


def _npm_package(frontend, path, data, direct):
    if not NPM_PATH.fullmatch(path) or data.get("link"):
        raise ValueError("需要普通 npm 安装位置。")
    if any(not isinstance(data.get(k, False), bool) for k in ("dev", "optional")):
        raise ValueError("安装标记不完整。")
    if not isinstance(data["version"], str) or not data["version"].strip():
        raise ValueError("安装版本缺失。")
    name = data.get("name", path.rpartition("node_modules/")[2])
    item = {
        "name": name,
        "path": path,
        "version": data["version"],
        "license": _label(data.get("license")),
        "kind": "direct" if path in direct else "indirect",
        "development": data.get("dev", False),
        "optional": data.get("optional", False),
        "notice_candidates": [],
    }
    package = _metadata_path(frontend, path + "/package.json")
    if not package.exists():
        item["state"] = (
            "optional_absent"
            if item["optional"] and not package.parent.exists()
            else "missing"
        )
        return item
    installed = _json(package)
    _validate_peer_flags(installed)
    for key in ("name", "version", "license"):
        value = installed.get(key)
        if key == "license":
            value = _label(value)
        if value != item[key]:
            item["state"] = key + "_mismatch"
            return item
    if any(
        installed.get(key, {}) != data.get(key, {}) for key in CHILD_KEYS + PEER_KEYS
    ):
        item["state"] = "dependencies_mismatch"
        return item
    item["state"] = "matched"
    item["notice_candidates"] = sorted(
        p.name for p in package.parent.iterdir() if NOTICE.match(p.name) and _regular(p)
    )
    return item


def _npm_target(packages, ancestor, name):
    while True:
        path = (ancestor + "/" if ancestor else "") + "node_modules/" + name
        if path in packages:
            return path
        if not ancestor:
            return None
        ancestor = ancestor.rpartition("node_modules/")[0].rstrip("/")


def _compiled_files(root):
    # Inspect metadata only, never resource contents. Unlike a recursive glob,
    # enumeration errors must not silently hide an entire subtree.
    pending = [root]
    while pending:
        directory = pending.pop()
        notices = []
        files = []
        manifest = None
        for path in directory.iterdir():
            info = path.lstat()
            mode = info.st_mode
            if stat.S_ISLNK(mode):
                raise ValueError("请使用无符号链接的独立安装目录。")
            if path.name == "package.json":
                manifest = _json(path)
                if not isinstance(manifest, dict):
                    raise ValueError("内嵌清单必须是 JSON 对象。")
            elif stat.S_ISDIR(mode):
                pending.append(path)
            elif not stat.S_ISREG(mode):
                raise ValueError("内嵌资源必须是普通文件。")
            elif (
                NOTICE.match(path.name)
                and info.st_size
                and not RESOURCE_NOTICE.fullmatch(path.name)
            ):
                notices.append(path.name)
            else:
                files.append((path.name, info.st_size))
        yield directory, manifest, sorted(notices), files


def _resource_notices(resources):
    # A bundled foo.js.LEGAL.txt only points to its exact sibling, never to
    # every file in the enclosing package or a namesake in another host.
    nonempty = {row["path"] for row in resources if row["bytes"]}
    candidates = []
    for row in resources:
        path = row["path"]
        match = RESOURCE_NOTICE.fullmatch(path)
        if match and path in nonempty:
            sibling = match.group(1)
            candidates.append(
                {"path": path, "resource": sibling if sibling in nonempty else None}
            )
    return candidates


def _next_compiled(frontend, npm):
    # These manifests are not lock entries. Never substitute a similarly
    # named installed package's version, license or notice for an embedded copy.
    hosts = [
        {k: item[k] for k in ("path", "version", "state")}
        for item in npm
        if item["name"] == "next"
    ]
    lock_names = {item["name"] for item in npm}
    records = []
    resources = []
    unpaired = []
    unmanifested = []
    for host in hosts:
        if host["state"] != "matched":
            continue
        root = _metadata_path(frontend, host["path"] + "/dist/compiled")
        directories = set()
        covered = set()
        # Walk parents first. A manifest under one @scope sibling gives no
        # information about a different sibling or files in the scope itself.
        nearest = {}
        for directory, manifest, notices, files in _compiled_files(root):
            path = directory.relative_to(frontend).as_posix()
            nearest[directory] = (
                path + "/package.json"
                if manifest is not None
                else nearest.get(directory.parent)
            )
            resources.extend(
                {
                    "path": path + "/" + name,
                    "bytes": size,
                    "nearest_manifest": nearest[directory],
                }
                for name, size in files
            )
            if directory.parent == root:
                directories.add(path)
            if manifest is None:
                unpaired.extend(path + "/" + name for name in notices)
                continue
            if directory != root:
                top = root / directory.relative_to(root).parts[0]
                covered.add(top.relative_to(frontend).as_posix())
            name = _label(manifest.get("name"))
            version = _label(manifest.get("version"))
            records.append(
                {
                    "path": path,
                    "name": name,
                    "version": version if EXACT_NPM.fullmatch(version or "") else None,
                    "license": _label(manifest.get("license")),
                    "in_lock_by_name": name in lock_names if name else None,
                    "notice_candidates": notices,
                }
            )
        if not covered:
            raise ValueError("未采集到 Next 内嵌包清单。")
        unmanifested.extend(directories - covered)
    records.sort(key=lambda row: row["path"])
    resources.sort(key=lambda row: row["path"])
    state = "not_in_lock"
    if hosts:
        state = "review_required" if records else "not_installed"
        if any(h["state"] not in ("matched", "optional_absent") for h in hosts):
            state = "unverified"
    return {
        "status": state,
        "hosts": hosts,
        "records": records,
        "resources": resources,
        "resource_notice_candidates": _resource_notices(resources),
        "unmanifested_resources": [
            row["path"] for row in resources if row["nearest_manifest"] is None
        ],
        "unlisted_names": sorted(
            {r["name"] for r in records if r["in_lock_by_name"] is False}
        ),
        "missing_name": sum(not r["name"] for r in records),
        "missing_version": sum(not r["version"] for r in records),
        "missing_license": sum(not r["license"] for r in records),
        "missing_notice_candidates": [
            r["path"] for r in records if not r["notice_candidates"]
        ],
        "standalone_notice_candidates": sorted(unpaired),
        "unmanifested_roots": sorted(unmanifested),
    }


def _check_npm(frontend, packages, issues, absent):
    manifest = _metadata_path(frontend, "package.json")
    if not manifest.exists():
        issues.append(
            {"source": "npm", "name": "package.json", "reason": "missing_manifest"}
        )
    else:
        declared = _json(manifest)
        _validate_peer_flags(declared)
        for key in DIRECT_KEYS + PEER_KEYS:
            actual = declared.get(key, {})
            locked = packages[""].get(key, {})
            for name in sorted(actual.keys() | locked.keys()):
                if actual.get(name) != locked.get(name):
                    issues.append(
                        {"source": key, "name": name, "reason": "lock_conflict"}
                    )

    # A required edge from a present parent takes precedence over an
    # inconsistent optional flag on the selected lock entry.
    def check(path, dep, spec, *, peer=False, optional=False):
        ancestor = path.rpartition("node_modules/")[0].rstrip("/") if peer else path
        candidate = _npm_target(packages, ancestor, dep)
        if not candidate:
            if peer and optional:
                return
            reason = "missing_lock_entry"
        elif candidate in absent and not optional and path not in absent:
            reason = "required_package_absent"
        elif EXACT_NPM.fullmatch(spec) and packages[candidate]["version"] != spec:
            reason = "pin_mismatch"
        else:
            return
        issues.append({"source": path or "npm", "name": dep, "reason": reason})

    # Peer packages resolve beside or above their consumer, never inside it.
    # Ranges are resolved by npm ci. Exact pins must also match the selected node.
    for path, data in sorted(packages.items()):
        _validate_peer_flags(data)
        keys = CHILD_KEYS if path else DIRECT_KEYS
        dependencies = {k: v for key in keys for k, v in data.get(key, {}).items()}
        for dep, spec in dependencies.items():
            check(path, dep, spec, optional=dep in data.get("optionalDependencies", {}))
        for dep, spec in data.get("peerDependencies", {}).items():
            optional = (
                data.get("peerDependenciesMeta", {}).get(dep, {}).get("optional", False)
            )
            check(path, dep, spec, peer=True, optional=optional)


def inventory(root):
    python = [
        _python(line) for line in _lines(_metadata_path(root, "requirements-dev.lock"))
    ]
    frontend = _metadata_path(root, "frontend")
    packages = _json(_metadata_path(frontend, "package-lock.json"))["packages"]
    direct = {
        "node_modules/" + name
        for key in DIRECT_KEYS
        for name in packages[""].get(key, {})
    }
    if not python or not direct or not direct.issubset(packages):
        raise ValueError("锁文件缺少依赖，无法核对。")
    npm = [
        _npm_package(frontend, path, data, direct)
        for path, data in sorted(packages.items())
        if path
    ]
    issues = [
        {"source": "npm", "name": item["path"], "reason": item["state"]}
        for item in npm
        if item["state"] not in ("matched", "optional_absent")
    ]
    _check_python(root, python, issues)
    absent = {item["path"] for item in npm if item["state"] == "optional_absent"}
    _check_npm(frontend, packages, issues, absent)
    unresolved = sum(
        not p.get("license") and p.get("state") != "other_platform"
        for p in python + npm
    )
    return {
        "scope": "离线核对声明、锁定项和已安装包元数据。Next 内嵌清单另见 next_compiled。文件名仅供定位，未查正文、打包内容、版权归属或分发授权。",
        "status": "attention" if issues or unresolved else "metadata_checked",
        "unresolved": unresolved,
        "discrepancies": issues,
        "other_platform": sum(p["state"] == "other_platform" for p in python),
        "optional_absent": sum(p["state"] == "optional_absent" for p in npm),
        "missing_notice_candidates": {
            kind: [
                p[key]
                for p in records
                if p["state"] == "matched" and not p["notice_candidates"]
            ]
            for kind, records, key in (("python", python, "name"), ("npm", npm, "path"))
        },
        "python": python,
        "npm": npm,
        "next_compiled": _next_compiled(frontend, npm),
    }


# A static marker, not evidence that code ran or a grant of rights. Require
# the renderer's own field pair, not a bare version found in unrelated JS.
RENDERER = re.compile(
    r'\bversion:\s*"([\w.+-]{1,100})",\s*rendererPackageName:\s*"react-dom"'
)


# FDG targets modern, scripting-enabled browsers. Preserve every source for
# attribution, but don't let inert markup qualify the entry page.
_INERT_CONTAINERS = {
    "template",
    "noscript",
    "textarea",
    "title",
    "iframe",
    "noembed",
    "noframes",
    "xmp",
}
_CLASSIC_TYPES = {
    "",
    "text/javascript",
    "application/javascript",
    "text/ecmascript",
    "application/ecmascript",
}


def _local_resource(urls):
    if len(urls) != 1 or not urls[0]:
        raise ValueError("静态资源地址不明确。")
    url = urlsplit(urls[0])
    if url.scheme or url.netloc or ".." in url.path.split("/"):
        raise ValueError("请单独核对外部资源。")
    return url.path


class _PageSources(HTMLParser):
    def __init__(self):
        super().__init__()
        self.sources: set[str] = set()
        self.stylesheets: set[str] = set()
        self.candidates: set[str] = set()
        self.inert: list[str] = []

    def handle_endtag(self, tag):
        if self.inert and self.inert[-1] == tag:
            self.inert.pop()

    def handle_starttag(self, tag, attrs):
        if tag in _INERT_CONTAINERS:
            self.inert.append(tag)
        if tag == "base":
            raise ValueError("请单独核对非默认的资源基址。")
        if tag == "link":
            rel = {
                token
                for k, v in attrs
                if k == "rel"
                for token in (v or "").lower().split()
            }
            if "stylesheet" in rel or (
                "preload" in rel
                and any(
                    k == "as" and (v or "").strip().lower() == "style" for k, v in attrs
                )
            ):
                self.stylesheets.add(
                    _local_resource([v for k, v in attrs if k == "href"])
                )
            return
        if tag != "script":
            return
        urls = [v for k, v in attrs if k == "src"]
        if not urls:
            return
        src = _local_resource(urls)
        self.sources.add(src)
        types = [(v or "").strip().lower() for k, v in attrs if k == "type"]
        if self.inert or len(types) > 1:
            return
        kind = types[0] if types else ""
        if kind == "module" or (
            kind in _CLASSIC_TYPES and not any(k == "nomodule" for k, _ in attrs)
        ):
            self.candidates.add(src)


def _renderer_versions(path):
    markers = RENDERER.findall(path.read_text(encoding="utf-8"))
    return sorted({v for v in markers if EXACT_NPM.fullmatch(v)})


def _export_inventory(frontend, export, report):
    root = _metadata_path(frontend, export)
    resources = []
    pending = [root]
    while pending:
        for entry in pending.pop().iterdir():
            info = entry.lstat()
            if stat.S_ISDIR(info.st_mode):
                pending.append(entry)
            elif stat.S_ISREG(info.st_mode):
                resources.append(
                    {"path": entry.relative_to(root).as_posix(), "bytes": info.st_size}
                )
            else:
                raise ValueError("请提供无链接、无特殊文件的静态导出。")
    resources.sort(key=lambda row: row["path"])
    files = {r["path"] for r in resources if r["bytes"]}
    # Resolve references against this enumeration only. Never fetch a URL or
    # read an arbitrary file named by HTML, including on a case-folding host.
    scripts = {k: [] for k in sorted(files) if k.endswith((".js", ".mjs"))}
    stylesheets = {k: [] for k in sorted(files) if k.endswith(".css")}
    homepage = set()
    for page in sorted(files):
        if not page.endswith(".html"):
            continue
        parser = _PageSources()
        parser.feed((root / page).read_text(encoding="utf-8"))
        parser.close()
        for sources, references in (
            (parser.sources, scripts),
            (parser.stylesheets, stylesheets),
        ):
            for src in sorted(sources):
                path = PurePosixPath(page).parent / src
                name = path.as_posix().lstrip("/")
                if name not in references:
                    raise ValueError("未找到静态页面引用的脚本或样式表。")
                if page == "index.html" and src in parser.candidates:
                    homepage.add(name)
                if page not in references[name]:
                    references[name].append(page)

    embedded = {}
    for item in report["next_compiled"]["resources"]:
        key = item["path"]
        if key.endswith("/dist/compiled/react-dom/cjs/react-dom-client.production.js"):
            embedded[key] = _renderer_versions(_metadata_path(frontend, key))
    installed = [
        r for r in report["npm"] if r["name"] == "react-dom" and r["state"] == "matched"
    ]
    # An unrelated nested consumer can legitimately depend on the same
    # canary. Its copy is a lead, not agreement with the app's root package.
    top_level = next(
        (r["version"] for r in installed if r["path"] == "node_modules/react-dom"),
        None,
    )
    markers = [
        {
            "path": name,
            "version": version,
            "referenced_by": pages,
            "matching_installations": [
                r["path"] for r in installed if r["version"] == version
            ],
            "matching_compiled_files": [
                k for k, versions in embedded.items() if version in versions
            ],
        }
        for name, pages in scripts.items()
        for version in _renderer_versions(root / name)
    ]
    if not any(m["path"] in homepage for m in markers):
        raise ValueError("首页脚本未采集到 React DOM 标记。")
    return {
        "status": "review_required",
        "directory": export,
        "scope": "静态文件和 HTML 直接引用。仅提取 React DOM 渲染器版本线索，未执行脚本或判断来源与授权。",
        "resources": resources,
        "notice_candidates": [
            k
            for k in sorted(files)
            if NOTICE.match(PurePosixPath(k).name) and not RESOURCE_NOTICE.fullmatch(k)
        ],
        "resource_notice_candidates": _resource_notices(resources),
        "script_references": scripts,
        "stylesheet_references": stylesheets,
        "homepage_script_candidates": sorted(homepage),
        "renderer_markers": markers,
        "top_level_version": top_level,
        "top_level_mismatches": sorted(
            {m["version"] for m in markers if m["version"] != top_level}
        ),
        "unmatched_versions": sorted(
            {m["version"] for m in markers if not m["matching_installations"]}
        ),
    }


if __name__ == "__main__":
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument(
        "--export",
        choices=("out", "out-verify"),
        help="另核对指定的 Next 静态目录与 React DOM 标记。",
    )
    args = parser.parse_args()
    try:
        root = Path(__file__).resolve().parents[1]
        report = inventory(root)
        if args.export:
            detail = _export_inventory(
                _metadata_path(root, "frontend"), args.export, report
            )
            report["scope"] = (
                "离线核对声明、锁定项、已安装包元数据及所选前端导出。"
                "另见 next_compiled 和 frontend_export。未查许可正文或分发授权。"
            )
            report["frontend_export"] = detail
            if detail["unmatched_versions"] or detail["top_level_mismatches"]:
                report["status"] = "attention"
    except (OSError, TypeError, AttributeError, ValueError, KeyError):
        print(
            json.dumps(
                {
                    "status": "incomplete",
                    "error": "无法核对完整的锁文件与安装元数据，请检查输入、独立安装目录及所选导出中的页面、脚本及样式表。",
                },
                ensure_ascii=False,
            )
        )
        raise SystemExit(2)
    print(json.dumps(report, ensure_ascii=False, indent=2))
    raise SystemExit(int(report["status"] == "attention"))
