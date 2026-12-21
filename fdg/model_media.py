"""Build bounded, in-memory media requests. No filesystem or transport access."""

import base64
import io
import json
import re
import struct
import wave
import zlib

import httpx
from fastapi import HTTPException

from .voice_calls import validated_audio

MAX_MEDIA_BYTES = 2 * 1024 * 1024
MAX_MEDIA_LENGTH = len("data:image/jpeg;base64,") + 4 * ((MAX_MEDIA_BYTES + 2) // 3)
MAX_PIXELS = 4 * 1024 * 1024
MAX_AUDIO_SECONDS = 60
_PNG = "data:image/png;base64"
_JPEG = "data:image/jpeg;base64"
_WAV = "data:audio/wav;base64"
_BAD_IMAGE = "请提供结构完整的静态 PNG 或 JPEG 图片。"


def _dimensions(w: int, h: int) -> None:
    if not (1 <= w <= 4096 and 1 <= h <= 4096 and w * h <= MAX_PIXELS):
        raise ValueError("图片每边最多 4096 像素，总像素不能超过 4194304。")


def _png(raw: bytes) -> tuple[int, int]:
    if not raw.startswith(b"\x89PNG\r\n\x1a\n\x00\x00\x00\rIHDR") or len(raw) < 45:
        raise ValueError(_BAD_IMAGE)
    w, h, depth, color, compression, filtering, interlace = struct.unpack_from(
        ">IIBBBBB", raw, 16
    )
    _dimensions(w, h)
    channels = {0: 1, 2: 3, 3: 1, 4: 2, 6: 4}
    depths = {0: (1, 2, 4, 8, 16), 3: (1, 2, 4, 8)}
    if (
        color not in channels
        or depth not in depths.get(color, (8, 16))
        or compression
        or filtering
        or interlace not in (0, 1)
    ):
        raise ValueError(_BAD_IMAGE)
    pos = 8
    compressed = bytearray()
    palette = False
    ended = False
    for _ in range(4096):
        if pos + 12 > len(raw):
            raise ValueError(_BAD_IMAGE)
        size, kind = struct.unpack_from(">I4s", raw, pos)
        end = pos + 8 + size
        if (
            end + 4 > len(raw)
            or zlib.crc32(raw[pos + 4 : end]) != struct.unpack_from(">I", raw, end)[0]
        ):
            raise ValueError(_BAD_IMAGE)
        if kind == b"IEND":
            if size or end + 4 != len(raw) or not compressed:
                raise ValueError(_BAD_IMAGE)
            break
        if kind == b"IDAT":
            if ended or (color == 3 and not palette):
                raise ValueError(_BAD_IMAGE)
            compressed.extend(raw[pos + 8 : end])
        elif kind == b"PLTE":
            if (
                palette
                or compressed
                or color in (0, 4)
                or not 0 < size <= 768
                or size % 3
            ):
                raise ValueError(_BAD_IMAGE)
            palette = True
        elif pos != 8:
            if not re.fullmatch(rb"[a-z][a-zA-Z][A-Z][a-zA-Z]", kind) or kind in (
                b"acTL",
                b"fcTL",
                b"fdAT",
            ):
                raise ValueError(_BAD_IMAGE)
            ended = bool(compressed)
        pos = end + 4
    else:
        raise ValueError(_BAD_IMAGE)

    # Each Adam7 pass has its own row lengths and filter bytes. Never inflate
    # more than the declared image plus a one-byte overrun sentinel.
    passes = (
        (
            (0, 0, 8, 8),
            (4, 0, 8, 8),
            (0, 4, 4, 8),
            (2, 0, 4, 4),
            (0, 2, 2, 4),
            (1, 0, 2, 2),
            (0, 1, 1, 2),
        )
        if interlace
        else ((0, 0, 1, 1),)
    )
    rows = []
    for x, y, dx, dy in passes:
        width = len(range(x, w, dx))
        if width:
            stride = 1 + (width * depth * channels[color] + 7) // 8
            rows.extend([stride] * len(range(y, h, dy)))
    expected = sum(rows)
    inflater = zlib.decompressobj()
    try:
        pixels = inflater.decompress(compressed, expected + 1)
    except zlib.error:
        raise ValueError(_BAD_IMAGE) from None
    if len(pixels) != expected or not inflater.eof or inflater.unused_data:
        raise ValueError(_BAD_IMAGE)
    offset = 0
    for stride in rows:
        if pixels[offset] > 4:
            raise ValueError(_BAD_IMAGE)
        offset += stride
    return w, h


def _jpeg(raw: bytes) -> tuple[int, int]:
    # Bound the container and frame before forwarding. Entropy decoding
    # remains the model provider's job, never proof of successful inference.
    if not raw.startswith(b"\xff\xd8"):
        raise ValueError(_BAD_IMAGE)
    pos = 2
    frame = None
    scanned = False
    tables = set()
    for _ in range(4096):
        if raw[pos : pos + 1] != b"\xff":
            break
        while pos < len(raw) and raw[pos] == 0xFF:
            pos += 1
        if pos >= len(raw):
            break
        tag = raw[pos]
        pos += 1
        if tag == 0xD9 and scanned and frame and pos == len(raw):
            return frame
        if pos + 2 > len(raw):
            break
        size = int.from_bytes(raw[pos : pos + 2], "big")
        if size < 2 or pos + size > len(raw):
            break
        segment = raw[pos + 2 : pos + size]
        pos += size
        if tag in (0xC0, 0xC1, 0xC2):
            if (
                frame
                or len(segment) < 6
                or segment[0] != 8
                or segment[5] not in (1, 3, 4)
                or size != 8 + 3 * segment[5]
            ):
                break
            h, w = struct.unpack_from(">HH", segment, 1)
            _dimensions(w, h)
            frame = (w, h)
        elif tag in (0xDB, 0xC4):
            if len(segment) < (65 if tag == 0xDB else 18):
                break
            tables.add(tag)
        elif tag == 0xDA:
            if (
                not frame
                or len(tables) != 2
                or not segment
                or not 1 <= segment[0] <= 4
                or size != 6 + 2 * segment[0]
            ):
                break
            # FF 00 encodes data; restart markers do not end the current scan.
            match = _SCAN_END.search(raw, pos)
            if not match or match.start() == pos:
                break
            scanned = True
            pos = match.start()
        elif tag not in (0xDD, 0xFE) and not 0xE0 <= tag <= 0xEF:
            break
    raise ValueError(_BAD_IMAGE)


_SCAN_END = re.compile(rb"\xff[^\x00\xff\xd0-\xd7]")


def _audio(raw: bytes, encoded: str) -> tuple[bytes, int]:
    try:
        with wave.open(io.BytesIO(raw), "rb") as stream:
            rate, frames = stream.getframerate(), stream.getnframes()
        if rate <= 0 or frames <= 0 or frames > rate * MAX_AUDIO_SECONDS:
            raise ValueError("录音须为 60 秒以内的非空 PCM WAV。")
        # The caller checks consent before dispatch. Reuse the voice module's
        # RIFF size, format, alignment and metadata stripping checks.
        pcm = validated_audio(encoded, True, round(1000 * frames / rate))
    except (
        wave.Error,
        EOFError,
        struct.error,
        RuntimeError,
        HTTPException,
        OverflowError,
        OSError,
    ):
        raise ValueError(
            "请提供有效的 16 位 PCM WAV，单声道或双声道，采样率 8–48 kHz。"
        ) from None
    return pcm, (frames * 50 + rate - 1) // rate


def media_payload(
    capability: str, model: str, text: str, media: str
) -> tuple[bytes, str, int]:
    """Return body, content type and local media-only token estimate, not usage."""
    if not all(isinstance(s, str) for s in (capability, model, text, media)):
        raise ValueError("媒体、模型和提示必须为字符串。")
    if not re.fullmatch(r"[A-Za-z0-9_.:/-]{1,90}", model) or len(text) > 4000:
        raise ValueError("模型名称无效或提示超过 4000 字。")
    if len(media) > MAX_MEDIA_LENGTH:
        raise ValueError("媒体文件不能超过 2 MiB。")
    prefix, _, encoded = media.partition(",")
    vision = capability == "vision" and prefix in (_PNG, _JPEG)
    if not (vision or (capability == "transcribe" and prefix == _WAV)):
        raise ValueError("请按能力提供内嵌的 PNG、JPEG 或 WAV 数据。")
    try:
        raw = base64.b64decode(encoded, validate=True)
    except ValueError:
        raise ValueError("媒体的 Base64 编码无效。") from None
    if (
        not raw
        or len(raw) > MAX_MEDIA_BYTES
        or base64.b64encode(raw).decode("ascii") != encoded
    ):
        raise ValueError("媒体须为规范 Base64 编码，解码后非空且不超过 2 MiB。")
    if vision:
        if not text.strip():
            raise ValueError("请输入图片分析要求。")
        w, h = _png(raw) if prefix == _PNG else _jpeg(raw)
        content = [
            {"type": "text", "text": text},
            {"type": "image_url", "image_url": {"url": media}},
        ]
        payload = {
            "model": model,
            "messages": [{"role": "user", "content": content}],
            "max_tokens": 128,
            "temperature": 0,
        }
        budget = 512 * ((w + 511) // 512) * ((h + 511) // 512)
        return (
            json.dumps(payload, ensure_ascii=False, separators=(",", ":")).encode(),
            "application/json",
            budget,
        )

    pcm, budget = _audio(raw, encoded)
    fields = {"model": model, "response_format": "json"}
    if text.strip():
        fields["prompt"] = text
    # Request only serializes the multipart body. No client or transport is created.
    request = httpx.Request(
        "POST",
        "/v1/audio/transcriptions",
        data=fields,
        files={"file": ("audio.wav", pcm, "audio/wav")},
    )
    return request.read(), request.headers["Content-Type"], budget
