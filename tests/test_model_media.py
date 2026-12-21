"""Offline multimodal request encoding; all media are generated test fixtures."""

import base64
import json
import struct
import zlib
from email import policy
from email.parser import BytesParser

import pytest

from fdg.model_media import media_payload


def data_url(kind, raw):
    return f"data:{kind};base64," + base64.b64encode(raw).decode("ascii")


def chunk(kind, content):
    return (
        struct.pack(">I", len(content))
        + kind
        + content
        + struct.pack(">I", zlib.crc32(kind + content))
    )


def png(width=1, height=1, pixels=None):
    header = struct.pack(">IIBBBBB", width, height, 8, 2, 0, 0, 0)
    if pixels is None:
        pixels = (b"\0" + b"\x20\x40\x60" * width) * height
    return (
        b"\x89PNG\r\n\x1a\n"
        + chunk(b"IHDR", header)
        + chunk(b"IDAT", zlib.compress(pixels))
        + chunk(b"IEND", b"")
    )


def jpeg():
    # Baseline grayscale, one constant 8x8 block, DC=0 followed by EOB.
    def segment(tag, content):
        return b"\xff" + bytes([tag]) + struct.pack(">H", len(content) + 2) + content

    table = b"\x01" + bytes(16)
    return (
        b"\xff\xd8"
        + segment(0xDB, b"\0" + b"\x01" * 64)
        + segment(0xC0, bytes.fromhex("080008000801011100"))
        + segment(0xC4, b"\0" + table + b"\x10" + table)
        + segment(0xDA, bytes.fromhex("010100003f00"))
        + b"\x3f\xff\xd9"
    )


def wav(frames=8000, hz=8000, channels=1, extra=b""):
    pcm = b"\x20\x00" * frames * channels
    fmt = struct.pack("<HHIIHH", 1, channels, hz, hz * channels * 2, channels * 2, 16)
    chunks = (
        b"fmt "
        + struct.pack("<I", len(fmt))
        + fmt
        + extra
        + b"data"
        + struct.pack("<I", len(pcm))
        + pcm
    )
    return b"RIFF" + struct.pack("<I", len(chunks) + 4) + b"WAVE" + chunks


@pytest.mark.parametrize(
    ("kind", "raw", "budget"),
    [
        ("image/png", png(), 512),
        ("image/png", png(513), 1024),
        ("image/jpeg", jpeg(), 512),
    ],
    ids=["png", "png-two-tiles", "jpeg"],
)
def test_vision_has_inline_content_and_separate_media_budget(kind, raw, budget):
    uri = data_url(kind, raw)
    body, mime, estimate = media_payload("vision", "local/visual", "读图", uri)
    assert isinstance(body, bytes) and mime == "application/json" and estimate == budget
    assert json.loads(body) == {
        "model": "local/visual",
        "max_tokens": 128,
        "temperature": 0,
        "messages": [
            {
                "role": "user",
                "content": [
                    {"type": "text", "text": "读图"},
                    {"type": "image_url", "image_url": {"url": uri}},
                ],
            }
        ],
    }


@pytest.mark.parametrize(
    ("prompt", "frames", "rate", "channels", "budget"),
    [
        ("", 8000, 8000, 1, 50),
        ("   ", 8001, 8000, 2, 51),
        ("校对汉字", 24000, 48000, 2, 25),
        ("", 480000, 8000, 1, 3000),
    ],
)
def test_transcription_is_standard_multipart_and_removes_wav_metadata(
    prompt, frames, rate, channels, budget
):
    original = wav(frames, rate, channels, b"JUNK\x06\0\0\0secret")
    body, mime, estimate = media_payload(
        "transcribe", "local-audio", prompt, data_url("audio/wav", original)
    )
    assert mime.startswith("multipart/form-data; boundary=") and estimate == budget
    assert isinstance(body, bytes) and b"secret" not in body
    msg = BytesParser(policy=policy.default).parsebytes(
        f"Content-Type: {mime}\r\n\r\n".encode() + body
    )
    fields = {
        part.get_param("name", header="Content-Disposition"): part
        for part in msg.iter_parts()
    }
    assert len(fields) == len(msg.get_payload()) == 3 + bool(prompt.strip())
    assert fields["model"].get_payload(decode=True) == b"local-audio"
    assert fields["response_format"].get_payload(decode=True) == b"json"
    audio = fields["file"]
    assert (
        audio.get_filename().endswith(".wav")
        and audio.get_content_type() == "audio/wav"
    )
    assert audio.get_payload(decode=True) == wav(frames, rate, channels)
    if prompt.strip():
        assert fields["prompt"].get_payload(decode=True) == prompt.encode()


