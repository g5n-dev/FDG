"""Build a self-contained offline reader from trusted FDG docs and browser captures."""

import argparse
import base64
import html
import json
import posixpath
import re
from pathlib import Path
from urllib.parse import unquote

from markdown_it import MarkdownIt
from playwright.sync_api import sync_playwright

MENU = {
    "项目": {
        "README.md": "项目首页",
        "docs/delivery-dsl.md": "指标契约与评测",
        "docs/demos.md": "交互演示",
        "docs/first-run.md": "首次上手",
        "docs/principles.md": "设计理念",
    },
    "技术": {
        "docs/architecture.md": "架构设计",
        "docs/runtime.md": "运行实现",
        "manual/05-performance.md": "后端性能与并发",
        "docs/voice-agent-assessments.md": "语音与 Agent 评测",
        "manual/site-scan.md": "原站扫描与建模",
        "docs/extensions.md": "扩展开发",
        "docs/README.md": "完整文档",
    },
    "社区": {
        "docs/project-intro.md": "分享讲稿",
        "CONTRIBUTING.md": "贡献指南",
        "SECURITY.md": "安全报告",
        "docs/release-checklist.md": "发布检查",
        "README.en.md": "English",
    },
}
STEPS = {
    "delivery": 14,
    "tenant": 4,
    "workflow": 5,
    "tools": 4,
    "budget": 6,
    "delegation": 5,
}
DEST = Path("artifacts/open-source/FDG-Guide.html")


def blob(path):
    mime = {".png": "png", ".svg": "svg+xml", ".gif": "gif"}[path.suffix]
    return (
        "data:image/" + mime + ";base64," + base64.b64encode(path.read_bytes()).decode()
    )


def inline_image(match):
    # Only direct media files may be embedded, including after resolving symlinks.
    path = Path(match["path"])
    if path.resolve(strict=True) != path.absolute():
        raise ValueError(f"无效的手册图片路径：{match['path']}")
    return match["prefix"] + '"' + blob(path) + f'" data-media="{path.stem}"'


def key(name):
    return "home" if name == "README.md" else name.removesuffix(".md")


def render_charts(markup, mermaid):
    with sync_playwright() as pw:
        browser = pw.chromium.launch(headless=True)
        page = browser.new_page()
        page.route("**/*", lambda route: route.abort())
        page.add_script_tag(path=mermaid)
        page.evaluate(
            "mermaid.initialize({startOnLoad:false,securityLevel:'strict',theme:'neutral'})"
        )
        charts = iter(range(1000))

        def chart(match):
            svg = page.evaluate(
                'async ([id,src])=>(await mermaid.render("chart"+id,src)).svg',
                [next(charts), html.unescape(match[1])],
            )
            return '<div class="chart">' + svg + "</div>"

        result = re.sub(
            r'<pre><code class="language-mermaid">(.*?)</code></pre>',
            chart,
            markup,
            flags=re.DOTALL,
        )
        browser.close()
        return result


def as_js(value):
    return json.dumps(value, ensure_ascii=False).replace("</", "<\\/")


def build(proofs, mermaid):
    docs = [name for group in MENU.values() for name in group]
    docs.append("DEVELOPMENT.md")
    for folder in ("docs", "manual"):
        docs.extend(str(p) for p in sorted(Path(folder).glob("[0-9]*.md")))
    docs.extend(
        [
            "manual/voice-asr.md",
            "manual/result-access.md",
            "manual/open-debug.md",
            "manual/replay-upgrade.md",
        ]
    )
    media = {
        name: {
            "gif": blob(Path(f"docs/media/{name}.gif")),
            "slides": [blob(proofs / f"{name}-{n}.png") for n in range(1, steps + 1)],
        }
        for name, steps in STEPS.items()
    }
    nav = "".join(
        f"<b>{group}</b>"
        + "".join(
            f'<a href="#{key(file)}">{title}</a>' for file, title in links.items()
        )
        for group, links in MENU.items()
    )
    markdown = MarkdownIt("commonmark", {"html": True}).enable("table")
    pages = {}
    count = 0

    def href(match):
        nonlocal count
        url = html.unescape(match[1])
        if url.startswith(("https:", "http:", "mailto:")):
            return match[0]
        count += 1
        rel, _, anchor = url.partition("#")
        source = (
            posixpath.normpath(posixpath.join(posixpath.dirname(file), unquote(rel)))
            if rel
            else file
        )
        if not Path(source).exists():
            raise FileNotFoundError(f"{file} → {url}")
        if source in docs:
            target = "#" + key(source) + ("::" + anchor if anchor else "")
        elif (
            source.startswith("docs/media/")
            and source.endswith(".gif")
            and Path(source).stem in media
        ):
            target = "#docs/demos::demo-" + Path(source).stem
        else:
            target = "../../" + source + ("#" + anchor if anchor else "")
        return 'href="' + html.escape(target, quote=True) + '"'

    for file in docs:
        data = markdown.render(Path(file).read_text(encoding="utf-8"))
        data = re.sub(r'href="([^"]+)"', href, data)
        if 'class="language-mermaid"' in data:
            data = render_charts(data, mermaid)
        data = re.sub(
            r'<p><img src="(?:docs/)?media/(\w+)\.gif" alt="([^"]*)"(?: /)?>\s*</p>',
            r'<figure data-kind="\1" aria-label="\2"></figure>',
            data,
        )
        data = re.sub(
            r"""(?P<prefix><(?:img\b[^>]*?\ssrc|source\b[^>]*?\ssrcset)=)(["'])"""
            r"(?P<path>docs/media/[\w-][\w.-]*\.(?:svg|png))\2",
            inline_image,
            data,
        )
        pages[key(file)] = data.replace(
            "<table>", '<div class="scroll"><table>'
        ).replace("</table>", "</table></div>")
    if pages["home"].count("<figure") != len(STEPS):
        raise ValueError("首页演示与录制清单不一致")
    template = Path(__file__).with_suffix(".html").read_text(encoding="utf-8")
    delivery = json.loads(Path("examples/delivery.json").read_text(encoding="utf-8"))
    outcomes = json.loads(Path("examples/outcomes.json").read_text(encoding="utf-8"))
    result = (
        template.replace("<!--menu-->", nav)
        .replace('src="web/mark.svg"', 'src="' + blob(Path("web/mark.svg")) + '"')
        .replace("/*delivery*/", as_js(delivery))
        .replace("/*outcomes*/", as_js(outcomes))
        .replace("/*media*/", as_js(media))
        .replace("/*pages*/", as_js(pages))
    )
    DEST.parent.mkdir(exist_ok=True, parents=True)
    DEST.write_text(result, encoding="utf-8")
    print(
        f"{DEST} · {len(pages)} 篇文档 · 已核对 {count} 处本地引用 · {len(media)} 组演示"
    )


if __name__ == "__main__":
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument(
        "--proofs", type=Path, required=True, help="FDG_DEMO_PROOFS 录制目录"
    )
    parser.add_argument(
        "--mermaid", type=Path, required=True, help="受信任的本地 mermaid.min.js"
    )
    args = parser.parse_args()
    build(args.proofs, args.mermaid)
