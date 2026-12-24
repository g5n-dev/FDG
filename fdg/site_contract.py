"""Operator-approved browser destinations. Clients can select, never expand, a grant."""

import os
import re
from pathlib import Path
from typing import Annotated, Literal, Self
from urllib.parse import urlsplit

from fastapi import HTTPException
from pydantic import (
    Field,
    TypeAdapter,
    ValidationError,
    field_validator,
    model_validator,
)

from .cap_alignment import MAX_BYTES, decode_json
from .cap_models import Body

Name = Annotated[str, Field(min_length=1, max_length=80, pattern=r"^[^\x00-\x1f]+$")]
_PATH = re.compile(r"/[a-zA-Z0-9._~/-]*(?:#/[a-zA-Z0-9._~/-]*)?")
_ID = r"(?=[a-zA-Z0-9_-]{0,95}[0-9])[a-zA-Z0-9_-]{1,96}"


def _parts(url: str) -> tuple[str, str]:
    """Only unambiguous, absolute browser URLs. Local HTTP is for loopback apps."""
    if re.search(r"[\s\\?%]", url) or not url.isascii():
        raise ValueError("invalid URL")
    parsed = urlsplit(url)
    host = parsed.hostname
    if not host or not re.fullmatch(r"[a-zA-Z0-9.-]+(?::[0-9]{1,5})?", parsed.netloc):
        raise ValueError("invalid host")
    if parsed.scheme != "https" and not (
        parsed.scheme == "http" and host in ("127.0.0.1", "localhost")
    ):
        raise ValueError("HTTPS required outside loopback")
    port = parsed.port
    suffix = (
        "" if port in (None, 443 if parsed.scheme == "https" else 80) else f":{port}"
    )
    path = (parsed.path or "/") + (f"#{parsed.fragment}" if parsed.fragment else "")
    if not _PATH.fullmatch(path) or {"..", "."}.intersection(
        path.replace("#", "/").split("/")
    ):
        raise ValueError("invalid path")
    return f"{parsed.scheme}://{host}{suffix}", path


def entry_url(value: str) -> str:
    """Normalize a business address exactly as the configured portal URL."""
    origin, path = _parts(value)
    if value.endswith("#") or len(origin + path) > 512:
        raise ValueError("invalid entry URL")
    return origin + path


def _route(path: str) -> str:
    if (
        not path.startswith("/")
        or path.count("{id}") > 1
        or ("{id}" in path and not re.search(r"/\{id\}(?:/|$)", path))
    ):
        raise ValueError("invalid route")
    _parts("https://site.invalid" + path.replace("{id}", "1"))
    if path.endswith("#") or "//" in path:
        raise ValueError("invalid route")
    return path


def _fits(rule: str, path: str) -> bool:
    return bool(re.fullmatch(_ID.join(map(re.escape, rule.split("{id}"))), path))


class PageRule(Body):
    name: Name | None = None
    kind: Literal["home", "list", "detail", "other"] | None = None
    path: str = Field(max_length=256)
    wait_for: str | None = Field(default=None, min_length=1, max_length=200)

    _valid_path = field_validator("path")(_route)


