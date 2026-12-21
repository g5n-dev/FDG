"""Offline FDG protocol demo. Never calls a model, persists inputs or issues a bill."""

import argparse
import base64
import io
import json
import re
import wave
from email import policy
from email.parser import BytesParser
from http.server import BaseHTTPRequestHandler
from socketserver import TCPServer

CHAT = "/v1/chat/completions"
ASR = "/v1/audio/transcriptions"
MAX_BODY = 3 * 1024 * 1024
MAX_MEDIA = 2 * 1024 * 1024
CLARIFY = (
    "本地模拟，请明确一种能力（文本、图文或语音转写）和一项额度，例如图文 50000 Token。"
)


def suggest(prompt):
    """Match explicit inputs only. The caller still chooses the endpoint and permissions."""
    choices = [
        ("语音|转写|音频|asr", "asr", "transcribe", "语音转写"),
        ("多模态|图文|图片|视觉|vision", "vision", "vision", "图文分析"),
        ("文本|承诺识别|text", "text", "generate", "文本生成"),
    ]
    matches = [row for row in choices if re.search(row[0], prompt, re.IGNORECASE)]
    # “生成多模态大模型配置” describes the request, not a second text model.
    if not matches and re.search(r"大模型|llm", prompt, re.IGNORECASE):
        matches = [choices[-1]]
    budget = re.search(
        r"([1-9][0-9]{0,9})\s*(万?)\s*(tokens?|次)", prompt, re.IGNORECASE
    )
    if (
        len(matches) != 1
        or not budget
        or re.findall(r"[0-9]+", prompt) != [budget[1]]
        or re.search(
            r"[-−+.]\s*[0-9]|不要|排除|无需|不需要|交互|合成|朗读|tts",
            prompt,
            re.IGNORECASE,
        )
    ):
        return CLARIFY
    quota = int(budget[1]) * (10000 if budget[2] else 1)
    if quota > 1_000_000_000:
        return CLARIFY
    _, model, feature, name = matches[0]
    if model == "text" and "承诺识别" in prompt:
        feature, name = "claim", "承诺识别"
    return json.dumps(
        {
            "name": "模拟" + name,
            "model": "fdg-demo-" + model,
            "feature": feature,
            "unit": "requests" if budget[3] == "次" else "tokens",
            "quota": quota,
            "purpose": "batch",
        },
        ensure_ascii=False,
    )


def check(condition):
    if not condition:
        raise ValueError


def text(value):
    check(isinstance(value, str) and value.strip() and len(value) <= 4000)
    return value


def unique(pairs):
    result = dict(pairs)
    check(len(result) == len(pairs))
    return result


def chat(body):
    data = json.loads(body.decode("utf-8"), object_pairs_hook=unique)
    check(
        isinstance(data, dict)
        and not set(data) - {"model", "messages", "temperature", "max_tokens"}
        and data.get("temperature", 0) == 0
        and data.get("max_tokens", 128) == 128
    )
    model, messages = data["model"], data["messages"]
    check(isinstance(messages, list) and len(messages) in (1, 2))
    check(
        all(
            isinstance(item, dict) and set(item) == {"role", "content"}
            for item in messages
        )
    )
    if len(messages) == 2:
        check(model == "fdg-demo-agent" and messages[0]["role"] == "system")
        text(messages[0]["content"])
    check(messages[-1]["role"] == "user")
    content = messages[-1]["content"]
    if model == "fdg-demo-agent":
        answer = suggest(text(content))
    elif model == "fdg-demo-text":
        text(content)
        answer = "本地模拟 · 文本请求已收到，未执行推理。"
    elif model == "fdg-demo-vision":
        check(isinstance(content, list) and len(content) == 2)
        prompt, image = content
        check(prompt["type"] == "text" and image["type"] == "image_url")
        check(
            set(prompt) == {"type", "text"}
            and set(image) == {"type", "image_url"}
            and set(image["image_url"]) == {"url"}
        )
        text(prompt["text"])
        prefix, _, value = image["image_url"]["url"].partition(",")
        magic, end = {
            "data:image/png;base64": (b"\x89PNG\r\n\x1a\n", b"IEND\xaeB\x60\x82"),
            "data:image/jpeg;base64": (b"\xff\xd8\xff", b"\xff\xd9"),
        }[prefix]
        raw = base64.b64decode(value, validate=True)
        check(len(raw) <= MAX_MEDIA and raw.startswith(magic) and raw.endswith(end))
        answer = "本地模拟 · 图文请求已收到，未执行图像识别。"
    else:
        raise ValueError
    message = {"role": "assistant", "content": answer}
    return {"choices": [{"finish_reason": "stop", "message": message}]}


