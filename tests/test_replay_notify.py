"""Transport contract tests. Never use the host configuration, DNS or network."""

import hmac
import json
import socket
import ssl
from base64 import b64encode
from email import policy
from email.parser import BytesParser
from unittest.mock import MagicMock, Mock
from urllib.parse import parse_qs, urlsplit

import pytest

from fdg import replay_notify as notify

MESSAGE = {"title": "语音评测已完成", "text": "已评 28 通\n达标 25 通"}
MAIL = {
    "kind": "email",
    "id": "ops",
    "name": "运营邮件",
    "host": "smtp.example.com",
    "port": 465,
    "sender": "alerts@example.com",
    "recipients": ["a@example.com", "b@example.com"],
    "username": "service-user",
    "password": "private-password",
}
BOT = {"id": "bot", "kind": "feishu", "name": "运营群", "token": "PRIVATE-token-01"}
HOOK = {
    "id": "events",
    "kind": "webhook",
    "name": "业务服务",
    "host": "events.example.com",
    "path": "/v1/notifications",
    "secret": "private-signing-key",
}


@pytest.fixture(autouse=True)
def offline(monkeypatch):
    def unexpected(*args, **kwargs):
        pytest.fail("此测试禁止访问网络或真实域名解析服务")

    monkeypatch.delenv("FDG_REPLAY_CHANNELS_FILE", raising=False)
    monkeypatch.delenv("FDG_REPLAY_WEBHOOK_HOSTS", raising=False)
    monkeypatch.setattr(socket.socket, "connect", unexpected)
    monkeypatch.setattr(socket, "getaddrinfo", unexpected)


@pytest.fixture
def configure(tmp_path, monkeypatch):
    path = tmp_path / "notify.json"
    monkeypatch.setenv("FDG_REPLAY_CHANNELS_FILE", str(path))

    def write(*entries, **others):
        path.write_text(json.dumps({"jc": list(entries), **others}), encoding="utf-8")
        path.chmod(0o600)
        return path

    return write


def send(channel="bot", tenant="jc", message=MESSAGE, delivery="del-001"):
    return notify.deliver(tenant, channel, message, delivery)


def test_default_channels_are_isolated_local_previews(monkeypatch):
    expected = {"preview-email", "preview-feishu", "preview-dingtalk", "preview-wecom"}
    previews = notify.channels("jc")
    assert {row["id"] for row in previews} == expected
    assert all(row["mode"] == "preview" for row in previews)
    assert notify.channels("hl") == previews
    assert send("https://example.com")["status"] == "failed"
    monkeypatch.setattr(notify, "_live", Mock(side_effect=AssertionError))
    for item in previews:
        result = send(item["id"])
        assert result["status"] == "preview" and "未向外部发送" in result["detail"]


def test_public_metadata_and_revocation_are_tenant_scoped(configure):
    path = configure(MAIL, BOT, hl=[dict(BOT, id="other")])
    assert notify.channels("jc")[4:] == [
        {"id": "ops", "name": "运营邮件", "kind": "email", "mode": "live"},
        {"id": "bot", "name": "运营群", "kind": "feishu", "mode": "live"},
    ]
    assert notify.channels("hl")[4]["id"] == "other"
    assert send("ops", "hl")["status"] == send("other", "jc")["status"] == "failed"
    assert send("bot", "other")["status"] == "failed"
    assert send("ops", "other")["detail"] == send("other", "jc")["detail"]
    path.unlink()
    assert send()["status"] == "failed"
    assert len(notify.channels("jc")) == 4


@pytest.mark.parametrize(
    "fault",
    [
        "owner-readable-by-others",
        "writable-parent",
        "symlink",
        "hardlink",
        "not-file",
        "duplicate-tenant",
        "invalid-json",
        "oversize",
        "relative",
        "project",
        "no-config",
    ],
)
def test_config_must_be_private_and_valid(configure, fault, monkeypatch):
    path = configure(BOT)
    if fault == "owner-readable-by-others":
        path.chmod(0o644)
    elif fault == "writable-parent":
        path.parent.chmod(0o777)
    elif fault == "symlink":
        path.rename(path.parent / "secret")
        path.symlink_to(path.parent / "secret")
    elif fault == "hardlink":
        (path.parent / "other").hardlink_to(path)
    elif fault == "not-file":
        path.unlink()
        path.mkdir()
    elif fault == "duplicate-tenant":
        path.write_text('{"jc": [], "jc": [' + json.dumps(BOT) + "]}")
    elif fault == "invalid-json":
        path.write_text("{")
    elif fault == "oversize":
        path.write_text(path.read_text() + " " * 65536)
    elif fault == "relative":
        monkeypatch.setenv("FDG_REPLAY_CHANNELS_FILE", "notify.json")
    elif fault == "project":
        monkeypatch.setattr(notify, "_ROOT", path.parent)
    elif fault == "no-config":
        path.write_text("[]")
    assert len(notify.channels("jc")) == 4
    assert send()["status"] == "failed"
    assert send("preview-feishu")["status"] == "preview"