class Site(Body):
    tenant: Name
    target: Name
    product: Name
    version: Name
    url: str = Field(max_length=512)
    ready: str = Field(min_length=1, max_length=200)
    pages: list[PageRule] = Field(min_length=1, max_length=24)
    login_origins: list[str] = Field(default_factory=list, max_length=12)
    read_paths: list[str] = Field(default_factory=list, max_length=48)
    timeout_seconds: int = Field(default=180, ge=1, le=600)
    settle_ms: int = Field(default=450, ge=0, le=4000)
    # Only explicitly paired installations can exchange a value-free schema.
    template_group: Name | None = None
    # A contract is an operator provisioned local export, never a URL or
    # something that the web client can replace with a different document.
    openapi_file: str | None = Field(default=None, min_length=1, max_length=220)

    @property
    def origin(self) -> str:
        return _parts(self.url)[0]

    @property
    def entries(self):
        return [
            self.origin + p.path
            for p in self.pages
            if "{id}" not in p.path and self.origin + p.path != self.url
        ]

    @property
    def entry_patterns(self):
        return [self.origin + p.path for p in self.pages if "{id}" in p.path]

    def accepts_entry(self, url: str) -> bool:
        return url == self.url or (
            url.startswith(self.origin + "/") and self.match(url) is not None
        )

    @field_validator("openapi_file")
    @classmethod
    def local_export(cls, value):
        if value is not None and (
            not value.endswith(".json")
            or any(part in ("", ".", "..") for part in value.split("/"))
            or any(c in value for c in ("\\", ":", "?", "#", "\x00"))
        ):
            raise ValueError("expected a relative JSON file")
        return value

    @field_validator("pages", mode="before")
    @classmethod
    def shorthand(cls, pages):
        if isinstance(pages, list):
            return [{"path": p} if isinstance(p, str) else p for p in pages]
        return pages

    @model_validator(mode="after")
    def validate_grant(self) -> Self:
        self.url = entry_url(self.url)
        if len({p.path for p in self.pages}) != len(self.pages):
            raise ValueError("duplicate routes")
        for i, item in enumerate(self.login_origins):
            login, root = _parts(item)
            if root != "/":
                raise ValueError("expected a login origin")
            self.login_origins[i] = login
        for path in self.read_paths:
            _route(path)
        self.pages.sort(key=lambda page: page.path)
        self.read_paths = sorted(set(self.read_paths))
        self.login_origins = sorted(set(self.login_origins))
        return self

    def match(self, url: str) -> PageRule | None:
        try:
            origin, path = _parts(url)
        except ValueError:
            return None
        if origin != self.origin:
            return None
        hits = [r for r in self.pages if _fits(r.path, path)]
        return hits[0] if len(hits) == 1 else None

    def can_read(self, url: str) -> bool:
        try:
            origin, path = _parts(url)
        except ValueError:
            return False
        return origin == self.origin and any(_fits(p, path) for p in self.read_paths)


_CONFIG: TypeAdapter[list[Site]] = TypeAdapter(
    Annotated[list[Site], Field(max_length=256)]
)


def openapi_document(site: Site) -> dict:
    """Read one approved file beside the installation manifest, without following external refs."""
    if not site.openapi_file:
        raise ValueError("no document")
    try:
        root = Path(os.environ["FDG_BROWSER_SITES_FILE"]).resolve(strict=True).parent
        source = (root / site.openapi_file).resolve(strict=True)
        if not source.is_relative_to(root) or not source.is_file():
            raise ValueError
        with source.open("rb") as stream:
            raw = stream.read(MAX_BYTES + 1)
        if len(raw) > MAX_BYTES:
            raise ValueError
        document = decode_json(raw.decode("utf-8-sig"))
        if not isinstance(document, dict) or not document:
            raise ValueError
        return document
    except (OSError, RuntimeError, ValueError, KeyError, HTTPException):
        raise ValueError(
            "接口清单不可读，请检查站点清单目录下的 OpenAPI JSON。"
        ) from None


def configured_sites(tenant: str) -> list[Site]:
    file = os.environ.get("FDG_BROWSER_SITES_FILE")
    if not file:
        return []
    try:
        with Path(file).open("rb") as stream:
            raw = stream.read(1024 * 1024 + 1)
        if len(raw) > 1024 * 1024:
            raise ValueError
        manifest = decode_json(raw.decode("utf-8"))
        if not isinstance(manifest, list) or len(manifest) > 256:
            raise ValueError
        records = []
        for record in manifest:
            if isinstance(record, dict) and "installations" in record:
                installs = record.pop("installations")
                if not isinstance(installs, list) or not installs:
                    raise ValueError
                for install in installs:
                    if (
                        not isinstance(install, dict)
                        or set(install) != {"tenant", "target", "url", "ready"}
                        or record.keys() & install.keys()
                    ):
                        raise ValueError
                    records.append({**record, **install})
            else:
                records.append(record)
            if len(records) > 256:
                raise ValueError
        sites = _CONFIG.validate_python(records, strict=True)
        own = [s for s in sites if s.tenant == tenant]
        if len({s.target for s in own}) != len(own) or len({s.url for s in own}) != len(
            own
        ):
            raise ValueError
        # Even the default site selector must resolve to one installation.
        # Only compare sites within a shared origin.
        by_origin: dict[str, list[Site]] = {}
        for site in own:
            peers = by_origin.setdefault(site.origin, [])
            if any(
                other.accepts_entry(site.url) or site.accepts_entry(other.url)
                for other in peers
            ):
                raise ValueError
            peers.append(site)
        return own
    except (OSError, HTTPException, ValidationError, ValueError, RecursionError):
        raise HTTPException(503, "原站接入配置不可用，请管理员核对站点清单。") from None
