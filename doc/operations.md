# 설치와 운영

## 공통 준비

릴리스의 `yia/` 설치 폴더에서 명령을 실행합니다. [소스 설치](release.md#소스-설치)에서는 저장소 루트를 사용합니다. 단독 실행, [자동 승계](cluster.md#자동-승계)와 고정 허브는 [설치와 설정 파일 준비](../README.md#1-설치와-설정-파일-준비)를 마친 뒤 `.env`를 채웁니다. 고정 워커는 봇 토큰을 비워 두고 [워커 등록](cluster.md#워커-등록)을 따르세요. 각 서버는 로컬 DB를 씁니다.

배포판은 Linux(glibc, x86_64 또는 ARM64)와 Apple Silicon Mac을 지원합니다. Mac에서는 Rosetta를 끈 터미널에서 설치하세요. 첫 설치에는 인터넷 연결과 `tar`가 필요합니다. 설치된 uv가 없으면 `curl`과 `sha256sum` 또는 `shasum`을 사용해 uv를 내려받고 검증합니다. 설치 후에는 가상환경과 서비스가 참조하는 설치 폴더의 위치를 유지하세요.

| 설정 | 의미 |
|---|---|
| `TELEGRAM_BOT_TOKEN` | BotFather에서 발급한 토큰. 자동 승계는 모든 기기에 같은 토큰을 넣습니다. 고정 워커에서는 비웁니다. |
| `TELEGRAM_ALLOWED_USER_IDS` | 쉼표로 구분한 [Telegram 사용자 숫자 ID](#telegram-사용자-id-확인). 이 앱은 하나의 소유자를 가정합니다. |
| `YIA_MODE` | `standalone`(기본), `auto`(자동 승계), `hub`, `worker` 중 하나 |
| `YIA_HOST_NAME`, `YIA_IDENTITY` | 고유한 서버명과 기억 소유자 이름. 서버명은 영문 소문자로 시작하는 1~32자의 소문자·숫자·밑줄·하이픈 조합입니다. |
| `YIA_HUB_ADDRESS`, `YIA_HUB_PORT` | 자동 승계의 기본 수신 주소는 `0.0.0.0`(UDP·TCP `9743`), 고정 허브는 `127.0.0.1`(TCP `9743`)입니다. 고정 워커는 비워 두면 등록 코드의 주소와 포트를 사용합니다. |
| `YIA_PEERS` | 자동 승계 전용. 비우면 같은 LAN에서 자동 발견합니다. 직접 연결 시 다른 모든 기기의 `IPv4[:포트]`를 쉼표로 구분합니다. |
| `YIA_WAKE_MACS` | 선택 사항. 깨우기 신호를 보내는 서버에서 ARP 조회가 제한될 때 상대의 유선 MAC을 지정합니다. [워커 깨우기](cluster.md#워커-깨우기)를 확인하세요. |
| `YIA_HUB_PUBLIC_ADDRESS` | 고정 허브 전용. 등록 코드에 넣을 허브 IP 또는 DNS 이름. 생략하면 수신 주소를 사용합니다. `0.0.0.0`이나 `::`에서 수신할 때는 필수입니다. |
| `YIA_PAIR_OWNER_ID` | 등록·해제 권한을 가진 허용 사용자의 숫자 ID. 허용 사용자가 한 명이면 자동 지정됩니다. |
| `YIA_PROVIDERS_FILE`, `YIA_PROJECTS_FILE` | 호스트별 백엔드와 프로젝트 TOML |
| `YIA_BASE_INSTRUCTIONS_FILE`, `YIA_PERSONA_FILE` | 기본 지시문과 개인 페르소나 |
| `YIA_WORKSPACE_DIR` | DM에서 탐색할 폴더. 비우면 `runtime/workspace`를 사용합니다. 절대 경로, `~`로 시작하는 경로, 저장소 루트 기준 상대 경로를 지원하며 폴더가 없으면 기동 시 생성합니다. 홈 전체와 그 상위 경로는 지정할 수 없습니다. |
| `YIA_YOLO` | 기본 `false`. `true`면 DM에서 폴더 내 작업을 선택한 뒤 도구별 승인을 생략합니다. 일반 CLI는 매번 별도 선택이 필요합니다. [작업 승인과 위험](security.md#작업-승인)을 확인하세요. |
| `YIA_WEB_SEARCH` | `live`(기본), `cached`, `indexed`, `disabled`. Claude는 활성과 비활성만 구분합니다. |
| `YIA_APPROVAL_TIMEOUT_SECONDS` | 일반 승인 대기 시간. 1~3,600초, 기본 600초 |
| `YIA_COMPACT_THRESHOLD` | Codex 자동 압축 임계값. 0 초과 1 이하, 기본 0.75(75%) |
| `YIA_TIMEZONE`, `YIA_JOB_GRACE_MINUTES` | 기본 Asia/Seoul, 보충 실행 유예 30분. 0이면 예약 시각이 속한 분에만 실행 |
| `YIA_GROUP_ID`, `YIA_GENERAL_TOPIC_ID` | 개인 슈퍼그룹의 음수 ID, General을 사용하면 1. 미사용 시 0. 고정 워커는 비워 두면 등록 당시 허브 설정 사용 |
| `YIA_NOTIFY_TARGET` | 알림을 받는 사용자 ID 또는 `그룹ID:토픽ID`. 비우면 고정 워커는 등록 당시 허브 설정을 사용하고, 다른 모드에서는 허용된 가장 작은 사용자 ID로 DM을 보냅니다. |
| `YIA_VERSION_DIR` | 기존 `linux`와 `mac` 두 호스트의 버전 파일 공유 경로. 허브·워커 구성에서는 비워 두세요. |
| `YIA_GITHUB_REPOSITORY`, `YIA_GITHUB_TOKEN` | `owner/repo` 및 필요 시 Actions·Contents·Issues 읽기 전용 토큰. 저장소를 비우면 GitHub 점검이 꺼집니다. |
| `DISABLE_AUTOUPDATER` | 1. 두 CLI 모두 SDK와 함께 고정한 번들을 사용합니다. |

Linux와 macOS 모두 `.env`에는 한 줄에 `KEY=value`를 왼쪽 끝부터 입력하세요. 공백만 있는 줄과 들여쓴 `#` 주석은 무시합니다. 시작 스크립트의 파일 로더는 따옴표와 줄 끝의 주석까지 값으로 읽습니다. 값에 따옴표를 씌우거나 `export`를 붙이지 말고, 주석은 별도 줄에 적으세요. 인증값을 명령 인수나 로그에 넣지 마세요.

### Telegram 사용자 ID 확인

1. 봇을 사용할 계정으로 [Telegram Desktop](https://desktop.telegram.org/)에 로그인하세요.
2. **설정 > 고급 > Telegram 데이터 내보내기**에서 계정 정보만 선택하고 JSON 형식으로 내보내세요.
3. 내보낸 `result.json`의 [`personal_information` 안에 있는 `user_id`](https://core.telegram.org/import-export#personalinformation)를 확인하세요. 이 숫자를 `.env`의 `TELEGRAM_ALLOWED_USER_IDS=` 뒤에 적으세요.

내보낸 파일에는 전화번호 등 개인정보가 포함되므로 저장소에 넣거나 공유하지 마세요.

### DM에서 소스 확인과 수정

각 서버에서 `YIA_WORKSPACE_DIR`을 소스가 있는 전용 폴더로 지정하세요. 예를 들어 `YIA_WORKSPACE_DIR=/home/yia/work`이면 `/work notes-app 테스트 추가해줘`의 작업 경로는 `/home/yia/work/notes-app`입니다. 작업 폴더 자체가 프로젝트라면 `/work . 테스트 추가해줘`를 사용합니다. 공백이 있는 폴더는 `/work "notes app" 테스트 추가해줘`처럼 씁니다. 실행 중인 YIA 저장소나 이를 포함하는 폴더에는 작업을 지시할 수 없습니다.

설정을 변경한 서버에서 봇을 재시작합니다. `/host`로 선택한 서버를 보고 `/status`로 경로, 승인 설정과 모델을 확인합니다. DM 작업마다 실행 모드를 선택합니다. 일반 CLI로 GitHub 작업을 하려면 선택한 서버의 봇 실행 계정에서 `git`과 `gh`를 설치하고 `gh auth status`로 로그인을 확인하세요. Git 원격 저장소에도 푸시 권한이 필요합니다. 일일 점검용 `YIA_GITHUB_TOKEN`은 CLI에 전달하지 않습니다.

DM에서는 “폴더 목록 보여줘”, “notes-app 로그인 처리 확인해줘”, “그 부분 수정해줘”처럼 이어서 요청할 수 있습니다. 모델이 수정 요청을 인식하지 못한다면 `/work`로 직접 지정하세요. 작업마다 별도 임시 스레드를 사용하며 기존 DM 대화는 계속 유지됩니다. 작업 경로가 달라진 일반 채팅은 다음 대화에서 기존 스레드를 보관하고 새 스레드를 시작합니다. 예약은 `runtime/jobs`, 그룹 프로젝트 토픽은 `projects.toml`의 경로를 사용합니다.

### 모델 선택

1. `/use codex` 또는 `/use claude`로 선택한 서버에서 활성화한 백엔드로 전환합니다.
2. `/model`로 현재 모델과 CLI가 제공하는 목록을 확인합니다. 조회와 선택은 모델에 프롬프트를 보내지 않습니다.
3. 모델 버튼을 누르거나 `/model gpt-6.3-astra high`, `/model sonnet high`처럼 입력합니다. 모델명과 추론 강도는 현재 계정의 목록에 있는 값으로 바꾸세요. Claude는 표시된 별칭과 전체 모델명을 모두 받습니다. 강도를 생략하면 해당 모델의 기본값을 사용합니다.
4. `/status`에서 선택을 확인합니다. `/model default`는 현재 백엔드의 선택을 지우고 서버 기본값을 복구합니다. 목록을 불러올 수 없어도 복구할 수 있습니다.

선택한 모델과 추론 강도는 다음 요청부터 대화와 프로젝트 작업에 적용됩니다. 같은 서버에서도 DM·토픽과 백엔드마다 따로 저장되며 재시작이나 `/new` 후에도 유지됩니다. 일회성 재시도는 재시도할 백엔드의 선택을 따릅니다. 예약 작업에는 영향을 주지 않습니다.

서버 기본값은 `config/providers.toml`의 백엔드별 `model`과 일반 대화용 `reasoning_effort`입니다. 파일을 변경하면 해당 서버에서 봇을 재시작하세요. 빈 모델명은 CLI 기본값을 사용합니다. 추론 강도를 생략한 경우 Codex는 `low`, Claude는 CLI 기본값입니다. `/status`에서 모델명을 확인할 수 없으면 `CLI 기본값 (미확인)`으로 표시합니다.

### 환경 설정 동기화

`yia start`와 `yia run`은 기동 전에 `.env`와 예시의 차이를 읽기 전용으로 점검합니다. 실제 실행에는 프로세스에 전달된 환경변수를 사용하므로 [시작 스크립트나 서비스](#실행과-종료)를 사용하세요. 수동 실행은 터미널, systemd는 서비스 로그, launchd는 `runtime/yia.log`에 설정 이름과 처리 방법이 표시됩니다. 선택 항목 누락이나 기본값 변경은 경고만 남깁니다. 필수 토큰·허용 사용자 ID가 없거나 실행 설정이 잘못되면 기동을 중단합니다.

설치 폴더에서 다음 명령을 사용합니다. 봇을 띄우거나 `--env-file`을 지정할 필요가 없습니다.

| 명령 | 동작 |
|---|---|
| `.venv/bin/yia sync-env --check` | 파일을 쓰지 않고 변경할 키 이름만 표시합니다. 종료 코드는 일치하면 0, 동기화 필요 시 1, 오류 시 2입니다. |
| `.venv/bin/yia sync-env` | `.env`가 없으면 생성하고, 있으면 누락된 항목과 설명을 추가합니다. 권한은 600으로 설정합니다. |
| `.venv/bin/yia sync-env --use-default YIA_HUB_PORT` | 지정한 일반 설정에만 최신 예시 기본값을 적용합니다. 여러 키는 옵션을 반복합니다. 토큰과 Telegram 설정은 초기화할 수 없습니다. |

직접 설정한 값은 빈 값까지 유지합니다. 예시에서 사라진 키와 직접 추가한 항목도 삭제하지 않습니다. 키 이름이 바뀔 때는 개발자가 `.env.example`에 `# @rename OLD_KEY NEW_KEY` 주석과 새 항목을 함께 추가하면 로컬 값이 새 이름으로 이전됩니다. 두 이름이 모두 있거나 중복 키가 있으면 파일을 변경하지 않습니다.

최초 동기화 시 `data/env-template.json`에 공개 예시의 키 이름과 기본값 해시를 저장합니다. 이후 기동부터 이전 예시와 비교해 변경된 기본값을 안내합니다. 로컬 값이나 토큰은 이 파일과 점검 출력에 포함하지 않습니다. 동기화한 설정은 다음 기동부터 반영됩니다.

`yia join`으로 등록된 고정 워커는 `.env`가 없으면 `sync-env`도 파일을 만들지 않습니다. 로컬에 지정한 서버명·허브 주소·포트와 Telegram 접근 설정이 우선하며, 비어 있거나 빠진 항목은 등록 당시 값을 사용합니다. 자동 승계 모드로 바꿀 때는 `.env`가 없다면 `cp -n .env.example .env`와 `chmod 600 .env`로 준비한 뒤 [자동 승계 설정](cluster.md#자동-승계)을 따르세요.

[설치 폴더를 옮길 때](#소스-설치에서-릴리스로-전환) 새로 생성된 `.env`가 기본 예시와 같고 `data/tls/worker.json`을 복원했다면 `yia sync-env`가 등록된 서버명, 허브 주소·포트와 Telegram 접근 설정을 먼저 확인합니다. 등록값이 잘못됐으면 `.env`와 기준 파일을 그대로 둡니다. 검증에 성공하면 `YIA_MODE=worker`를 적용하고 등록 정보에서 가져올 항목은 비워 둡니다. `--check`와 기동 시 점검은 변경할 키 이름만 표시합니다.

### 구독 로그인

각 기기에서 봇을 실행할 OS 계정으로 로그인하세요. `config/providers.toml`을 예시에서 복사하면 두 백엔드가 모두 켜져 있습니다. 사용할 백엔드에 맞춰 아래 값을 설정한 뒤 해당 로그인 명령만 실행하세요.

| 사용할 백엔드 | `[providers.codex]`의 `enabled` | `[providers.claude]`의 `enabled` | `[routing]`의 `default`, `chat`, `scheduled` |
|---|---|---|---|
| Codex | `true` | `false` | 모두 `"codex"` |
| Claude | `false` | `true` | 모두 `"claude"` |
| 둘 다 | `true` | `true` | 항목별로 `"codex"` 또는 `"claude"` 선택 |

등록한 프로젝트의 `provider`도 활성화한 백엔드로 지정하세요. 모델명을 비워 두면 각 CLI 기본값을 사용합니다. `plan_note`는 기록용입니다.

배포판에서는 `./login.sh codex`, `./login.sh codex --device-auth` 또는 `./login.sh claude`를 실행하세요. 아래는 번들 CLI에 직접 접근하거나 로그인 상태를 확인할 때 사용할 명령입니다.

#### Codex

브라우저가 있는 기기에서는 다음 명령으로 로그인하고 상태를 확인합니다.

```bash
.venv/lib/python3.12/site-packages/codex_cli_bin/bin/codex login
.venv/lib/python3.12/site-packages/codex_cli_bin/bin/codex login status
```

브라우저가 없는 서버에서는 계정의 기기 코드 로그인을 활성화한 뒤 다음 명령으로 다른 기기에서 인증하세요.

```bash
.venv/lib/python3.12/site-packages/codex_cli_bin/bin/codex login --device-auth
```

#### Claude

```bash
.venv/lib/python3.12/site-packages/claude_agent_sdk/_bundled/claude auth login
.venv/lib/python3.12/site-packages/claude_agent_sdk/_bundled/claude auth status --text
```

브라우저 인증은 CLI 안내에 따릅니다. 브라우저가 없는 서버에서는 전용 계정에서 `.venv/lib/python3.12/site-packages/claude_agent_sdk/_bundled/claude setup-token`을 실행하고 출력된 장기 토큰을 해당 계정의 보호된 실행 환경 `CLAUDE_CODE_OAUTH_TOKEN`으로만 전달할 수 있습니다. 토큰은 저장소에 두지 마세요.

### 설치 상태 점검

봇을 실행할 계정으로 설치 폴더에서 `.venv/bin/yia doctor`를 실행하세요. 소스 설치와 릴리스 설치에서 같은 명령을 사용합니다. 실행 중에도 점검할 수 있습니다. `.venv/bin/yia --help`에 `doctor`가 없는 구버전에서는 설치 폴더의 `README.md`를 따르세요. `sync-env --check`는 설정 동기화 여부만 확인합니다.

고정 워커는 [등록](cluster.md#워커-등록)을 마친 뒤 점검하세요. 기존 등록 정보를 복원하고 새 `.env`가 예시와 같다면 `doctor`는 동기화 후 적용될 워커 설정을 미리 점검합니다. 다른 문제가 없으면 종료 코드 1과 함께 동기화를 안내합니다. 봇 토큰은 비워 두고 `.venv/bin/yia sync-env`를 실행하세요.

| 점검 항목 | 확인할 내용 |
|---|---|
| 설정 | 설치 폴더의 `.env` 값을 현재 셸의 값보다 우선해 필수 항목, 차단된 API 인증 설정, 설정 파일과 예시 변경을 확인합니다. 토큰과 사용자 ID는 출력하지 않습니다. |
| 경로와 워커 등록 | 데이터·예약·작업 폴더의 접근 권한을 살핍니다. 아직 없는 폴더는 상위 폴더를 검사합니다. 고정 워커는 허브 인증서와 로컬 인증서·개인 키를 불러올 수 있는지 확인합니다. |
| 자동 시작 | YIA의 systemd 또는 LaunchAgent 설정 파일이 현재 설치 폴더를 가리키는지 확인합니다. 수동 실행만 할 때는 등록하지 않아도 됩니다. 실제 프로세스 상태는 [상태 확인 명령](#실행과-종료)으로 확인하세요. |
| 로그인 | 활성화한 백엔드의 번들 CLI로 구독 로그인 상태를 확인합니다. 로그인 전에는 `.venv/bin/yia doctor --skip-login`으로 나머지 항목을 점검할 수 있습니다. |

점검은 YIA 설정이나 DB를 변경하지 않으며 Telegram에 연결하거나 모델에 요청을 보내지 않습니다. 실제 연결은 기동 후 Telegram에서 `/status`, `/hosts`로 확인합니다.

| 종료 코드 | 다음 조치 |
|---|---|
| 0 | 요청한 점검을 통과했습니다. `--skip-login`을 썼다면 로그인 후 옵션 없이 다시 실행하세요. |
| 1 | 동기화가 필요하면 `.venv/bin/yia sync-env`를 실행합니다. 자동 시작 경고가 있으면 서비스의 `WorkingDirectory`와 현재 설치 폴더를 비교하세요. |
| 2 | 오류가 난 설정·경로·인증서·로그인을 확인하고 다시 점검하세요. 워커 이전 중 인증서 오류가 나면 기존 `data/tls/` 전체와 파일 권한을 확인하세요. |

### 실행과 종료

같은 설치 폴더에서는 한 번에 봇 한 개만 실행하세요. 처음 실행할 때와 매일 점검할 때 활성화된 백엔드마다 테스트 요청을 보내며 구독 사용량이 소모됩니다. 실행 전에 [계정과 데이터 보호 설정](security.md#계정과-데이터)을 확인하세요.

Linux에서 Claude로 **폴더 내 작업**이나 그룹 프로젝트의 명령을 실행하려면 [Bash 샌드박스에 필요한 패키지](https://code.claude.com/docs/en/sandbox-setup)인 `bubblewrap`과 `socat`을 준비하세요.

배포판은 두 운영체제에서 같은 명령을 사용합니다. 소스 설치는 기기에 맞는 하위 폴더를 사용하세요.

| 기기 | 기동 | 상태 확인 | 종료 |
|---|---|---|---|
| 배포판 공통 | `./start.sh` | `./status.sh` | `./stop.sh` |
| Linux 소스 | `./scripts/linux/start.sh` | `./scripts/linux/status.sh` | `./scripts/linux/stop.sh` |
| Mac 소스 | `./scripts/macos/start.sh` | `./scripts/macos/status.sh` | `./scripts/macos/stop.sh` |

현재 설치 폴더에 연결된 [systemd 서비스](#linux)나 [LaunchAgent](#macos)가 있으면 해당 서비스를 제어합니다. Linux 시스템 서비스의 기동·종료에는 `sudo`가 필요할 수 있습니다. 서비스가 없으면 `.venv/bin/yia`로 백그라운드에서 실행합니다. 기동 시 `.env`를 읽으며, 등록된 워커는 이 파일 없이도 실행할 수 있습니다. 종료해도 다음 부팅이나 로그인 시 자동 실행 설정은 유지됩니다.

`status.sh`는 이 기기의 실행 상태와 실행 중인 PID를 표시합니다. 실행 중이면 종료 코드가 0입니다. Telegram 연결과 마스터·슬레이브 역할은 `/hosts`에서 확인하세요. `.env`나 설정 파일을 바꿨다면 종료 후 다시 기동해야 적용됩니다.

소스 설치에서 직접 제어할 때는 다음 명령을 사용하세요.

| 작업 | 저장소 루트에서 실행할 명령 |
|---|---|
| 터미널에서 실행 | `uv run --frozen --env-file .env yia run` (종료는 `Ctrl+C`) |
| 백그라운드에서 실행 | `uv run --frozen --env-file .env yia start` |
| 실행 상태 확인 | `.venv/bin/yia status` |
| 수동 실행한 봇 종료 | `.venv/bin/yia stop` |

### 로그 확인

| 실행 방식 | 최근 로그 확인 |
|---|---|
| 수동 백그라운드 실행 또는 macOS LaunchAgent | `tail -n 50 runtime/yia.log` |
| Linux 릴리스 사용자 서비스 | `journalctl --user -u yia -n 50` |
| Linux 소스 시스템 서비스 | `journalctl -u yia -n 50` |
| 터미널에서 `yia run` 실행 | 실행한 터미널에서 확인 |

[Linux의 systemd](#linux)나 [macOS의 launchd](#macos)로 전환할 때는 수동 실행한 봇을 먼저 종료하세요. 운영 로그에는 스레드 ID 등 식별 정보가 포함될 수 있으므로 그대로 공유하지 마세요.

### Telegram 연결

1. DM에서 `/hosts`로 접속 상태를 확인하고 `/host mac`처럼 서버를 선택한 다음 `/status`로 확인합니다. 같은 토큰으로 여러 프로세스가 Telegram을 폴링하지 않도록 합니다.
2. 그룹에서 토픽별 서버 선택이나 프로젝트 연결을 사용하려면 개인 슈퍼그룹에서 토픽을 활성화합니다. 일반 메시지까지 받아야 한다면 BotFather에서 [그룹 개인정보 보호 모드](https://core.telegram.org/bots/features#privacy-mode)를 끄고 봇을 그룹에 다시 추가하세요. `YIA_GROUP_ID`에 슈퍼그룹의 음수 ID를 넣고 General 토픽도 사용하려면 `YIA_GENERAL_TOPIC_ID=1`을 설정합니다. 자동 승계는 모든 서버의 값을 맞추세요. 고정 워커는 두 값을 비워 두면 [등록 시 허브 설정을 받습니다](cluster.md#워커-등록).
3. 작업할 토픽에서 `/host@봇이름 mac`처럼 서버를 선택합니다. 알림 전용 토픽은 제외합니다. 프로젝트 연결은 서버가 각각 보관하므로 서버 전환 후 `/status@봇이름`을 확인하세요.
4. 테스트 가능한 별도 Git 저장소를 `config/projects.toml`에 절대 경로로 등록하고 재시작합니다. 토픽에서 `/bind@봇이름 프로젝트명`을 보냅니다. 처음에는 실서비스 키가 없는 폐기 가능한 저장소를 사용합니다.
5. [예약](commands.md#알림과-브리핑-예약)은 한 호스트에만 등록합니다. `YIA_NOTIFY_TARGET`을 바꿔도 기존 예약의 수신처는 그대로입니다. `/jobs`에는 수신처가 표시되지 않습니다. 새 수신처로 보내려면 기존 예약을 삭제하고 다시 만드세요.

## Linux

릴리스 설치 후 자동 시작을 원하면 봇을 실행할 계정으로 `./install.sh --service`를 실행하세요. systemd 사용자 서비스 `yia.service`를 등록하고 활성화합니다. 현재 세션에서는 `./start.sh`로 기동합니다. 자동 시작 해제는 `systemctl --user disable --now yia.service`를 사용합니다. 로그인 없이 부팅 직후부터 사용하려면 관리자가 해당 계정의 linger 설정을 확인해야 합니다.

### 소스 설치용 시스템 서비스

사용자 서비스와 중복 등록하지 마세요.

전용 계정 `yia`에 유효한 홈 디렉터리를 마련합니다. `/opt/yia` 아래 설치하고 전용 계정에서 설정·로그인·가상환경을 준비합니다. 서비스 계정이 `.venv`가 가리키는 Python에도 접근 가능해야 합니다. 아래의 `yia.backends.probe`는 번들 Codex의 샌드박스만 검사합니다. Claude의 명령 실행은 [별도 테스트 저장소에서 확인](acceptance.md#p1부터-p5)하세요.

```bash
cd /opt/yia
uv sync --locked --no-dev --python 3.12
.venv/bin/python -m yia.backends.probe
sudo install -m 0644 deploy/systemd/yia.service /etc/systemd/system/yia.service
sudo systemctl daemon-reload
sudo systemctl enable --now yia
systemctl status yia
journalctl -u yia -n 50
```

호스트 부팅 후 `systemctl is-active yia`와 Telegram `/status`를 확인합니다. `yia run`의 종료 코드 2는 설정·토큰·인증서 오류, 3은 로컬 중복 실행 또는 단독 실행·고정 허브의 Telegram 폴링 충돌입니다. systemd는 두 코드에서 반복 재시작하지 않습니다. 원인을 해결한 뒤 수동으로 재시작합니다. [자동 승계](cluster.md#승계-범위와-장애-대응)는 폴링 충돌 시 다른 마스터를 기다립니다.

## macOS

릴리스 설치 후 `./install.sh --service`를 실행하면 현재 계정의 `~/Library/LaunchAgents/com.movingwoo.yia.plist`에 설치 폴더의 절대 경로가 등록됩니다. 현재 세션에서는 `./start.sh`로 기동하고 다음 로그인부터 자동으로 실행합니다. 자동 시작을 해제하려면 `./stop.sh` 실행 후 이 설치본의 plist를 LaunchAgents 밖으로 옮기세요.

### 소스 설치용 LaunchAgent

실행할 사용자로 로그인한 뒤 저장소 루트에서 plist의 경로를 실제 절대 경로로 바꿔 설치합니다. 아래 명령은 동일한 Label의 기존 설치본을 갱신합니다.

```bash
mkdir -p "$HOME/Library/LaunchAgents" runtime
plist="$HOME/Library/LaunchAgents/com.movingwoo.yia.plist"
.venv/bin/python - "$plist" <<'PY'
import pathlib, plistlib, sys
root = pathlib.Path.cwd()
src = root / "deploy/launchd/com.movingwoo.yia.plist"
data = plistlib.loads(src.read_bytes())
data["WorkingDirectory"] = str(root)
data["ProgramArguments"] = [str(root / "deploy/launchd/run-with-env.sh")]
for key in ("StandardOutPath", "StandardErrorPath"):
    data[key] = str(root / "runtime/yia.log")
pathlib.Path(sys.argv[1]).write_bytes(plistlib.dumps(data))
PY
plutil -lint "$plist"
launchctl bootstrap "gui/$(id -u)" "$plist"
launchctl print "gui/$(id -u)/com.movingwoo.yia"
```

갱신 설치 전에는 `launchctl bootout "gui/$(id -u)/com.movingwoo.yia"`로 기존 서비스를 내립니다. 래퍼가 종료 코드 2와 3을 성공으로 변환합니다. 로그인 전과 잠자기 중에는 동작하지 않습니다. 무인 브리핑은 Linux에 등록합니다.

## 관측과 업데이트

### 릴리스 설치본

**처음 설치할 때**는 압축파일 하나와 같은 릴리스의 `SHA256SUMS`를 받은 폴더에서 체크섬을 계산하세요.

- Linux에서는 `sha256sum yia-v*-linux.tar.gz`를 실행합니다.
- Mac에서는 `shasum -a 256 yia-v*-macos.tar.gz`를 실행합니다.

출력값이 `SHA256SUMS`의 같은 파일명 옆에 있는 값과 일치할 때만 [압축을 풀고 설치](../README.md#1-설치와-설정-파일-준비)하세요.

**이미 설치했다면** [데이터를 백업](#db-백업)한 뒤 설치 폴더에서 `./update.sh`를 실행하세요. 공개 저장소에 더 새 정식 릴리스가 있을 때만 설치합니다. Git이나 GitHub 로그인이 필요 없습니다. 새 버전이 있는지만 확인하려면 `./update.sh --check`를 사용하세요. 이 확인 단계는 선택 사항입니다.

- 스크립트가 [GitHub가 제공하는 릴리스 파일의 SHA-256](https://docs.github.com/en/rest/releases/assets#get-a-release-asset)을 검증하고 새 버전을 `app/` 아래 별도 폴더에 설치합니다. 기존 `.env` 값과 `config/`, `data/`, 작업 폴더를 유지합니다. `config/`에는 없는 파일만 추가합니다. 새 버전의 예시와 기본 지시문은 `current/config/`에서 확인하세요.
- 설치가 끝나면 실행 중인 봇을 중지하고 `current`를 새 버전으로 바꿉니다. `.env`에 누락된 항목을 추가하고 실행 중이던 봇만 재시작합니다. 기동 확인은 로컬 프로세스 기준입니다. Telegram에서 `/status`, `/hosts`도 확인하세요.
- 설정 동기화나 재기동에 실패하면 이전 버전과 변경 전 `.env`, `data/env-template.json`으로 복귀를 시도합니다. 이전 버전 폴더는 `app/`에 남습니다. **DB와 작업 파일은 자동 복구 대상에 포함되지 않습니다.**
- 여러 기기를 운영하면 한 대씩 업데이트하고 연결 상태를 확인하세요. [자동 승계 프로토콜이 바뀌는 경우](cluster.md#기기별-설정)처럼 버전 호환성이 깨질 때는 전체 기기를 먼저 중지하고 같은 버전으로 맞춘 뒤 기동하세요.

업데이트 후 봇이 응답하지 않으면 `readlink current`로 적용된 버전을 확인하세요. `./status.sh`로 실행 상태를 살피고 [설치 진단](#설치-상태-점검)과 [로그](#로그-확인)에서 오류를 찾으세요. 구버전이 새 DB 스키마를 열지 못한다면 봇을 중지하고 현재 DB와 관련 파일을 따로 보존하세요. 백업 시점 이후의 변경 내용이 사라질 수 있으므로 복구 범위를 확인한 뒤 해당 버전과 호환되는 백업을 사용하세요.

### 소스 설치에서 릴리스로 전환

예를 들어 개발 저장소는 `~/workspace/yia`, 운영 설치본은 `~/apps/yia`에 둡니다. 압축을 풀면 `yia/` 폴더가 생기므로 기존 저장소와 겹치지 않는 위치를 선택하세요.

1. 기존 봇과 같은 OS 계정으로 [릴리스 파일을 검증](#릴리스-설치본)하고 새 위치에서 `./install.sh`를 실행합니다. 아직 봇은 시작하지 마세요.
2. [기존 봇을 중지](#실행과-종료)하고 자동 시작을 해제한 뒤 [운영 데이터를 백업](#db-백업)하세요. 같은 토큰으로 두 설치본을 동시에 실행하면 Telegram 수신이 충돌할 수 있습니다. Linux 소스용 시스템 서비스는 `sudo systemctl disable --now yia.service`로 해제합니다. Mac은 [기존 LaunchAgent를 내리고 plist도 옮기세요](#macos).
3. 기존 `.env`가 있으면 새 설치본으로 복사합니다. `config/`의 개인 설정과 `data/`의 내용을 각각 새 설치본의 같은 폴더에 복사하세요. DB와 `data/tls/`의 파일 권한을 유지합니다. `runtime/workspace/`에 둔 작업 파일은 별도로 옮기고 가상환경과 PID 파일은 복사하지 마세요.
4. 새 설치 폴더에서 `./install.sh`를 다시 실행합니다. **기존에 `.env` 없이 등록한 고정 워커**라면 이때까지 새 `.env`에 주석도 추가하지 마세요. 파일 전체가 예시와 같아야 [워커 등록 설정을 자동 복구](#환경-설정-동기화)합니다. 이미 수정했거나 `v0.1.0` 배포판으로 옮겼다면 [워커 설정](cluster.md#워커-등록)에 따라 `YIA_MODE=worker`와 기존 서버명을 직접 지정하고 봇 토큰·허브 주소·포트와 Telegram 접근 설정을 비우세요. 등록 정보와 인증서가 유효하면 다시 등록할 필요가 없습니다.
5. `YIA_WORKSPACE_DIR`와 `config/projects.toml`의 경로를 확인하세요. DM 작업 폴더의 실제 절대 경로가 바뀌면 기존 스레드를 보관하고 새 대화를 시작합니다. 이전 경로의 스레드는 새 경로에서 `/undo`로 복구할 수 없습니다.
6. [설치 상태 점검](#설치-상태-점검) 후 자동 시작을 원하면 `./install.sh --service`를 실행합니다. `./start.sh`로 시작하고 Telegram에서 `/status`, `/hosts`, `/jobs`를 확인하세요.

기존 저장소를 DM 작업 대상으로 쓰려면 먼저 백업과 새 설치본의 동작을 확인하세요. 남은 운영용 `.env`, 개인 설정, `data/`, `runtime/`과 백업은 작업 폴더 밖에 안전하게 보관하세요. DM 탐색 도구는 현재 실행 중인 설치본의 설정과 데이터 폴더를 보호합니다. 이전 설치본에 남은 개인 설정이나 워커 등록 파일은 검색에 포함될 수 있습니다.

### 점검과 백업

업데이트나 설치 폴더 이전을 준비한다면 [DB 백업](#db-백업)부터 진행하세요.

#### 서버별 일일 점검

- 기동·매일 점검에서 두 SDK와 번들 CLI 버전을 확인합니다. 카나리는 새 스레드에서 인증·모델·응답 형식·입력량과 정책을 점검합니다. 120초 제한, 최초 카나리 입력량 대비 ±30% 변동, 최근 하루 오류율 20% 이상 또는 이전 7일 대비 캐시 적중률 30%p 이상 하락, 한도 초과 3회 이상을 살핍니다. 비율 기준은 중단을 제외한 5턴 이상에서 적용합니다.
- 모델 목록 조회 중 구독 인증이나 한도 문제로 백엔드를 쓸 수 없으면 그날의 카나리를 생략합니다. 해당 서버에서 쓰지 않는 백엔드는 `config/providers.toml`에서 `enabled = false`로 바꾸고 라우팅 설정을 확인하세요. 구독 로그인 실패와 사용 한도 초과는 따로 표시합니다.
- GitHub 조회는 `YIA_GITHUB_REPOSITORY`에 저장소를 지정한 서버만 실행합니다. 비공개 저장소의 HTTP 404는 이름이 틀리거나 토큰이 없거나 권한이 부족할 때도 나타납니다. 조회 실패만으로 Nightly 결과를 판단할 수 없습니다. 여러 서버에서 중복 점검할 필요가 없다면 한 곳만 설정하세요.
- 모델 목록·카나리 호출과 GitHub 조회의 같은 오류는 서버별로 처음 한 번 알립니다. 원인이 바뀌거나 정상 확인 후 재발하면 다시 알리고, 계속되는 오류는 주간 요약에 넣습니다.
- 공유 디렉터리의 `linux.json`과 `mac.json`은 버전과 UTC 관측 시각만 포함합니다. 두 계정의 파일 접근 권한을 확인하세요. 상대 기록이 48시간 넘게 갱신되지 않거나 앱 버전이 다르면 알립니다. 릴리스마다 패키지 버전도 갱신하세요.
- 각 서버는 일일 점검에서 로그인한 백엔드의 모델 목록을 직전 성공 기록과 비교합니다. 모델 추가·제외, 별칭, 기본 모델, 추론 강도 변경을 Telegram으로 알립니다. 첫 조회는 비교 기준만 저장합니다. 빈 응답이나 조회 실패 시 기존 기록과 선택을 유지합니다. 선택한 모델이나 강도가 사라지면 `/model`에서 다시 선택하거나 `/model default`로 복구하세요.

#### GitHub Nightly와 Dependabot

- GitHub Nightly는 매일 한국 시각 03시 27분에 최신 SDK 호환성, 번들 모델 목록과 정책 문서를 확인하도록 예약돼 있습니다. 빈 임시 홈에서 로그인과 프롬프트 없이 수집하므로 서버별 계정에 표시되는 모델과 다를 수 있습니다. 최초 실행과 캐시 만료 후에는 새 비교 기준을 저장합니다.
- 기본 브랜치에서 점검 작업이 실패하거나 번들 모델 목록·설정이 바뀌면 `yia-nightly` 이슈를 만듭니다.
- 문서에서는 과금·구독·인증·사용 한도와 관련해 요금이나 이용 조건이 달라졌다는 표현을 찾습니다. 프로모션, 도움말 링크, 기존 조건에 영향이 없다는 안내만 바뀌면 실행 로그에 문서 이름만 남깁니다. 요금표 숫자 변경과 지원 중단 안내는 별도로 확인합니다.
- Claude Code 변경 기록과 Codex 최신 정식 릴리스에서는 새로 추가된 호환성 변경·지원 중단 안내만 알립니다.
- 문서 조회 실패는 출처별로 기록합니다. 처음에는 실행 로그에만 남기고 2회 연속 실패하면 복구 전까지 한 번만 알립니다. 다음 조회에 성공하면 마지막 성공 기록과 비교합니다. 실행 링크를 제외한 보고 내용이 같은 봇 이슈가 열려 있으면 새로 만들지 않습니다.
- 호스트는 최근 Nightly 성공이 48시간 넘게 없거나 새 이슈·릴리스가 나타나면 알립니다. 성공 기록이 한 건도 없다면 빈 목록을 처음 확인한 시점부터 48시간을 잽니다.
- 같은 시각에 [Dependabot](https://docs.github.com/en/code-security/reference/supply-chain-security/dependabot-options-reference#schedule-)이 `openai-codex`와 `claude-agent-sdk`의 버전 업데이트를 확인합니다. 새 버전은 한 PR로 묶습니다. Nightly 수동 실행과 별개로 동작합니다. PR에서 `pyproject.toml`, `uv.lock`과 Linux·macOS CI 결과를 검토하고 병합하세요. 서버 반영은 설치 방식에 맞는 업데이트 절차를 따릅니다.
- Dependabot PR을 병합한 뒤 `main`의 해당 커밋에서 CI가 통과하면 [Resolve model issues](../.github/workflows/resolve-model-issues.yml)가 열린 모델 변경 이슈를 확인합니다. PR에서 관련 SDK를 하나 이상 업데이트해야 합니다. 모델이 바뀐 SDK가 모두 감지 버전 이상이고 번들에서 모델 추가·제외와 설정 변경이 모두 확인되면 이슈를 자동으로 닫습니다. 서버 설치나 배포는 별도입니다.
- 문서 경고나 점검 실패가 섞인 이슈, 본문을 수정한 이슈, 자동 종료 도입 전 이슈는 직접 확인하세요. CI가 끝나기 전에 `main`에 새 커밋이 들어온 경우에도 자동 종료를 건너뜁니다.

#### DB 백업

업데이트 전 [로그](#로그-확인)와 `/usage`를 확인하세요. 아래 명령은 기존 DB를 읽기 전용으로 열고 SQLite 백업 API로 `data/`에 사본을 만든 뒤 무결성을 간단히 검사합니다. 실행 중인 DB 파일만 복사하면 WAL에 남은 최근 데이터가 누락될 수 있습니다.

```bash
.venv/bin/python - <<'PY'
from datetime import UTC, datetime
import os
import sqlite3
os.umask(0o077)
stamp = datetime.now(UTC).strftime("%Y%m%dT%H%M%S%fZ")
backup = f"data/yia-{stamp}.db"
with sqlite3.connect("file:data/yia.db?mode=ro", uri=True) as src, sqlite3.connect(backup) as dst:
    src.backup(dst)
    if dst.execute("PRAGMA quick_check").fetchall() != [("ok",)]:
        raise SystemExit("DB 백업 검사 실패")
print(backup)
PY
```

검사를 통과해 경로가 출력된 DB 사본과 `.env`(있는 경우), `config/`, 사용 중인 `data/tls/` 전체를 설치 폴더 밖의 안전한 위치에 보관하세요. 워커 등록 정보와 개인 키는 같은 기기의 백업으로 함께 관리하세요. 작업 파일은 별도로 백업하세요.

### 소스 설치본 업데이트

Git으로 설치했다면 [백업](#db-백업) 후 저장소 루트에서 아래 명령을 실행하세요. `TAG`는 적용할 정식 릴리스 태그로 바꾸세요. [실행 방식에 맞는 명령](#실행과-종료)으로 봇을 먼저 중지하고 작업 중인 변경 사항을 보존하세요.

```bash
TAG=vX.Y.Z
git fetch origin --tags
git switch --detach "refs/tags/$TAG"
uv sync --locked --no-dev --python 3.12
.venv/bin/yia sync-env
```

[기존 방식으로 봇을 시작](#실행과-종료)하고 Telegram에서 `/status`를 확인하세요. Linux 시스템 서비스 로그는 `journalctl -u yia -n 50`으로 확인할 수 있습니다. 업데이트에 실패하면 봇을 중지한 뒤 직전 태그와 잠금 파일로 돌아갑니다. 스키마가 바뀌었다면 현 DB도 따로 보존하고 백업 복구에 따른 데이터 손실 범위를 검토한 뒤 호환되는 백업으로 복구합니다.