@pytest.mark.parametrize(
    "bad",
    [
        dict(BOT, id="preview-email"),
        dict(BOT, name=BOT["token"]),
        dict(BOT, name="  "),
        dict(BOT, token="abcde?&secret"),
        dict(BOT, kind="wecom", secret="private-secret"),
        dict(BOT, url="https://example.com"),
        dict(BOT, kind="unknown"),
        dict(MAIL, host="127.0.0.1"),
        dict(MAIL, host="smtp.local"),
        dict(MAIL, port=25),
        dict(MAIL, recipients=[]),
        dict(MAIL, sender="a@example.com\r\nBcc:b@example.com"),
        dict(MAIL, recipients=["a@example.com,foo@example.com"]),
        dict(HOOK, path="//evil.example"),
        dict(HOOK, path="/../evil"),
        dict(HOOK, path="/foo?token=t"),
        dict(HOOK, host="sub.events.example.com"),
        dict(HOOK, host="events.example.com:8000"),
        dict(HOOK, host="events.example.com@other.example.com"),
        dict(HOOK, host="https://events.example.com"),
    ],
)
def test_channel_validation_never_uses_user_supplied_destinations(
    configure, monkeypatch, bad
):
    monkeypatch.setenv("FDG_REPLAY_WEBHOOK_HOSTS", "events.example.com")
    configure(bad, hl=[MAIL])
    assert len(notify.channels("jc")) == 4
    assert len(notify.channels("hl")) == 5
    assert send(bad["id"])["status"] == (
        "preview" if bad["id"] == "preview-email" else "failed"
    )


def test_duplicate_channels_or_missing_webhook_allowlist_fail_closed(configure):
    for entries in ([BOT, BOT], [BOT] * 33, [HOOK]):
        configure(*entries)
        assert len(notify.channels("jc")) == 4


@pytest.mark.parametrize(
    "bad",
    [
        {},
        dict(MESSAGE, to="steal@example.com"),
        dict(MESSAGE, url="https://example.com/"),
        dict(MESSAGE, text=""),
        dict(MESSAGE, title="\nBcc:other@example.com"),
        dict(MESSAGE, title="标" * 161),
        dict(MESSAGE, text="大" * 667),
        dict(MESSAGE, text="abc\0"),
    ],
)
def test_only_bounded_aggregate_messages_are_allowed(configure, bad):
    configure(MAIL)
    assert send("ops", message=bad)["status"] == "failed"
    assert send("ops", delivery="bad\nkey")["status"] == "failed"


@pytest.fixture
def http(monkeypatch):
    create = MagicMock()
    response = create.return_value.getresponse.return_value.__enter__.return_value
    response.status = 200
    response.read.return_value = b'{"code":0,"errcode":0}'
    monkeypatch.setattr(notify, "_HTTPS", create)
    monkeypatch.setattr(notify.time, "time", lambda: 1720000123.125)
    return create, response


@pytest.mark.parametrize(
    "kind,host",
    [
        ("feishu", "open.feishu.cn"),
        ("dingtalk", "oapi.dingtalk.com"),
        ("wecom", "qyapi.weixin.qq.com"),
    ],
)
def test_official_robot_endpoints_signatures_and_success(configure, http, kind, host):
    create, response = http
    secret = "example-signing-secret"
    bot = dict(BOT, kind=kind)
    if kind != "wecom":
        bot["secret"] = secret
    configure(bot)
    assert send()["status"] == "sent"
    create.assert_called_once_with(host, 443, timeout=5)
    request = create.return_value.request.call_args
    method, path = request.args
    assert method == "POST"
    body = json.loads(request.kwargs["body"])
    text = MESSAGE["title"] + "\n" + MESSAGE["text"]
    if kind == "feishu":
        assert path == "/open-apis/bot/v2/hook/" + BOT["token"]
        assert body["msg_type"] == "text" and body["content"] == {"text": text}
        assert body["timestamp"] == "1720000123"
        digest = hmac.digest(("1720000123\n" + secret).encode(), b"", "sha256")
        assert body["sign"] == b64encode(digest).decode()
        response.read.return_value = b'{"StatusCode":0}'
        assert send()["status"] == "sent"
    else:
        assert body == {"msgtype": "text", "text": {"content": text}}
        if kind == "dingtalk":
            assert urlsplit(path).path == "/robot/send"
            digest = hmac.digest(
                secret.encode(), ("1720000123125\n" + secret).encode(), "sha256"
            )
            assert parse_qs(urlsplit(path).query) == {
                "access_token": [BOT["token"]],
                "timestamp": ["1720000123125"],
                "sign": [b64encode(digest).decode()],
            }
        else:
            assert path == "/cgi-bin/webhook/send?key=" + BOT["token"]
    assert secret not in str(request)
    response.read.assert_called_with(16385)
    assert create.return_value.close.called


