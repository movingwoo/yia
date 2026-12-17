# YIA · 야

개인 Telegram 비서. 한 봇에서 Mac과 여러 Linux 서버를 선택하고 Codex·Claude 대화, 프로젝트 작업 승인, 리마인더와 브리핑을 관리합니다.

기본값은 단독 실행입니다. [허브를 설정](docs/cluster.md)하면 봇 DM에서 `/pair mac`을 보내고 워커에서 `.venv/bin/yia join`으로 코드를 입력하세요. DM에서 키 지문을 확인하고 허용하면 워커가 자동으로 연결됩니다. 인증서 생성과 갱신도 자동입니다.

## 로컬 확인

Python 3.12와 uv를 사용합니다. 처음 설치할 때 패키지 다운로드가 필요합니다. 테스트에는 봇 토큰, 모델 호출, 구독 로그인이 필요 없습니다.

```bash
uv sync --locked --python 3.12
uv run --frozen pytest -q
uv run --frozen ruff check src scripts tests
uv run --frozen ruff format --check src scripts tests
uv run --frozen python -m yia.backends.probe
```

마지막 명령은 번들 Codex 샌드박스에서 임시 파일 생성을 시험합니다. OS의 샌드박스 지원이 필요합니다. 이 작업 공간에 설치한 uv는 `.tools/bin/uv`로도 실행할 수 있습니다.

## PR 검토와 병합

작업 브랜치를 푸시하고 `gh pr create --base main`으로 PR을 엽니다. PR을 열거나 커밋을 추가하면 GitHub Actions가 Linux와 macOS에서 테스트와 서비스 설정을 검사합니다. Linux에서는 Ruff도 실행합니다. 두 환경이 모두 통과하면 `CI result`가 성공합니다. 병합 후에는 `main`에서도 다시 검사합니다.

