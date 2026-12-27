import hashlib
import json
from pathlib import Path
from unittest.mock import Mock

import pytest

REPO = "example/yia"
URL = f"https://github.com/{REPO}"
PREVIOUS = {"claude": {"opus-5-5": "", "sonnet-5-5": ""}, "codex": {"gpt": "low"}}
CURRENT = {"claude": {"opus-5-6": "", "sonnet-5-6": ""}, "codex": {"gpt": "low"}}
VERSIONS = {"claude": "0.2.201", "codex": "0.179.0"}


@pytest.fixture
def issues(monkeypatch):
    monkeypatch.syspath_prepend(str(Path(__file__).resolve().parents[1] / "scripts"))
    import model_issues

    return model_issues


def body(marker, status="SDK success, docs success.", docs=""):
    summary = (
        f"{status}\nPRIORITY 번들 모델 목록 변경 (openai-codex 0.179.0, claude-agent-sdk 0.2.201)"
        f"\n\n    claude 모델 추가 · opus-5-6, sonnet-5-6\n\n{marker}\n{docs}"
    )
    digest = hashlib.sha256(summary.encode()).hexdigest()
    return f"<!-- yia-nightly:{digest} -->\n{summary}\n\n{URL}/actions/runs/123\n"


def lock(claude, codex="0.179.0"):
    return (
        f'[[package]]\nname = "claude-agent-sdk"\nversion = "{claude}"\n'
        f'[[package]]\nname = "openai-codex"\nversion = "{codex}"\n'
    )


def test_only_unedited_model_only_reports_qualify(issues):
    marker = issues.marker(PREVIOUS, CURRENT, VERSIONS)
    valid = body(marker)
    assert set(issues.findings(valid.replace("\n", "\r\n"), URL)) == {"claude"}
    for invalid in (
        body(marker, status="SDK failure, docs success."),
        body(marker, status="SDK success, docs failure."),
        body(marker, docs="PRIORITY codex-plan https://example.org"),
        body(marker, docs="PRIORITY claude-sdk 연속 조회 실패"),
        body(""),
        body("<!-- yia-models-v1:invalid -->"),
        valid.replace("opus-5-6", "edited"),
        valid.replace(URL, "https://github.com/other/yia"),
    ):
        assert not issues.findings(invalid, URL)


def test_model_upgrade_needs_the_right_provider_version_and_actual_models(issues):
    changes = issues.findings(body(issues.marker(PREVIOUS, CURRENT, VERSIONS)), URL)
    old = issues.versions(lock("0.2.200"))
    new = issues.versions(lock("0.2.204", "0.180.0"))
    assert issues.resolved(changes, old, new, CURRENT)
    assert issues.resolved(changes, old, issues.versions(lock("0.2.201")), CURRENT)
    assert not issues.resolved(changes, issues.versions(lock("0.2.199")), old, CURRENT)
    assert not issues.resolved(changes, issues.versions(lock("0.2.204")), new, CURRENT)
    assert not issues.resolved(changes, old, issues.versions(lock("0.2.204rc1")), CURRENT)
    for incomplete in ({}, {"opus-5-6": ""}, {**CURRENT["claude"], "sonnet-5-5": ""}):
        assert not issues.resolved(changes, old, new, {"claude": incomplete})


def test_multiple_sdks_may_land_separately_but_all_changes_must_be_present(issues):
    both = {**CURRENT, "codex": {"gpt": "high"}}
    changes = issues.findings(body(issues.marker(PREVIOUS, both, VERSIONS)), URL)
    before = issues.versions(lock("0.2.200", "0.178.0"))
    partial = issues.versions(lock("0.2.201", "0.178.0"))
    after = issues.versions(lock("0.2.201", "0.179.0"))
    assert not issues.resolved(changes, before, partial, both)
    assert not issues.resolved(changes, partial, after, CURRENT)
    assert issues.resolved(changes, partial, after, both)


def test_close_only_matching_open_bot_issues_across_pages(issues, tmp_path, monkeypatch):
    monkeypatch.chdir(tmp_path)
    monkeypatch.setenv("GITHUB_REPOSITORY", REPO)
    monkeypatch.setenv("GITHUB_SERVER_URL", "https://github.com")
    monkeypatch.setenv("BUNDLED_MODELS", json.dumps(CURRENT))
    monkeypatch.setenv("PULL_NUMBER", "22")
    Path("uv.lock").write_text(lock("0.2.204"))
    marker = issues.marker(PREVIOUS, CURRENT, VERSIONS)
    issue = {
        "number": 42,
        "user": {"login": "github-actions[bot]"},
        "labels": [{"name": "yia-nightly"}],
        "state": "open",
        "body": body(marker),
    }
    excluded = [
        dict(issue, number=18, state="closed"),
        dict(issue, number=19, pull_request={}),
        dict(issue, number=20, user={"login": "user"}),
        dict(issue, number=21, body=body(marker, docs="PRIORITY docs changed")),
        dict(issue, number=22, labels=[]),
    ]
    commands = Mock()
    commands.check_output.side_effect = [lock("0.2.200"), json.dumps([excluded, [issue]])]
    monkeypatch.setattr(issues, "subprocess", commands)
    issues.main()
    query = commands.check_output.call_args.args[0]
    assert "--paginate" in query and "state=open&labels=yia-nightly" in query[-1]
    commands.run.assert_called_once_with(
        ["gh", "issue", "close", "42", "--repo", REPO, "--reason", "completed"], check=True
    )
