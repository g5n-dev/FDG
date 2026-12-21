"""A PNG wrapper with no usable pixel data must not prove a UI was exercised."""

import struct
import sys
import zlib

import pytest

from scripts import verify
from tests.test_verify_recovery_closure import read_report, screenshot, valid_evidence


def chunk(kind, payload):
    return (
        struct.pack(">I", len(payload))
        + kind
        + payload
        + struct.pack(">I", zlib.crc32(kind + payload))
    )


@pytest.mark.parametrize(
    "fault",
    [
        "no-pixels",
        "broken-crc",
        "broken-stream",
        "short-row",
        "long-row",
        "bad-filter",
        "trailing-stream",
    ],
)
def test_verification_requires_decodable_capture_before_accepting_retry(
    tmp_path, monkeypatch, fault
):
    out = tmp_path / "reports"
    monkeypatch.setattr(verify, "ROOT", tmp_path)
    monkeypatch.setattr(verify, "OUT", out)
    valid = screenshot(390)
    header, final = valid[:33], valid[-12:]
    payload = zlib.compress(bytes(391))
    corrupted = {
        "no-pixels": b"",
        "broken-crc": chunk(b"IDAT", payload)[:-4] + bytes(4),
        "broken-stream": chunk(b"IDAT", payload[:-1]),
        "short-row": chunk(b"IDAT", zlib.compress(bytes(390))),
        "long-row": chunk(b"IDAT", zlib.compress(bytes(392))),
        "bad-filter": chunk(b"IDAT", zlib.compress(b"\x05" + bytes(390))),
        "trailing-stream": chunk(b"IDAT", payload + payload),
    }[fault]
    chunks = corrupted

    def commands():
        valid_evidence(out)
        (out / "screenshots/setup-390.png").write_bytes(header + chunks + final)
        for suite in verify.SUITES:
            yield suite, [sys.executable, "-c", "pass"]

    monkeypatch.setattr(verify, "commands", commands)
    assert verify.verify() == 1
    report = read_report(out)
    assert report["status"] == "failed" and "setup-390.png" in report["reason"]
    # One image stream can legitimately span multiple PNG chunks.
    chunks = chunk(b"IDAT", payload[:3]) + chunk(b"IDAT", payload[3:])
    assert verify.verify() == 0
    assert read_report(out)["status"] == "passed"
