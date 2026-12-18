# YIA

**야!!!**

Telegram에서 Codex나 Claude와 대화하고, 코드 수정과 예약 알림을 요청할 수 있는 개인 비서입니다. Linux와 Mac 한 대씩 연결하면 한쪽이 꺼졌을 때 다른 기기가 봇을 이어받을 수 있습니다.

## 1. 설치와 설정 파일 준비

첫 릴리스가 나오기 전에는 [소스 설치 안내](doc/release.md#소스-설치)를 따라 하세요.

[최신 릴리스 다운로드](https://github.com/movingwoo/yia/releases/latest)에서 **Assets**를 열고 기기에 맞는 파일 하나를 받으세요. 아래의 `v0.1.0`은 예시입니다. 실제 버전에 맞춰 파일명을 바꾸세요.

| 기기 | 다운로드할 파일 |
|---|---|
| Linux (glibc, x86_64 또는 ARM64) | `yia-v0.1.0-linux.tar.gz` |
| macOS (Apple Silicon 또는 Intel) | `yia-v0.1.0-macos.tar.gz` |

압축파일을 설치할 위치로 옮긴 뒤 터미널에서 해당 폴더를 여세요. **기존 `yia/` 폴더가 있다면 [업데이트](#업데이트)를 먼저 확인하세요.**

```bash
# Linux
tar -xzf yia-v0.1.0-linux.tar.gz
```

```bash
# macOS
tar -xzf yia-v0.1.0-macos.tar.gz
```

두 운영체제 모두 봇을 실행할 사용자 계정으로 다음 명령을 실행하세요.

```bash
cd yia
./install.sh
```

첫 설치에는 인터넷 연결과 `curl`, `tar`, `sha256sum` 또는 `shasum`이 필요합니다. 설치 스크립트가 uv와 Python 3.12, 의존성을 준비하고 `.env`와 `config/`를 생성합니다. 설치 후에는 폴더 위치를 유지하세요. Git과 GitHub 로그인 없이 설치할 수 있습니다.

## 2. Telegram 봇 만들기

Telegram에서 [@BotFather](https://t.me/BotFather)에게 `/newbot`을 보내고 안내에 따라 봇을 만드세요. 설치 폴더의 `.env`를 열고 다음 값을 입력하세요.

| 항목 | 입력할 값 |
|---|---|
| `TELEGRAM_BOT_TOKEN` | BotFather가 발급한 봇 토큰 |
| `TELEGRAM_ALLOWED_USER_IDS` | [본인 Telegram 계정의 숫자 ID](doc/operations.md#telegram-사용자-id-확인) |
| `YIA_HOST_NAME` | `mac` 또는 `linux`처럼 봇에 표시할 기기 이름 |

한 대에서 시작할 때는 `YIA_MODE=standalone`을 유지하세요. 일일 점검용 `YIA_GITHUB_REPOSITORY`는 비워 두어도 업데이트할 수 있습니다. 토큰과 `.env`는 공유하지 마세요.

## 3. 구독 계정으로 로그인

`config/providers.toml`에서 사용할 백엔드를 선택하세요. 기본값은 둘 다 활성화입니다. **Codex만 쓰면 `[providers.claude]` 아래의 `enabled`를 `false`로 변경**하세요. Claude만 쓸 때는 [라우팅 설정](doc/operations.md#구독-로그인)도 바꾸세요.

| 사용할 계정 | 로그인 명령 |
|---|---|
| Codex | `./login.sh codex` |
| 브라우저가 없는 서버의 Codex | `./login.sh codex --device-auth` |
| Claude | `./login.sh claude` |

## 4. 실행하고 첫 답변 확인하기

```bash
./start.sh
./status.sh
```

`running pid=…` 또는 systemd의 `active (running)`을 확인하세요. 직접 만든 봇과의 개인 채팅에 `/start`, `/status`를 차례로 보내고 “안녕, 한 문장으로 자기소개해 줘.”라고 요청해 보세요.

봇 종료는 `./stop.sh`, 로그인 시 자동 시작 등록은 `./install.sh --service`를 사용하세요. [API 키 환경변수](doc/security.md#계정과-데이터)가 있으면 시작이 차단됩니다. 첫 실행과 일일 점검 때는 구독 사용량이 소모됩니다.

## 업데이트

설치 폴더에서 실행하세요. `--check`는 새 버전만 확인합니다.

```bash
./update.sh --check
./update.sh
```

최신 정식 릴리스의 SHA-256을 확인하고 새 버전을 별도 폴더에 설치합니다. 기존 `.env` 값, `config/`, `data/`와 작업 폴더를 유지하며, 실행 중이던 봇만 재시작합니다. [백업과 복구 방법](doc/operations.md#관측과-업데이트)을 먼저 확인하세요.

[Telegram 명령어](doc/commands.md) · [여러 기기 연결](doc/cluster.md) · [설치와 운영](doc/operations.md) · [소스 설치와 릴리스 발행](doc/release.md) · [전체 문서](doc/README.md)
