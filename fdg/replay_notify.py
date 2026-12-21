"""Tenant-scoped, synchronous transports for aggregate replay notifications.

The caller owns persistence and retries. No URL, credentials, recipient or raw
provider error crosses the two public functions.
"""

import hashlib
import hmac
import http.client
import json
import os
import re
import smtplib
import socket
import ssl
import stat
import time
from base64 import b64encode
from concurrent.futures import ThreadPoolExecutor
from email.message import EmailMessage
from email.policy import SMTP
from email.utils import formatdate
from ipaddress import IPv6Address, ip_address
from pathlib import Path
from typing import Annotated, Literal
from urllib.parse import urlencode

from pydantic import BaseModel, ConfigDict, Field, TypeAdapter, field_validator

_PREVIEWS = {
    "email": "邮件",
    "feishu": "飞书群机器人",
    "dingtalk": "钉钉群机器人",
    "wecom": "企业微信群机器人",
}
_ROOT = Path(__file__).resolve().parents[1]
_MAX_FILE = 65536
_TIMEOUT = 5
_RESOLVER = ThreadPoolExecutor(max_workers=4, thread_name_prefix="fdg-notify-dns")
_HOST = re.compile(
    r"(?=.{1,253}$)(?:[a-z0-9](?:[a-z0-9-]{0,61}[a-z0-9])?\.)+[a-z]{2,63}"
)
_TOKEN = Annotated[str, Field(pattern=r"^[A-Za-z0-9_-]{8,256}$", repr=False)]
_SECRET = Annotated[str, Field(pattern=r"^[!-~]{8,512}$")]


class _Channel(BaseModel):
    model_config = ConfigDict(extra="forbid", strict=True, hide_input_in_errors=True)
    id: str = Field(pattern=r"^[a-zA-Z][a-zA-Z0-9_-]{0,63}$")
    name: str = Field(pattern=r"^[\p{Han}a-zA-Z0-9 ()（）·_-]{1,40}$")

    @field_validator("token", "password", "secret", check_fields=False)
    @classmethod
    def require_configured_value(cls, value):
        # The public manual uses syntactically valid placeholders. Check on
        # every config read, including after a job entered the delivery queue.
        if value and value.lstrip().upper().startswith("REPLACE_WITH_"):
            raise ValueError("通知渠道仍含示例占位值")
        return value


class _Hosted(_Channel):
    host: str

    @field_validator("host")
    @classmethod
    def check_host(cls, value):
        if not _HOST.fullmatch(value) or value.endswith(
            (".local", ".localhost", ".internal")
        ):
            raise ValueError
        return value


class _Email(_Hosted):
    kind: Literal["email"]
    port: Literal[465, 587] = 465
    sender: str
    recipients: list[str] = Field(min_length=1, max_length=20)
    username: str = Field(pattern=r"^[!-~]{1,254}$", repr=False)
    password: str = Field(pattern=r"^[ -~]{1,512}$", repr=False)

    @field_validator("sender", "recipients")
    @classmethod
    def check_addresses(cls, value):
        for address in value if isinstance(value, list) else [value]:
            local, _, domain = address.partition("@")
            if (
                len(address) > 254
                or not _HOST.fullmatch(domain)
                or not re.fullmatch(r"[A-Za-z0-9_%+-]+(?:\.[A-Za-z0-9_%+-]+)*", local)
                or len(local) > 64
            ):
                raise ValueError
        return value


class _Bot(_Channel):
    kind: Literal["feishu", "dingtalk"]
    token: _TOKEN
    secret: _SECRET | None = Field(default=None, repr=False)


class _Wecom(_Channel):
    kind: Literal["wecom"]
    token: _TOKEN