@pytest.mark.parametrize(
    ("capability", "media"),
    [
        ("generate", data_url("image/png", png())),
        ("vision", "https://example.invalid/x.png"),
        ("vision", "data:image/png;base64,***"),
        ("vision", "data:image/png;base64,"),
        ("vision", data_url("image/jpg", jpeg())),
        ("vision", data_url("image/png", jpeg())),
        ("vision", data_url("image/jpeg", png())),
        ("vision", data_url("image/png", png()[:-1])),
        ("vision", data_url("image/png", png() + b"trailing")),
        ("vision", data_url("image/png", png().replace(b"IDAT", b"IDBT"))),
        ("vision", data_url("image/png", png(0, 1))),
        ("vision", data_url("image/png", png(4097, 1))),
        ("vision", data_url("image/png", png(2049, 2048, b"\0"))),
        ("vision", data_url("image/png", png(1, 1, b"\x05abc"))),
        ("vision", data_url("image/png", png(1, 1, b"\0" * 8192))),
        ("vision", data_url("image/jpeg", b"\xff\xd8\xff\xd9")),
        ("vision", data_url("image/jpeg", jpeg()[:-3] + b"\xff\xd9")),
        (
            "vision",
            data_url(
                "image/jpeg",
                jpeg().replace(
                    bytes.fromhex("0800080008"), bytes.fromhex("0800082000")
                ),
            ),
        ),
        ("vision", data_url("image/jpeg", jpeg() + b"extra")),
        ("vision", data_url("audio/wav", wav())),
        ("transcribe", data_url("image/png", png())),
        ("transcribe", data_url("audio/wav", wav(0))),
        ("transcribe", data_url("audio/wav", wav(480001))),
        ("transcribe", data_url("audio/wav", wav(8000, 7999))),
        ("transcribe", data_url("audio/wav", wav()[:-1])),
        ("transcribe", data_url("audio/wav", wav().replace(b"fmt ", b"fmtt"))),
        (
            "transcribe",
            data_url("audio/wav", wav().replace(b"\x01\0\x01\0", b"\x03\0\x01\0", 1)),
        ),
        ("transcribe", data_url("audio/wav", wav(2, 8000, 3))),
    ],
    ids=lambda value: None if len(value) < 20 else "invalid-media",
)
def test_malformed_media_never_creates_payload(capability, media):
    with pytest.raises(ValueError):
        media_payload(capability, "local", "说明", media)


def test_size_and_text_bounds_are_enforced_before_dispatch():
    # A valid PNG one byte over budget has exactly the same base64 length.
    def padded(n):
        original = png()
        padding = b"Memo\0" + b"x" * (n - len(original) - 17)
        return original[:33] + chunk(b"tEXt", padding) + original[33:]

    limit = 2 * 1024 * 1024
    at_limit = data_url("image/png", padded(limit))
    over = data_url("image/png", padded(limit + 1))
    assert len(at_limit) == len(over)
    assert media_payload("vision", "local", "说明", at_limit)[2] == 512
    with pytest.raises(ValueError):
        media_payload("vision", "local", "说明", over)
    for model, prompt in [
        ("local", "  "),
        ("local", "x" * 4001),
        ("bad\r\nmodel", "说明"),
        ("", "说明"),
    ]:
        with pytest.raises(ValueError):
            media_payload("vision", model, prompt, data_url("image/png", png()))
