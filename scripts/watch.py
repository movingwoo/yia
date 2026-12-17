"""Nightly public documentation monitor. Reads no credentials."""

import difflib
import hashlib
import re
import urllib.request
from html.parser import HTMLParser
from pathlib import Path

SOURCES = {
    "claude-plan": "https://support.claude.com/en/articles/15036540-use-the-claude-agent-sdk-with-your-claude-plan",
    "claude-sdk": "https://code.claude.com/docs/en/agent-sdk/python",
    "claude-code": "https://raw.githubusercontent.com/anthropics/claude-code/main/CHANGELOG.md",
    "codex-plan": "https://help.openai.com/en/articles/11369540",
    "codex-credits": "https://help.openai.com/en/articles/12642688-chatgpt-rate-card-plus-and-pro-plans",
    "codex-sdk": "https://learn.chatgpt.com/docs/codex-sdk",
    "codex-releases": "https://github.com/openai/codex/releases.atom",
}
KEYWORDS = re.compile(r"billing|subscription|agent sdk|\s-p\b|oauth|deprecat|breaking", re.I)


class Body(HTMLParser):
    def __init__(self):
        super().__init__()
        self.skip = 0
        self.parts = []

    def handle_starttag(self, tag, attrs):
        if tag in ("style", "script", "nav", "footer", "svg", "noscript"):
            self.skip += 1

    def handle_endtag(self, tag):
        if tag in ("style", "script", "nav", "footer", "svg", "noscript"):
            self.skip = max(0, self.skip - 1)

    def handle_data(self, data):
        if not self.skip and data.strip():
            self.parts.append(" ".join(data.split()))


def normalize(text):
    parser = Body()
    parser.feed(text)
    return "\n".join(parser.parts)


def change(path, text):
    old = path.read_text() if path.exists() else ""
    if not text or len(text) < 50:
        raise ValueError("Empty source")
    path.write_text(text)
    if not old or hashlib.sha256(text.encode()).digest() == hashlib.sha256(old.encode()).digest():
        return ""
    return "\n".join(difflib.unified_diff(old.splitlines(), text.splitlines(), n=1, lineterm=""))


def main():
    directory = Path(".watch")
    directory.mkdir(exist_ok=True)
    report = []
    for name, url in SOURCES.items():
        try:
            request = urllib.request.Request(url, headers={"User-Agent": "YIA docs monitor"})
            with urllib.request.urlopen(request, timeout=25) as response:
                text = response.read(5_000_000).decode("utf-8", "replace")
            diff = change(directory / name, text if name == "claude-code" else normalize(text))
            if diff:
                level = "PRIORITY " if KEYWORDS.search(diff) else ""
                # Indent untrusted text, avoid mentions in issues.
                excerpt = diff[:6000].replace("@", "＠").replace("\n", "\n    ")
                report.append(f"{level}{name} {url}\n\n    {excerpt}")
        except Exception as exc:
            report.append(f"PRIORITY {name} fetch failed ({type(exc).__name__})")
    Path("report.txt").write_text("\n\n".join(report))


if __name__ == "__main__":
    main()