class _Webhook(_Hosted):
    kind: Literal["webhook"]
    path: str = Field(max_length=512, pattern=r"^/[a-zA-Z0-9_./~-]*$")
    secret: _SECRET = Field(repr=False)

    @field_validator("path")
    @classmethod
    def check_path(cls, value):
        if "//" in value or {"..", "."}.intersection(value.split("/")):
            raise ValueError
        return value

    @field_validator("host")
    @classmethod
    def allowlisted(cls, value):
        allowed = os.environ.get("FDG_REPLAY_WEBHOOK_HOSTS", "").split(",")
        if value not in {host.strip() for host in allowed}:
            raise ValueError
        return value


_Live = _Email | _Bot | _Wecom | _Webhook
_CONFIG = TypeAdapter(list[Annotated[_Live, Field(discriminator="kind")]])


def _unique_object(pairs):
    data = dict(pairs)
    if len(data) != len(pairs):
        raise ValueError
    return data


def _live(tenant: str) -> dict[str, _Live]:
    """Read an owner-only file on each use so revocations apply to queued jobs."""
    location = os.environ.get("FDG_REPLAY_CHANNELS_FILE")
    if not location:
        return {}
    try:
        path = Path(location)
        if not path.is_absolute() or path.resolve().is_relative_to(_ROOT):
            return {}
        owners = {0, os.geteuid()}
        parent = path.parent.stat()
        if parent.st_uid not in owners or parent.st_mode & 0o022:
            return {}
        fd = os.open(path, os.O_RDONLY | os.O_NOFOLLOW | os.O_NONBLOCK)
        with os.fdopen(fd, "rb") as stream:
            info = os.fstat(stream.fileno())
            if (
                not stat.S_ISREG(info.st_mode)
                or info.st_uid not in owners
                or info.st_nlink != 1
                or stat.S_IMODE(info.st_mode) not in (0o400, 0o600)
                or info.st_size > _MAX_FILE
            ):
                return {}
            raw = stream.read(_MAX_FILE + 1)
        if len(raw) > _MAX_FILE:
            return {}
        data = json.loads(raw.decode("utf-8"), object_pairs_hook=_unique_object)
        entries = data.get(tenant) if isinstance(data, dict) else None
        if not isinstance(entries, list) or len(entries) > 32:
            return {}
        result = {}
        for entry in _CONFIG.validate_python(entries):
            if (
                entry.id.startswith("preview-")
                or entry.id in result
                or not entry.name.strip()
                or any(
                    value and value in (entry.id + " " + entry.name)
                    for key, value in entry.model_dump().items()
                    if key in ("secret", "token", "password")
                )
            ):
                return {}
            result[entry.id] = entry
        return result
    except (ValueError, OSError, RuntimeError, AttributeError):
        return {}


def _recipient_version(tenant: str, item: _Live) -> str:
    # Bind the reviewed recipient, not credentials used solely to authenticate.
    # A bot token identifies the destination itself; never persist it in clear.
    address = item.model_dump(exclude={"password", "secret"})
    raw = json.dumps([tenant, address], sort_keys=True, separators=(",", ":"))
    return hashlib.sha256(raw.encode()).hexdigest()


def recipient_version(tenant: str, channel_id: str) -> str:
    if channel_id in {f"preview-{kind}" for kind in _PREVIEWS}:
        return "preview"
    channel = _live(tenant).get(channel_id)
    return _recipient_version(tenant, channel) if channel else ""


def channels(tenant: str, *, confirmation=None) -> list[dict]:
    """The complete set of public fields safe to persist or send to browsers."""
    return [
        {"id": f"preview-{kind}", "name": name, "kind": kind, "mode": "preview"}
        for kind, name in _PREVIEWS.items()
    ] + [
        {
            "id": item.id,
            "name": item.name,
            "kind": item.kind,
            "mode": "live",
            **(
                {
                    "confirmation_id": confirmation(
                        item.id, _recipient_version(tenant, item)
                    )
                }
                if confirmation
                else {}
            ),
        }
        for item in _live(tenant).values()
    ]


class _Blocked(Exception):
    pass


class _Rejected(Exception):
    pass