def transcription(mime, body):
    # The demo accepts only FDG's small, fully buffered PCM WAV form.
    check(re.fullmatch(r"multipart/form-data;\s*boundary=[a-zA-Z0-9_-]{1,70}", mime))
    form = BytesParser(policy=policy.default).parsebytes(
        b"Content-Type: " + mime.encode("ascii") + b"\r\n\r\n" + body
    )
    check(form.is_multipart() and not form.defects)
    fields = {}
    for part in form.iter_parts():
        key = part.get_param("name", header="content-disposition")
        check(
            key in {"file", "model", "prompt", "response_format"} and key not in fields
        )
        check(part.get_content_disposition() == "form-data" and not part.is_multipart())
        check(not part.defects and not part.get("Content-Transfer-Encoding"))
        if key == "file":
            check(part.get_content_type() == "audio/wav")
        fields[key] = part.get_payload(decode=True)
    check(fields["model"] == b"fdg-demo-asr" and fields["response_format"] == b"json")
    if "prompt" in fields:
        text(fields["prompt"].decode("utf-8"))
    audio = fields["file"]
    check(
        len(audio) <= MAX_MEDIA
        and int.from_bytes(audio[4:8], "little") + 8 == len(audio)
    )
    with wave.open(io.BytesIO(audio), "rb") as wav:
        rate, frames = wav.getframerate(), wav.getnframes()
        check(wav.getnchannels() in (1, 2) and wav.getsampwidth() == 2)
        check(8000 <= rate <= 48000 and 0 < frames <= rate * 60)
        check(len(wav.readframes(frames)) == 2 * wav.getnchannels() * frames)
    return {"text": "本地模拟 · 语音请求已收到，未执行转写。"}


class Handler(BaseHTTPRequestHandler):
    timeout = 3

    def log_message(self, *args):
        pass

    def respond(self, status, result):
        raw = json.dumps(result, ensure_ascii=False).encode()
        self.send_response(status)
        self.send_header("Content-Type", "application/json; charset=utf-8")
        self.send_header("Content-Length", str(len(raw)))
        self.send_header("Connection", "close")
        self.end_headers()
        self.wfile.write(raw)

    def send_error(self, code, message=None, explain=None):
        self.respond(code, {"error": "本地模拟网关无法处理此请求。", "simulated": True})

    def do_POST(self):
        if self.path not in (CHAT, ASR):
            return self.send_error(404)
        lengths = self.headers.get_all("Content-Length", [])
        if (
            "Transfer-Encoding" in self.headers
            or len(lengths) != 1
            or not re.fullmatch(r"[0-9]{1,10}", lengths[0])
        ):
            return self.send_error(400)
        size = int(lengths[0])
        if size > MAX_BODY:
            return self.send_error(413)
        mime = "application/json" if self.path == CHAT else "multipart/form-data"
        if (
            len(self.headers.get_all("Content-Type", [])) != 1
            or self.headers.get_content_type() != mime
        ):
            return self.send_error(415)
        try:
            body = self.rfile.read(size)
            check(len(body) == size)
            result = (
                chat(body)
                if self.path == CHAT
                else transcription(self.headers["Content-Type"], body)
            )
        except (
            ValueError,
            TypeError,
            KeyError,
            AttributeError,
            OSError,
            wave.Error,
            EOFError,
            RuntimeError,
        ):
            return self.send_error(400)
        self.respond(
            200,
            dict(
                result, simulated=True, status="completed", usage={"total_tokens": 37}
            ),
        )


class Gateway(TCPServer):
    allow_reuse_address = True

    def __init__(self, port=18761):
        super().__init__(("127.0.0.1", port), Handler)

    def handle_error(self, request, client_address):
        # Even a broken connection must not print a traceback or peer address.
        pass


def main():
    parser = argparse.ArgumentParser(description="FDG 本机模拟网关，仅供合成数据演练。")
    parser.add_argument("--port", type=int, default=18761, help="监听端口，默认 18761")
    args = parser.parse_args()
    if not 1 <= args.port <= 65535:
        parser.error("端口须为 1 到 65535。")
    with Gateway(args.port) as server:
        print(
            f"本地模拟网关 http://127.0.0.1:{args.port} · 每次模拟 37 Token · 按 Ctrl+C 退出",
            flush=True,
        )
        try:
            server.serve_forever()
        except KeyboardInterrupt:
            pass


if __name__ == "__main__":
    main()
