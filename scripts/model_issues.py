"""Link Nightly model changes to verified SDK upgrades on the default branch."""

import base64
import hashlib
import json
import os
import re
import subprocess
import tomllib
from pathlib import Path

SDKS = {"codex": "openai-codex", "claude": "claude-agent-sdk"}


def marker(previous, current, versions):
    # Keep the machine-readable changes independent of the translated, truncated excerpt.
    changes = {}
    for provider, models in current.items():
        old = previous.get(provider)
        if not old or old == models:
            continue
        changes[provider] = {
            "version": versions[provider],
            "added": sorted(models.keys() - old.keys()),
            "removed": sorted(old.keys() - models.keys()),
            "settings": {
                name: models[name]
                for name in models.keys() & old.keys()
                if models[name] != old[name]
            },
        }
    payload = json.dumps(changes, sort_keys=True, separators=(",", ":")).encode()
    return f"<!-- yia-models-v1:{base64.b64encode(payload).decode()} -->"


def findings(body, repo_url):
    digest, _, rest = body.replace("\r\n", "\n").partition("\n")
    summary, _, run = rest.rstrip("\n").rpartition("\n\n")
    if not re.fullmatch(re.escape(repo_url) + r"/actions/runs/\d+", run):
        return {}
    if digest != f"<!-- yia-nightly:{hashlib.sha256(summary.encode()).hexdigest()} -->":
        return {}
    # Nightly appends the documentation report after the model report, if any.
    if not summary.startswith("SDK success, docs success.\nPRIORITY 번들 모델 목록 변경 ("):
        return {}
    match = re.search(r"\n<!-- yia-models-v1:(\S+) -->\n\Z", summary)
    if not match or summary.count("\nPRIORITY ") != 1:
        return {}
    try:
        result = json.loads(base64.b64decode(match[1], validate=True))
    except ValueError:
        return {}
    return result if isinstance(result, dict) else {}


def release(version):
    # Only compare stable SDK releases. Leave unfamiliar version schemes for review.
    if isinstance(version, str) and re.fullmatch(r"\d+\.\d+\.\d+", version):
        return tuple(map(int, version.split(".")))
    return None


def versions(lock):
    packages = {p["name"]: p.get("version") for p in tomllib.loads(lock)["package"]}
    return {key: release(packages.get(sdk)) for key, sdk in SDKS.items()}


def resolved(changes, before, after, catalogs):
    upgraded = False
    for provider, change in changes.items():
        old, new = before.get(provider), after.get(provider)
        models = catalogs.get(provider)
        if not old or not new or not isinstance(models, dict) or not models:
            return False
        if not isinstance(change, dict) or set(change) != {
            "version",
            "added",
            "removed",
            "settings",
        }:
            return False
        required = release(change.get("version"))
        if not required or new < required or new < old:
            return False
        upgraded |= new > old
        added, removed, settings = (change.get(k) for k in ("added", "removed", "settings"))
        if (
            not isinstance(added, list)
            or not isinstance(removed, list)
            or not isinstance(settings, dict)
            or not all(isinstance(name, str) for name in added + removed)
        ):
            return False
        if not (added or removed or settings):
            return False
        if not all(name in models for name in added) or any(name in models for name in removed):
            return False
        if any(name not in models or models[name] != value for name, value in settings.items()):
            return False
    return upgraded


def main():
    repo = os.environ["GITHUB_REPOSITORY"]
    pull = int(os.environ["PULL_NUMBER"])
    url = f"{os.environ['GITHUB_SERVER_URL']}/{repo}"
    catalogs = json.loads(os.environ["BUNDLED_MODELS"])
    before = versions(subprocess.check_output(["git", "show", "HEAD^:uv.lock"], text=True))
    after = versions(Path("uv.lock").read_text())
    query = (
        f"repos/{repo}/issues?state=open&labels=yia-nightly"
        "&creator=github-actions%5Bbot%5D&per_page=100"
    )
    pages = json.loads(subprocess.check_output(["gh", "api", "--paginate", "--slurp", query]))
    for page in pages:
        for issue in page:
            if (
                issue["state"] != "open"
                or "pull_request" in issue
                or issue["user"]["login"] != "github-actions[bot]"
                or not any(label["name"] == "yia-nightly" for label in issue["labels"])
            ):
                continue
            changes = findings(issue.get("body") or "", url)
            if not resolved(changes, before, after, catalogs):
                continue
            number = issue["number"]
            subprocess.run(
                ["gh", "issue", "close", str(number), "--repo", repo, "--reason", "completed"],
                check=True,
            )
            print(f"Closed #{number} after Dependabot PR #{pull}")


if __name__ == "__main__":
    main()