def _connect(host: str, port: int) -> socket.socket:
    # Reject mixed public/private answer sets and pin the checked numeric
    # address. Calling the usual hostname-based connect here would re-resolve.
    job = _RESOLVER.submit(socket.getaddrinfo, host, port, 0, socket.SOCK_STREAM)
    try:
        answers = job.result(timeout=3)
    finally:
        job.cancel()
    if not answers:
        raise _Blocked
    for family, _, _, _, addr in answers:
        ip = ip_address(addr[0])
        if (
            family not in (socket.AF_INET, socket.AF_INET6)
            or not ip.is_global
            or ip.is_multicast
            or ip.is_reserved
            or isinstance(ip, IPv6Address)
            and (ip.ipv4_mapped or ip.sixtofour or ip.teredo or ip.scope_id)
        ):
            raise _Blocked
    family, kind, protocol, _, addr = answers[0]
    sock = socket.socket(family, kind, protocol)
    try:
        sock.settimeout(_TIMEOUT)
        sock.connect(addr)
        return sock
    except BaseException:
        sock.close()
        raise


def _tls():
    context = ssl.create_default_context()
    context.minimum_version = ssl.TLSVersion.TLSv1_2
    return context


def _secure(host, port):
    raw = _connect(host, port)
    try:
        return _tls().wrap_socket(raw, server_hostname=host)
    except BaseException:
        raw.close()
        raise


class _HTTPS(http.client.HTTPSConnection):
    def connect(self):
        self.sock = _secure(self.host, self.port)


class _SMTP(smtplib.SMTP):
    def _get_socket(self, host, port, timeout):
        return _secure(host, port) if port == 465 else _connect(host, port)


def _email(channel: _Email, message: dict, key: str):
    mail = EmailMessage(policy=SMTP)
    mail["Subject"] = message["title"]
    mail["From"] = channel.sender
    mail["To"] = "undisclosed-recipients:;"
    domain = channel.sender.split("@")[1]
    mail["Message-ID"] = f"<{key}@{domain}>"
    mail["Date"] = formatdate(usegmt=True)
    mail.set_content(message["text"], charset="utf-8", cte="base64")
    client = _SMTP(channel.host, channel.port, local_hostname=domain, timeout=_TIMEOUT)
    try:
        if channel.port == 587:
            client.starttls(context=_tls())
        client.login(channel.username, channel.password)
        if client.mail(channel.sender)[0] != 250:
            raise _Rejected
        # Only commit DATA once every recipient accepted RCPT. A partial
        # send followed by an outbox retry would duplicate successful mail.
        for recipient in dict.fromkeys(channel.recipients):
            if client.rcpt(recipient)[0] not in (250, 251):
                raise _Rejected
        if client.data(mail.as_bytes())[0] != 250:
            raise _Rejected
    finally:
        client.close()


def _signed(key: str, data: str) -> str:
    return b64encode(hmac.digest(key.encode(), data.encode(), "sha256")).decode("ascii")


