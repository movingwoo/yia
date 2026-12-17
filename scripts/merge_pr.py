"""Check a YIA PR by default. Merge only the commit explicitly reviewed by the user."""

import argparse
import json
import subprocess


def read_pr(command, number, fields):
    output = subprocess.check_output(
        ["gh", "pr", command, str(number), "--json", fields], text=True
    )
    return json.loads(output)


def main():
    parser = argparse.ArgumentParser(description="PR 검사 결과와 검토한 커밋을 확인합니다.")
    parser.add_argument("number", type=int, help="PR 번호")
    parser.add_argument("--reviewed", metavar="SHA", help="직접 검토한 전체 커밋 SHA로 병합")
    args = parser.parse_args()
    if args.number < 1:
        parser.error("PR 번호는 양수여야 합니다.")

    pr = read_pr("view", args.number, "url,state,isDraft,baseRefName,headRefOid,reviewDecision")
    if pr["state"] != "OPEN" or pr["isDraft"] or pr["baseRefName"] != "main":
        raise SystemExit("main 대상의 열린 PR만 병합할 수 있습니다. 초안은 검토 준비로 전환하세요.")
    if pr["reviewDecision"] in {"CHANGES_REQUESTED", "REVIEW_REQUIRED"}:
        raise SystemExit("변경 요청 또는 필수 검토가 남아 있습니다.")
    head = pr["headRefOid"]
    if args.reviewed is not None and args.reviewed != head:
        raise SystemExit("검토한 커밋과 최신 커밋이 다릅니다. 변경 내용을 다시 검토하세요.")

    checks = read_pr("checks", args.number, "workflow,event,name,state")
    ci = [
        check for check in checks if check["workflow"] == "CI" and check["event"] == "pull_request"
    ]
    if not any(check["name"] == "CI result" for check in ci):
        raise SystemExit("CI result 검사를 찾지 못했습니다.")
    if any(check["state"] != "SUCCESS" for check in ci):
        raise SystemExit("PR의 CI가 모두 통과해야 합니다.")

    if args.reviewed is None:
        print(f"CI 통과 · {pr['url']}/files\n검토할 커밋 {head}")
        return
    subprocess.run(
        ["gh", "pr", "merge", str(args.number), "--squash", "--match-head-commit", head], check=True
    )


if __name__ == "__main__":
    try:
        main()
    except FileNotFoundError:
        raise SystemExit("GitHub CLI(gh)가 필요합니다.") from None
    except subprocess.CalledProcessError as exc:
        raise SystemExit(exc.returncode) from None