def test_custom_webhook_is_signed_and_has_stable_scoped_dedup_key(
    configure, monkeypatch, http
):
    create, response = http
    monkeypatch.setenv(
        "FDG_REPLAY_WEBHOOK_HOSTS", "other.example.com, events.example.com"
    )
    configure(HOOK, hl=[HOOK])
    response.status = 204

    def attempt(tenant, number):
        assert send("events", tenant, delivery=number)["status"] == "sent"
        request = create.return_value.request.call_args
        assert request.args == ("POST", HOOK["path"])
        headers = request.kwargs["headers"]
        data = request.kwargs["body"]
        stamp = headers["X-FDG-Timestamp"]
        digest = hmac.digest(
            HOOK["secret"].encode(), stamp.encode() + b"." + data, "sha256"
        ).hex()
        assert headers["X-FDG-Signature"] == "sha256=" + digest
        assert json.loads(data) == dict(MESSAGE, delivery_id=headers["Idempotency-Key"])
        return headers["Idempotency-Key"]

    first = attempt("jc", "task-001")
    assert first == attempt("jc", "task-001")
    assert first != attempt("jc", "task-002")
    assert first != attempt("hl", "task-001")
    response.read.assert_not_called()


@pytest.mark.parametrize(
    "status,payload",
    [
        (302, b'{"code":0}'),
        (429, b"private url"),
        (500, b"boom"),
        (200, b'{"code":42,"StatusCode":0}'),
        (200, b'{"errcode":0}'),
        (200, b'{"code":false}'),
        (200, b'{"code":1,"code":0}'),
        (200, b"not-json"),
        (200, b"[]"),
        (200, b'{"code":0}' + b" " * 16384),
    ],
)
def test_no_redirect_or_provider_error_leak_even_on_http_success(
    configure, http, status, payload
):
    create, response = http
    configure(BOT)
    response.status = status
    response.read.return_value = payload
    result = send()
    assert result["status"] == "failed"
    assert BOT["token"] not in str(result) and "url" not in str(result)
    create.return_value.request.assert_called_once()
    create.return_value.close.assert_called_once()


@pytest.mark.parametrize(
    "error,reason",
    [
        (TimeoutError, "超时"),
        (ssl.SSLError, "加密"),
        (OSError, "失败"),
        (RuntimeError, "失败"),
    ],
)
def test_errors_are_sanitized(configure, http, error, reason):
    client, _ = http
    configure(BOT)
    client.return_value.request.side_effect = error(
        "https://private.example.com/" + BOT["token"]
    )
    result = send()
    assert result["status"] == "failed" and reason in result["detail"]
    assert "private" not in str(result) and BOT["token"] not in str(result)
    client.return_value.close.assert_called_once()


@pytest.fixture
def smtp(monkeypatch):
    create = MagicMock()
    client = create.return_value
    for method in (client.mail, client.rcpt, client.data):
        method.return_value = (250, b"accepted")
    monkeypatch.setattr(notify, "_SMTP", create)
    return create