1. PR의 **Files changed**에서 변경 내용을 직접 검토합니다. [GitHub에서는 작성자 본인의 승인 리뷰를 지원하지 않습니다.](https://docs.github.com/en/pull-requests/how-tos/review-pull-requests/approving-a-pull-request-with-required-reviews)
2. 저장소 루트에서 `python3 scripts/merge_pr.py 7`처럼 PR 번호를 지정합니다. 조회만 실행하며, CI가 통과하면 검토 링크와 최신 커밋 SHA가 표시됩니다.
3. 검토한 버전과 일치하면 `python3 scripts/merge_pr.py 7 --reviewed <검토한 전체 SHA>`로 병합합니다. [GitHub CLI](https://cli.github.com/manual/gh_pr_merge)가 병합 시점에 SHA를 다시 대조한 뒤 커밋을 하나로 합칩니다. 새 커밋이 추가되면 다시 검토하세요.

이 확인 절차는 로컬 병합 명령에 적용됩니다. [브랜치 보호](https://docs.github.com/en/repositories/configuring-branches-and-merges-in-your-repository/managing-protected-branches/about-protected-branches)가 없으면 직접 푸시와 GitHub의 병합 버튼으로 우회할 수 있습니다. 브랜치 보호를 사용할 수 있는 저장소에서는 `main`에 PR과 `CI result` 통과를 필수로 지정할 수 있습니다.

## 봇 준비

호스트별로 전용 OS 계정과 구독 로그인을 준비합니다. Telegram 봇 토큰은 단독 실행 호스트 또는 허브 한 곳에만 둡니다. 전용 계정에서 저장소 루트를 작업 디렉터리로 사용합니다. 아래 명령은 단독 실행과 허브의 최초 설정용입니다. 새 워커는 [워커 등록](docs/cluster.md#워커-등록)부터 진행하세요.

```bash
umask 077
mkdir -p runtime/workspace runtime/jobs data
cp -n .env.example .env
cp -n config/persona.example.md config/persona.md
cp -n config/providers.example.toml config/providers.toml
cp -n config/projects.example.toml config/projects.toml
```

1. `.env`에 `TELEGRAM_ALLOWED_USER_IDS`, `YIA_HOST_NAME`과 실행 모드를 설정합니다. 단독 실행과 허브에는 `TELEGRAM_BOT_TOKEN`도 지정합니다. 예시의 GitHub 저장소는 실제 배포 저장소로 바꾸거나 비워 둡니다.
2. `config/providers.toml`에서 사용할 백엔드만 켭니다. 기본 설정은 Codex입니다. 모델명을 비워 두면 각 CLI 기본값을 사용합니다.
3. [운영 절차](docs/operations.md)에 따라 로그인합니다. [보안 경계](docs/security.md)를 확인한 후 실행합니다. 연결 후 각 호스트의 활성 백엔드별 카나리 턴이 구독 사용량을 소모합니다.

```bash
uv run --frozen --env-file .env yia run
```

백그라운드 수동 실행은 `uv run --frozen --env-file .env yia start`, 조회·종료는 `.venv/bin/yia status`와 `.venv/bin/yia stop`을 사용합니다. systemd나 launchd에서는 `yia run` 한 개만 띄웁니다.

## Telegram 명령

봇 DM에서 `/help`를 보내면 전체 명령이 나옵니다. 분야별 버튼을 누르면 같은 메시지에서 설명과 복사할 수 있는 예시를 볼 수 있습니다. `/help 예약`, `/help jobs`, `/help remind`처럼 분야나 명령어로 바로 찾을 수도 있습니다. 선택한 서버가 오프라인이어도 도움말은 열립니다.

그룹에서는 `/help@yia_linux_bot`, `/bind@yia_linux_bot notes-app`처럼 명령어 뒤에 실제 봇 이름을 붙입니다.

| 분야 | 명령 예시 | 동작 |
|---|---|---|
| 대화 | `/start`, `/help` | 시작 안내, 전체 명령어와 사용 예시 |
| 대화 | `/status`, `/usage` | 대화 상태와 컨텍스트 점유율, 선택한 서버의 오늘과 이번 주 사용량 |
| 대화 | `/use codex`, `/use claude` | 같은 채팅에서 백엔드별 스레드 전환 |
| 대화 | `/new`, `/undo`, `/compact` | 현재 스레드 보관 후 새 대화 시작, 이전 스레드 복구, 지원되는 백엔드에서 수동 압축 |
| 기억 | `/remember 차를 좋아해`, `/memory`, `/forget 1` | 선택한 서버의 공통 기억 추가·조회·삭제 |
| 서버 | `/hosts`, `/host`, `/host linux1` | 접속 상태 목록, 현재 서버 확인, DM 또는 토픽에서 사용할 서버 선택 |
| 서버 | `/wake`, `/wake linux1` | 현재 서버 또는 지정한 서버 깨우기. [WoL이 감지된 워커](docs/cluster.md#워커-깨우기)는 오프라인일 때 `/host linux1`로 선택해도 기동 시도 |
| 서버 | `/pair`, `/pair linux1`, `/unpair linux1` | 허브 소유자의 DM에서 5분간 유효한 일회용 등록 코드 발급 또는 워커 연결 종료 및 등록 해제 |
| 프로젝트 | `/projects`, `/bind notes-app`, `/unbind` | 프로젝트 목록 조회, 전용 토픽에서 프로젝트 연결·해제 |
| 예약 | `/remind 18:00 퇴근`, `/remind 2027-01-10T09:00 약속` | 다음 18시 또는 지정한 일시에 한 번 알림 |
| 예약 | `/job add morning "0 8 * * 1-5" --provider=codex 오늘의 뉴스 요약` | 평일 오전 8시 브리핑 |
| 예약 | `/job add walk "0 14 * * *" --reminder 산책` | 매일 오후 2시 고정 문구 |
| 예약 | `/jobs`, `/job pause morning`, `/job resume morning`, `/job rm morning` | 예약 목록·일시 정지·재개·삭제 |
| 중단 | `/stop` | 현재 대화의 작업 중단 |
| 중단 | `/panic` | 연결된 모든 서버에 중단 요청, 승인 폐기, 봇 재시작 전까지 프로젝트 작업 잠금 |

서버 선택은 재시작 후에도 유지됩니다. 예약 옵션 `--timezone=Asia/Seoul`, `--keep`은 본문 앞에 둡니다. `--keep`은 프롬프트 작업 전용 스레드를 유지합니다. 일반 프롬프트 작업은 실행마다 새 스레드를 만듭니다.

[설계 원본](설계.md) · [구조](docs/architecture.md) · [보안](docs/security.md) · [운영](docs/operations.md) · [수락 시나리오](docs/acceptance.md)
