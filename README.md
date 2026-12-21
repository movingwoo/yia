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

여러 서버를 연결하면 `/host`로 대화마다 작업할 기기를 고르거나 [자동 승계](doc/cluster.md#자동-승계)를 설정할 수 있습니다. 파일, 대화 기록, 예약은 각 기기에 저장됩니다.

> [!IMPORTANT]
> **반드시 봇 전용 OS 계정을 쓰고 Telegram 허용 목록에는 본인만 등록하세요.**  
> **일반 CLI** 모드에서는 봇 계정의 다른 폴더와 인증 정보에 접근하여 추가 승인 없이 외부 통신이 가능합니다.  
> [작업별 권한과 주의 사항](doc/security.md#작업-승인)을 확인하세요.

## 1. 설치와 설정 파일 준비

이미 소스에서 봇을 실행 중이라면 [릴리스로 전환하는 절차](doc/operations.md#소스-설치에서-릴리스로-전환)를 따르세요. 개발 환경은 [소스 설치 안내](doc/release.md#소스-설치)를 참고하세요.

처음 설치한다면 [최신 릴리스](https://github.com/movingwoo/yia/releases/latest)에서 아래 파일 중 하나와 `SHA256SUMS`를 받으세요. `X.Y.Z`는 릴리스 버전입니다.

| 지원 환경 | 받을 파일 |
|---|---|
| Linux · glibc · x86_64 또는 ARM64 | `yia-vX.Y.Z-linux.tar.gz` |
| macOS · Apple Silicon (arm64) | `yia-vX.Y.Z-macos.tar.gz` |

두 파일을 개발 작업 폴더 밖의 빈 폴더에 넣고 [체크섬을 확인](doc/operations.md#릴리스-설치본)하세요. 봇을 실행할 계정으로 그 폴더에서 다음 명령을 실행합니다.

```bash
tar -xzf yia-v*-*.tar.gz
cd yia
./install.sh
```

설치 스크립트가 uv, Python 3.12와 의존성을 준비하고 `.env`와 `config/`를 생성합니다. 이후 명령은 이 `yia/` 폴더에서 실행하세요.

## 2. Telegram 봇 만들기

Telegram에서 [@BotFather](https://t.me/BotFather)에게 `/newbot`을 보내 봇을 만들고 설치 폴더의 `.env`에 다음 항목을 설정합니다.

| 항목 | 입력할 값 |
|---|---|
| `TELEGRAM_BOT_TOKEN` | 발급된 봇 토큰 |
| `TELEGRAM_ALLOWED_USER_IDS` | [본인 Telegram 계정 숫자 ID](doc/operations.md#telegram-사용자-id-확인) |
| `YIA_HOST_NAME` | 봇에 표시할 서버 이름 |
| `YIA_WORKSPACE_DIR` | 코드 작업용 상위 폴더의 절대 경로 또는 `~/workspace`. 비우면 `runtime/workspace` 사용 |

## 3. 구독 계정으로 로그인

`config/providers.toml`에서 사용할 서비스를 선택하고 해당 구독 계정으로 로그인합니다. 처음에는 두 서비스가 모두 켜져 있고 기본값은 Codex입니다.

| 사용할 서비스 | 설정 | 로그인 명령 |
|---|---|---|
| Codex만 | `[providers.claude]`의 `enabled = false` | `./login.sh codex` |
| Claude만 | `[providers.codex]`의 `enabled = false`, `[routing]`의 `default`, `chat`, `scheduled`를 모두 `"claude"`로 변경 | `./login.sh claude` |
| 둘 다 | 기본값 유지 | 위 두 명령을 각각 실행 |

`OPENAI_API_KEY`, `CODEX_API_KEY`, `ANTHROPIC_API_KEY` 등 [차단 대상 환경변수](doc/security.md#계정과-데이터)가 있으면 시작할 수 없습니다.

## 4. 실행 후 첫 답변 확인

터미널에서 [설치 상태를 점검](doc/operations.md#설치-상태-점검)하세요. 오류가 있으면 해당 항목을 수정한 뒤 다시 점검합니다.

```bash
.venv/bin/yia doctor
```

준비가 끝나면 봇을 시작합니다.

```bash
./start.sh
./status.sh
```

`running pid=…` 또는 `active (running)`이 표시되면 **봇 채팅**에 `/start`, `/status`를 입력합니다. 서버와 작업 경로를 확인한 뒤 첫 메시지를 보내세요.

- `/help`로 명령어 전체를 보고 `/model`로 모델을 고릅니다. 서비스는 `/use claude`, `/use codex`로 전환합니다.
- `/new`로 새 대화를 시작하고 `/undo`로 이전 대화를 복구합니다. `/clean`은 30일 이상 된 [YIA 보관 기록](doc/commands.md#보관-기록-정리)을 확인 후 삭제합니다.
- 수정 요청마다 **폴더 내 작업**, **일반 CLI**, **거부** 중 하나를 선택합니다. `/stop`은 현재 작업을 중단하고 `/panic`은 연결된 서버에 중단을 요청해 재시작 전까지 코드 작업을 잠급니다.
- 봇을 종료하려면 터미널에서 `./stop.sh`를 실행합니다. 로그인 시 자동 시작하려면 봇을 먼저 종료한 뒤 `./install.sh --service`, `./start.sh`를 순서대로 실행합니다. [실행과 종료](doc/operations.md#실행과-종료)

## 업데이트

`./update.sh --check`로 새 릴리스가 있는지 확인하세요. [데이터 백업](doc/operations.md#점검과-백업) 후 `./update.sh`를 실행합니다.

[업데이트와 복구](doc/operations.md#관측과-업데이트) · [소스 설치본 업데이트](doc/operations.md#소스-설치본-업데이트)

## 라이선스

[MIT License](LICENSE) · Copyright (c) 2026 movingwoo