@pytest.mark.parametrize("port", [465, 587])
def test_mail_requires_tls_and_uses_a_stable_private_message_id(configure, smtp, port):
    configure(dict(MAIL, port=port))
    assert send("ops")["status"] == "sent"
    client = smtp.return_value
    smtp.assert_called_once_with(
        MAIL["host"], port, local_hostname="example.com", timeout=5
    )
    methods = [x[0] for x in client.method_calls]
    assert methods == (["starttls"] if port == 587 else []) + [
        "login",
        "mail",
        "rcpt",
        "rcpt",
        "data",
        "close",
    ]
    if port == 587:
        context = client.starttls.call_args.kwargs["context"]
        assert context.check_hostname and context.verify_mode == ssl.CERT_REQUIRED
        assert context.minimum_version >= ssl.TLSVersion.TLSv1_2
    client.login.assert_called_once_with(MAIL["username"], MAIL["password"])
    assert [c.args[0] for c in client.rcpt.call_args_list] == MAIL["recipients"]
    raw = client.data.call_args.args[0]
    mail = BytesParser(policy=policy.default).parsebytes(raw)
    assert str(mail["Subject"]) == MESSAGE["title"]
    assert mail.get_content().splitlines() == MESSAGE["text"].splitlines()
    assert b"a@example.com" not in raw and MAIL["password"].encode() not in raw
    assert send("ops")["status"] == "sent"
    again = BytesParser(policy=policy.default).parsebytes(client.data.call_args.args[0])
    assert mail["Message-ID"] == again["Message-ID"]


@pytest.mark.parametrize("stage", ["starttls", "login", "mail", "rcpt", "data"])
def test_smtp_fails_closed_before_any_partial_delivery(configure, smtp, stage):
    configure(dict(MAIL, port=587))
    client = smtp.return_value
    if stage == "starttls":
        client.starttls.side_effect = notify.smtplib.SMTPNotSupportedError(
            "private-host"
        )
    elif stage == "login":
        client.login.side_effect = notify.smtplib.SMTPAuthenticationError(
            535, MAIL["password"].encode()
        )
    elif stage == "rcpt":
        client.rcpt.side_effect = [(250, b"ok"), (550, b"private-host")]
    else:
        getattr(client, stage).return_value = (554, b"private-host")
    result = send("ops")
    assert result["status"] == "failed"
    assert "private" not in str(result)
    if stage == "starttls":
        client.login.assert_not_called()
    if stage != "data":
        client.data.assert_not_called()
    client.close.assert_called_once()


@pytest.mark.parametrize(
    "ip",
    [
        "127.0.0.1",
        "192.168.1.55",
        "0.0.0.0",
        "100.64.1.1",
        "169.254.169.254",
        "ff02::1",
        "::1",
        "fd12::1",
        "::ffff:127.0.0.1",
        "2002:7f00:1::",
        "224.0.0.251",
    ],
)
def test_mixed_dns_answers_are_rejected_before_connect(configure, monkeypatch, ip):
    configure(BOT)
    addresses = [
        (socket.AF_INET, socket.SOCK_STREAM, 6, "", ("8.8.8.8", 443)),
        (
            socket.AF_INET6 if ":" in ip else socket.AF_INET,
            socket.SOCK_STREAM,
            6,
            "",
            (ip, 443),
        ),
    ]
    monkeypatch.setattr(socket, "getaddrinfo", Mock(return_value=addresses))
    result = send()
    assert result["status"] == "failed" and "公网" in result["detail"]


def test_checked_ip_is_pinned_and_tls_preserves_server_name(monkeypatch):
    dns = Mock(
        return_value=[(socket.AF_INET, socket.SOCK_STREAM, 6, "", ("8.8.8.8", 443))]
    )
    monkeypatch.setattr(socket, "getaddrinfo", dns)
    sock = MagicMock()
    monkeypatch.setattr(socket, "socket", Mock(return_value=sock))
    context = Mock()
    monkeypatch.setattr(notify, "_tls", Mock(return_value=context))
    client = notify._HTTPS("my.example.com")
    client.connect()
    dns.assert_called_once_with("my.example.com", 443, 0, socket.SOCK_STREAM)
    sock.settimeout.assert_called_once_with(5)
    sock.connect.assert_called_once_with(("8.8.8.8", 443))
    context.wrap_socket.assert_called_once_with(sock, server_hostname="my.example.com")
    client.close()
    smtp = notify._SMTP(local_hostname="example.com")
    assert (
        smtp._get_socket("smtp.example.com", 465, 5) is context.wrap_socket.return_value
    )
    assert smtp._get_socket("smtp.example.com", 587, 5) is sock
    context.wrap_socket.side_effect = ssl.SSLError("bad certificate")
    with pytest.raises(ssl.SSLError):
        notify._secure("smtp.example.com", 465)
    sock.close.assert_called_once()
    sock.connect.side_effect = TimeoutError
    with pytest.raises(TimeoutError):
        notify._connect("smtp.example.com", 465)
    assert sock.close.call_count == 2
    dns.return_value = []
    with pytest.raises(notify._Blocked):
        notify._connect("smtp.example.com", 465)