def _post(channel: _Bot | _Wecom | _Webhook, message: dict, key: str):
    text = message["title"] + "\n" + message["text"]
    headers = {
        "Content-Type": "application/json; charset=utf-8",
        "Idempotency-Key": key,
    }
    payload: dict = {"msgtype": "text", "text": {"content": text}}
    if isinstance(channel, _Webhook):
        host, path = channel.host, channel.path
        payload = {
            "title": message["title"],
            "text": message["text"],
            "delivery_id": key,
        }
    elif isinstance(channel, _Wecom):
        host, path = "qyapi.weixin.qq.com", "/cgi-bin/webhook/send?key=" + channel.token
    elif channel.kind == "dingtalk":
        host = "oapi.dingtalk.com"
        params = {"access_token": channel.token}
        if channel.secret:
            stamp = str(int(time.time() * 1000))
            params.update(
                timestamp=stamp,
                sign=_signed(channel.secret, stamp + "\n" + channel.secret),
            )
        path = "/robot/send?" + urlencode(params)
    else:
        host, path = "open.feishu.cn", "/open-apis/bot/v2/hook/" + channel.token
        payload = {"msg_type": "text", "content": {"text": text}}
        if channel.secret:
            stamp = str(int(time.time()))
            payload.update(
                timestamp=stamp, sign=_signed(stamp + "\n" + channel.secret, "")
            )

    body = json.dumps(payload, ensure_ascii=False, separators=(",", ":")).encode()
    if isinstance(channel, _Webhook):
        stamp = str(int(time.time()))
        signed = stamp.encode() + b"." + body
        headers["X-FDG-Timestamp"] = stamp
        headers["X-FDG-Signature"] = (
            "sha256=" + hmac.digest(channel.secret.encode(), signed, "sha256").hex()
        )

    # http.client does not use proxy environment variables or follow redirects.
    client = _HTTPS(host, 443, timeout=_TIMEOUT)
    try:
        client.request("POST", path, body=body, headers=headers)
        with client.getresponse() as response:
            if not 200 <= response.status < 300:
                raise _Rejected
            if isinstance(channel, _Webhook):
                return
            data = response.read(16385)
            if len(data) > 16384:
                raise _Rejected
            reply = json.loads(data, object_pairs_hook=_unique_object)
            if not isinstance(reply, dict):
                raise _Rejected
            code = (
                reply.get("code", reply.get("StatusCode"))
                if channel.kind == "feishu"
                else reply.get("errcode")
            )
            if type(code) is not int or code != 0:
                raise _Rejected
    finally:
        client.close()


def deliver(
    tenant: str,
    channel_id: str,
    message: dict,
    delivery_id: str,
    *,
    expected_version: str | None = None,
) -> dict:
    """One attempt only. Never echo a provider response or exception to storage."""
    try:
        if (
            not isinstance(message, dict)
            or set(message) != {"title", "text"}
            or any(not isinstance(v, str) or not v.strip() for v in message.values())
            or len(message["title"]) > 160
            or re.search(r"[\x00-\x1f\x7f]", message["title"])
            or re.search(r"[\x00-\x08\x0b-\x1f\x7f]", message["text"])
            or len((message["title"] + "\n" + message["text"]).encode()) > 2000
            or not re.fullmatch(r"[A-Za-z0-9._-]{1,128}", delivery_id)
        ):
            return {"status": "failed", "detail": "通知内容或投递编号不符合要求。"}
        if channel_id in {f"preview-{kind}" for kind in _PREVIEWS}:
            return {"status": "preview", "detail": "仅在本地预览，未向外部发送。"}
        channel = _live(tenant).get(channel_id)
        if channel is None:
            return {
                "status": "failed",
                "detail": "渠道不可用，请管理员检查配置和文件权限。",
            }
        # Compare and dispatch the very same resolved object. Re-reading the
        # config between validation and transmission could switch recipients.
        if expected_version is not None and expected_version != _recipient_version(
            tenant, channel
        ):
            return {
                "status": "failed",
                "detail": "通知目标已变化或缺少原授权，未发送。请重新核对接收方。",
            }
        key = hashlib.sha256(
            f"{tenant}\0{channel_id}\0{delivery_id}".encode()
        ).hexdigest()
        if isinstance(channel, _Email):
            _email(channel, message, key)
        else:
            _post(channel, message, key)
        return {"status": "sent", "detail": "接收服务已受理通知。"}
    except _Blocked:
        detail = "渠道地址未通过公网安全检查。"
    except (_Rejected, smtplib.SMTPResponseException):
        detail = "接收服务拒绝通知，请检查渠道配置和发送限制。"
    except TimeoutError:
        return {
            "status": "failed",
            "uncertain": True,
            "detail": "通知请求超时，尚未确认是否送达。",
        }
    except (ssl.SSLError, smtplib.SMTPNotSupportedError):
        detail = "加密连接或认证方式不受支持。"
    except Exception:  # noqa: BLE001 - Never expose raw transport exceptions with secrets.
        return {
            "status": "failed",
            "uncertain": True,
            "detail": "通知请求失败，尚未确认是否送达。",
        }
    return {"status": "failed", "detail": detail}
