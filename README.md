# YIA · 야

개인 Telegram 비서. 한 봇에서 Mac과 여러 Linux 서버를 선택하고 Codex·Claude 대화, 프로젝트 작업 승인, 리마인더와 브리핑을 관리합니다.

기본값은 단독 실행입니다. [자동 승계](docs/cluster.md#자동-승계)를 쓰려면 각 기기에 `YIA_MODE=auto`, 같은 봇 토큰과 허용 사용자 ID, 서로 다른 서버명을 설정하세요. 첫 기기가 마스터가 되고 장애가 나면 합류 순서대로 슬레이브가 승계합니다. `/hosts`에서 현재 순서를 확인합니다. 별도 서버나 수동 인증서 교환은 필요 없습니다.

한 곳에만 토큰을 두고 싶다면 [고정 허브](docs/cluster.md#허브-설정)를 사용하세요. 봇 DM에서 `/pair mac`을 보내고 워커에서 `.venv/bin/yia join`으로 코드를 입력합니다. DM에서 키 지문을 확인하고 허용하면 워커가 자동으로 연결됩니다.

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

## 봇 준비

호스트별로 전용 OS 계정과 구독 로그인을 준비합니다. 전용 계정에서 저장소 루트를 작업 디렉터리로 사용합니다. 아래 명령은 단독 실행, 자동 승계와 고정 허브의 최초 설정용입니다. 고정 워커는 [워커 등록](docs/cluster.md#워커-등록)부터 진행하세요.

```bash
umask 077
mkdir -p runtime/workspace runtime/jobs data
uv run --frozen yia sync-env
cp -n config/persona.example.md config/persona.md
cp -n config/providers.example.toml config/providers.toml
cp -n config/projects.example.toml config/projects.toml
```

1. `.env`에 `TELEGRAM_ALLOWED_USER_IDS`, `YIA_HOST_NAME`과 실행 모드를 설정합니다. 단독 실행, 자동 승계와 고정 허브에는 `TELEGRAM_BOT_TOKEN`도 지정합니다. GitHub 점검이 필요할 때만 `YIA_GITHUB_REPOSITORY`에 `owner/repo`를 지정합니다.
2. `config/providers.toml`에서 사용할 백엔드만 켭니다. 기본 설정은 Codex입니다. 모델명을 비워 두면 각 CLI 기본값을 사용합니다.
3. [운영 절차](docs/operations.md)에 따라 로그인합니다. [보안 경계](docs/security.md)를 확인한 후 실행합니다. 연결 후 각 호스트의 활성 백엔드별 카나리 턴이 구독 사용량을 소모합니다.

```bash
uv run --frozen --env-file .env yia run
```

백그라운드 실행, 상태 확인과 종료에는 [Linux·macOS용 스크립트](docs/operations.md#실행과-종료)를 사용하세요.

백그라운드 수동 실행은 `uv run --frozen --env-file .env yia start`, 조회·종료는 `.venv/bin/yia status`와 `.venv/bin/yia stop`을 사용합니다. systemd나 launchd에서는 `yia run` 한 개만 띄웁니다.

업데이트 후에는 `yia start`와 `yia run`이 시작할 때마다 `.env.example`과 로컬 설정을 점검합니다. 동기화 안내가 나오면 저장소 루트에서 `.venv/bin/yia sync-env`를 실행하세요. 기존 토큰과 기기별 값은 유지됩니다. [변경 사항 미리 보기와 기본값 적용](docs/operations.md#환경-설정-동기화)을 참고하세요.

## Telegram 명령

봇 DM에서 `/help`를 보내면 전체 명령이 나옵니다. 분야별 버튼을 누르면 같은 메시지에서 설명과 복사할 수 있는 예시를 볼 수 있습니다. `/help 예약`, `/help jobs`, `/help remind`처럼 분야나 명령어로 바로 찾을 수도 있습니다. 선택한 서버가 오프라인이어도 도움말은 열립니다.

그룹에서는 `/help@yia_linux_bot`, `/bind@yia_linux_bot notes-app`처럼 명령어 뒤에 실제 봇 이름을 붙입니다.

DM에서 `/host`와 `/status`로 현재 서버와 작업 경로를 확인하세요. 각 서버의 `YIA_WORKSPACE_DIR` 아래에서 다음처럼 요청할 수 있습니다. DM 작업에는 그룹이나 프로젝트 사전 등록이 필요 없습니다.

1. “여기 있는 폴더 목록 보여줘.”
2. “notes-app 로그인 코드를 찾아서 오류 원인을 설명해줘.”
3. “방금 확인한 문제를 고치고 테스트해줘.”

폴더와 할 일을 이미 안다면 `/work notes-app 로그인 오류 수정하고 테스트해줘` 한 번으로 요청합니다. 작업마다 시작 폴더와 요청을 확인하고 **폴더 내 작업**, **일반 CLI**, **거부** 중 하나를 누릅니다.

예를 들어 “notes-app에서 로그인 오류를 고치고 테스트한 뒤 PR을 올려줘”라고 요청하고 **일반 CLI**를 선택하면 해당 서버에서 Git과 GitHub CLI를 사용할 수 있습니다. 이 선택은 한 번만 적용됩니다. **같은 요청에서 푸시와 PR 생성 직전에 다시 묻지 않습니다.** [실행 권한과 주의점](docs/security.md#작업-승인)을 확인하세요.

| 분야 | 명령 예시 | 동작 |
|---|---|---|
| 대화 | `/start`, `/help` | 시작 안내, 전체 명령어와 사용 예시 |
| 대화 | `/status`, `/usage` | 모델과 컨텍스트 점유율, DM 작업 경로·승인 설정, 선택한 서버의 오늘과 이번 주 사용량 |
| 대화 | `/use codex`, `/use claude` | 같은 채팅에서 백엔드별 스레드 전환 |
| 대화 | `/model`, `/model gpt-6.3-astra high`, `/model sonnet`, `/model default` | [현재 모델과 목록 확인, 버튼 또는 명령으로 모델·추론 강도 선택, 기본값 복구](docs/operations.md#모델-선택) |
| 대화 | `/new`, `/undo`, `/compact` | 현재 스레드 보관 후 새 대화 시작, 이전 스레드 복구, 지원되는 백엔드에서 수동 압축 |
| 기억 | `/remember 차를 좋아해`, `/memory`, `/forget 1` | 선택한 서버의 공통 기억 추가·조회·삭제 |
| 서버 | `/hosts`, `/host`, `/host linux1` | 접속 상태 목록, 현재 서버 확인, DM 또는 토픽에서 사용할 서버 선택 |
| 서버 | `/wake`, `/wake linux1` | 현재 서버 또는 지정한 서버 깨우기. [WoL이 감지된 워커](docs/cluster.md#워커-깨우기)는 오프라인일 때 `/host linux1`로 선택해도 기동 시도 |
| 서버 | `/pair`, `/pair linux1`, `/unpair linux1` | 허브 소유자의 DM에서 5분간 유효한 일회용 등록 코드 발급 또는 워커 연결 종료 및 등록 해제 |
| 프로젝트 | `/projects`, `/bind notes-app`, `/unbind` | 프로젝트 목록 조회, 전용 토픽에서 프로젝트 연결·해제 |
| 프로젝트 | `/work "notes app" 테스트 추가해줘` | DM에서 선택한 서버의 작업 폴더 안에 있는 프로젝트에 한 번 작업 요청 |
| 예약 | `/remind 18:00 퇴근`, `/remind 2027-01-10T09:00 약속` | 다음 18시 또는 지정한 일시에 한 번 알림 |
| 예약 | `/job add morning "0 8 * * 1-5" --provider=codex 오늘의 뉴스 요약` | 평일 오전 8시 브리핑 |
| 예약 | `/job add walk "0 14 * * *" --reminder 산책` | 매일 오후 2시 고정 문구 |
| 예약 | `/jobs`, `/job pause morning`, `/job resume morning`, `/job rm morning` | 예약 목록·일시 정지·재개·삭제 |
| 중단 | `/stop` | 현재 대화의 작업 중단 |
| 중단 | `/panic` | 연결된 모든 서버에 중단 요청, 승인 폐기, 봇 재시작 전까지 프로젝트 작업 잠금 |

서버 선택은 재시작 후에도 유지됩니다. 예약 옵션 `--timezone=Asia/Seoul`, `--keep`은 본문 앞에 둡니다. `--keep`은 프롬프트 작업 전용 스레드를 유지합니다. 일반 프롬프트 작업은 실행마다 새 스레드를 만듭니다.

[설계 원본](설계.md) · [구조](docs/architecture.md) · [보안](docs/security.md) · [운영](docs/operations.md) · [수락 시나리오](docs/acceptance.md)
