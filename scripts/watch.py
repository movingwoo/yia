"""Nightly public documentation monitor. Reads no credentials."""

import difflib
import json
import re
import urllib.request
from html.parser import HTMLParser
from http.client import HTTPException
from pathlib import Path

SOURCES = {
    "claude-plan": "https://support.claude.com/en/articles/15036540-use-the-claude-agent-sdk-with-your-claude-plan",
    "claude-sdk": "https://code.claude.com/docs/en/agent-sdk/python",
    "claude-code": "https://raw.githubusercontent.com/anthropics/claude-code/main/CHANGELOG.md",
    "codex-plan": "https://help.openai.com/en/articles/11369540",
    "codex-credits": "https://help.openai.com/en/articles/12642688-chatgpt-rate-card-plus-and-pro-plans",
    "codex-sdk": "https://learn.chatgpt.com/docs/codex-sdk",
    "codex-releases": "https://api.github.com/repos/openai/codex/releases/latest",
}
RELEASES = {"claude-code", "codex-releases"}
BREAKING = re.compile(
    r"\b(?<!no )(?<!non-)breaking(?: changes?\b|:)"
    r"|\b(deprecat(?:e[ds]?|ing|ions?)|no longer support(?:s|ed)?|end of support)\b",
    re.I,
)
POLICY = re.compile(
    r"\b(billing|billed|subscriptions?|oauth|api keys?|usage limits?|credits?|charged?|pricing)\b",
    re.I,
)
SKIP = {"style", "script", "nav", "footer", "svg", "noscript", "template", "aside", "time"}


class Body(HTMLParser):
    def __init__(self):
        super().__init__()
        self.skip = 0
        self.parts = []
        self.article = []
        self.in_article = False

    def handle_starttag(self, tag, attrs):
        if tag in SKIP:
            self.skip += 1
        elif tag == "article" and not self.skip:
            self.in_article = True

    def handle_endtag(self, tag):
        if tag in SKIP:
            self.skip = max(0, self.skip - 1)
        elif tag == "article" and not self.skip:
            self.in_article = False

    def handle_data(self, data):
        if not self.skip and data.strip():
            parts = self.article if self.in_article else self.parts
            parts.append(" ".join(data.split()))


def normalize(text):
    parser = Body()
    parser.feed(text)
    lines = []
    for line in parser.article or parser.parts:
        if line.casefold() == "related articles":
            break
        if not line.lower().startswith("updated:"):
            lines.append(line)
    return "\n".join(lines)


def fetch(name, url):
    request = urllib.request.Request(url, headers={"User-Agent": "YIA docs monitor"})
    with urllib.request.urlopen(request, timeout=25) as response:
        text = response.read(5_000_000).decode("utf-8", "replace")
    if name == "codex-releases":
        release = json.loads(text)
        if not isinstance(release, dict) or not isinstance(release.get("body"), str):
            raise ValueError("Missing release notes")
        return release["body"]
    text = text if name == "claude-code" else normalize(text)
    if len(text) < 50:
        raise ValueError("Empty source")
    return text


def relevant(name, line):
    if BREAKING.search(line):
        return True
    if name in RELEASES:
        return False
    if name == "codex-credits" and re.fullmatch(r"\d[\d,.]*", line):
        return True
    return bool(POLICY.search(line))


def change(path, text):
    old = path.read_text() if path.exists() else None
    if text == old:
        return ""
    path.write_text(text)
    if old is None:
        return ""
    # Release notes rotate. Dropping an old entry is not a new breaking change.
    signs = "+" if path.name in RELEASES else ("+", "-")
    diff = difflib.unified_diff(old.splitlines(), text.splitlines(), n=0, lineterm="")
    return "\n".join(
        line for line in diff if line.startswith(signs) and relevant(path.name, line[1:])
    )


def main():
    directory = Path(".watch")
    directory.mkdir(exist_ok=True)
    report = []
    for name, url in SOURCES.items():
        failed = directory / f"{name}.failed"
        try:
            text = fetch(name, url)
        except (OSError, HTTPException, ValueError) as exc:
            print(f"{name} fetch failed ({type(exc).__name__})")
            count = int(failed.read_text()) + 1 if failed.exists() else 1
            failed.write_text(str(count))
            if count == 2:
                report.append(f"PRIORITY {name} 연속 조회 실패 · {url}")
            continue
        failed.unlink(missing_ok=True)
        diff = change(directory / name, text)
        if diff:
            # Indent untrusted text, avoid mentions in issues.
            excerpt = diff[:6000].replace("@", "＠").replace("\n", "\n    ")
            report.append(f"PRIORITY {name} {url}\n\n    {excerpt}")
    Path("report.txt").write_text("\n\n".join(report))


if __name__ == "__main__":
    main()
