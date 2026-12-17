"""Exercise the local merge command without GitHub credentials or network requests."""

import json
import runpy
from pathlib import Path
from unittest.mock import patch

import pytest

SCRIPT = Path(__file__).resolve().parents[1] / "scripts/merge_pr.py"
PR = {
    "url": "https://github.com/example/yia/pull/7",
    "state": "OPEN",
    "isDraft": False,
    "baseRefName": "main",
    "reviewDecision": "",
    "headRefOid": "a" * 40,
}
RESULT = {"name": "CI result", "workflow": "CI", "event": "pull_request", "state": "SUCCESS"}


def invoke(args, pr, checks):
    with (
        patch("sys.argv", [str(SCRIPT), "7", *args]),
        patch("subprocess.check_output", side_effect=[json.dumps(pr), json.dumps(checks)]),
        patch("subprocess.run") as merge,
    ):
        runpy.run_path(str(SCRIPT), run_name="__main__")
        return merge


def test_merge_requires_explicit_reviewed_commit(capsys):
    head = PR["headRefOid"]
    invoke([], PR, [RESULT]).assert_not_called()
    assert head in capsys.readouterr().out
    invoke(["--reviewed", head], PR, [RESULT]).assert_called_once_with(
        ["gh", "pr", "merge", "7", "--squash", "--match-head-commit", head], check=True
    )


@pytest.mark.parametrize(
    "change",
    [
        {"state": "CLOSED"},
        {"isDraft": True},
        {"baseRefName": "other"},
        {"headRefOid": "b" * 40},
        {"reviewDecision": "CHANGES_REQUESTED"},
        {"reviewDecision": "REVIEW_REQUIRED"},
    ],
)
def test_ineligible_pr_rejected(change):
    with pytest.raises(SystemExit):
        invoke(["--reviewed", PR["headRefOid"]], PR | change, [RESULT])


@pytest.mark.parametrize(
    "checks",
    [
        [],
        [RESULT | {"name": "test (ubuntu-latest)"}],
        [RESULT | {"event": "push"}],
        [RESULT | {"workflow": "Nightly"}],
        [RESULT | {"state": "PENDING"}],
        [RESULT | {"state": "CANCELLED"}],
        [RESULT | {"state": "SKIPPED"}],
        [RESULT | {"state": "FAILURE"}],
        [RESULT, RESULT | {"name": "test (macos-latest)", "state": "FAILURE"}],
    ],
)
def test_incomplete_or_failed_ci_rejected(checks):
    with pytest.raises(SystemExit):
        invoke(["--reviewed", PR["headRefOid"]], PR, checks)
