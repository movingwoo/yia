# YIA

**야!!!**

Codex 또는 Claude로 서버를 컨트롤하는 Telegram 개인 비서입니다.

[설치](#1-설치와-설정-파일-준비) · [Telegram 명령어](doc/commands.md) · [여러 기기 연결](doc/cluster.md) · [보안과 비용](doc/security.md) · [전체 문서](doc/README.md)

| 봇에게 보내는 메시지 예시 | 동작 예시 |
|---|---|
| `notes-app에서 로그인 처리하는 코드 찾아줘` | 선택한 기기의 작업 폴더에서 소스를 읽고 설명합니다. |
| `/work notes-app 로그인 테스트 추가해줘` | 작업 폴더와 요청을 보여 주고 실행 모드를 묻습니다. |
| `/remind 18:00 장보기` | 다음 18시에 모델 호출 없이 한 번 알림을 보냅니다. |
| `/job add morning "0 8 * * 1-5" 오늘의 뉴스 요약` | 평일 오전 8시에 모델이 작성한 요약을 보냅니다. |

기기 한 대로 시작할 수 있습니다. 여러 대를 연결하면 `/host`로 대화마다 작업할 기기를 고르거나 [자동 승계](doc/cluster.md#자동-승계)를 설정할 수 있습니다. 파일, 대화 기록, 예약은 각 기기에 남습니다.

> [!IMPORTANT]
> **봇 전용 OS 계정을 쓰고 Telegram 허용 목록에는 본인만 등록하세요.** 허용 목록에 있는 누구나 개인 채팅에서 **일반 CLI**를 선택할 수 있습니다. 이 모드에서는 봇 계정의 다른 폴더와 인증 정보에 접근하고, 추가 승인 없이 외부 통신과 Git 푸시까지 할 수 있습니다. [작업별 권한과 주의 사항](doc/security.md#작업-승인)을 먼저 확인하세요.

## 1. 설치와 설정 파일 준비

[최신 릴리스](https://github.com/movingwoo/yia/releases/latest)의 **Assets**에서 기기에 맞는 압축파일을 받으세요. 릴리스가 아직 없거나 직접 개발한다면 [소스 설치 안내](doc/release.md#소스-설치)를 따르세요.

첫 설치에는 인터넷 연결, `curl`, `tar`, `sha256sum` 또는 `shasum`이 필요합니다. Git이나 GitHub 로그인은 필요 없습니다. [SHA-256 확인 방법](doc/operations.md#릴리스-설치본)을 참고하세요.

봇을 실행할 사용자 계정으로 설치할 위치에서 압축을 푸세요. 파일명의 버전은 받은 파일에 맞추세요. 이미 `yia/` 폴더가 있다면 [업데이트](#업데이트)를 먼저 확인하세요.

| 지원 환경 | 압축 풀기 |
|---|---|
| Linux · glibc · x86_64 또는 ARM64 | `tar -xzf yia-v0.1.0-linux.tar.gz` |
| macOS · Apple Silicon (arm64) | `tar -xzf yia-v0.1.0-macos.tar.gz` |

Intel Mac은 지원하지 않습니다. Apple Silicon에서는 Rosetta를 사용하지 않는 터미널에서 설치하세요.

```bash
cd yia
./install.sh
```

설치 스크립트가 uv, Python 3.12와 의존성을 준비하고 `.env`와 `config/`를 생성합니다. 설치 후에는 폴더를 옮기지 마세요. 이후 명령은 모두 이 폴더에서 실행합니다.

## 2. Telegram 봇 만들기

Telegram에서 [@BotFather](https://t.me/BotFather)에게 `/newbot`을 보내 봇을 만드세요. 설치 폴더의 `.env`를 열고 다음 항목을 설정하세요.

| 항목 | 입력할 값 |
|---|---|
| `TELEGRAM_BOT_TOKEN` | BotFather가 발급한 봇 토큰. 토큰과 `.env`는 공유하지 마세요. |
| `TELEGRAM_ALLOWED_USER_IDS` | [본인 Telegram 계정의 숫자 ID](doc/operations.md#telegram-사용자-id-확인) |
| `YIA_HOST_NAME` | `linux` 또는 `mac`처럼 봇에 표시할 기기 이름 |
| `YIA_WORKSPACE_DIR` | 코드 작업용 상위 폴더. 비우면 `runtime/workspace`를 사용합니다. |

한 대에서는 `YIA_MODE=standalone`을 유지하세요. 예를 들어 `YIA_WORKSPACE_DIR=/home/yia/work`이면 `/work notes-app 테스트 추가해줘`의 대상은 `/home/yia/work/notes-app`입니다. [작업 폴더 설정](doc/operations.md#dm에서-소스-확인과-수정)

## 3. 구독 계정으로 로그인

`config/providers.toml`에서 사용할 서비스만 켜고 해당 계정으로 로그인하세요. 기본 설정은 둘 다 활성화하고 Codex로 대화를 시작합니다.

| 사용할 서비스 | 설정 | 로그인 명령 |
|---|---|---|
| Codex만 | `[providers.claude]`의 `enabled = false` | `./login.sh codex` |
| Claude만 | `[providers.codex]`의 `enabled = false`, `[routing]`의 `default`, `chat`, `scheduled`를 모두 `"claude"`로 변경 | `./login.sh claude` |
| 둘 다 | 기본값 유지 | 위 두 명령을 각각 실행 |

브라우저가 없는 서버에서는 Codex 로그인에 `./login.sh codex --device-auth`를 사용하세요. [구독 로그인 상세 안내](doc/operations.md#구독-로그인)

`OPENAI_API_KEY`, `CODEX_API_KEY`, `ANTHROPIC_API_KEY` 등 [차단 대상 환경변수](doc/security.md#계정과-데이터)가 있으면 시작할 수 없습니다. 첫 실행과 일일 점검 때도 구독 사용량이 소모됩니다.

## 4. 실행하고 첫 답변 확인하기

```bash
./start.sh
./status.sh
```

`running pid=…` 또는 `active (running)`이 표시되면 만든 봇과의 **개인 채팅**에 `/start`, `/status`를 차례로 보내세요. 서버와 작업 경로를 확인한 뒤 “안녕, 한 문장으로 자기소개해 줘.”라고 요청해 보세요.

- `/help`로 명령어 전체를 보고 `/model`로 모델을 고릅니다. 두 서비스를 모두 켰다면 `/use claude`, `/use codex`로 전환합니다.
- `/new`로 새 대화를 시작하고 `/undo`로 이전 대화를 복구합니다. `/clean`은 30일 이상 된 [YIA 보관 기록](doc/commands.md#보관-기록-정리)을 확인 후 삭제합니다. Telegram 메시지와 CLI 대화 파일은 유지됩니다.
- 수정 요청마다 **폴더 내 작업**, **일반 CLI**, **거부** 중 하나를 선택합니다. `/stop`은 현재 작업을 중단하고 `/panic`은 연결된 서버에 중단을 요청해 재시작 전까지 코드 작업을 잠급니다.
- 봇을 종료하려면 터미널에서 `./stop.sh`를 실행하세요. 로그인 시 자동 시작하려면 봇을 먼저 종료한 뒤 `./install.sh --service`, `./start.sh`를 순서대로 실행하세요. [실행과 종료](doc/operations.md#실행과-종료)

## 업데이트

릴리스 설치본은 `./update.sh --check`로 새 버전을 확인할 수 있습니다. [데이터 백업](doc/operations.md#점검과-백업) 후 `./update.sh`를 실행하세요. 일일 점검용 GitHub 토큰이나 저장소 설정은 필요 없습니다.

최신 정식 릴리스의 SHA-256을 확인한 뒤 별도 폴더에 설치합니다. 기존 `.env` 값, `config/`, `data/`와 작업 폴더를 유지하고 실행 중이던 봇만 재시작합니다. [업데이트와 복구](doc/operations.md#관측과-업데이트) · [소스 설치본 업데이트](doc/operations.md#소스-설치본-업데이트)

## 라이선스

[MIT License](LICENSE) · Copyright (c) 2026 movingwoo
