# 소스 설치와 릴리스 발행

지원 환경은 Linux(glibc, x86_64 또는 ARM64)와 macOS(Apple Silicon, arm64)입니다. 봇을 운영하려면 [릴리스 설치 안내](../README.md) 또는 [소스 설치에서 릴리스로 전환](operations.md#소스-설치에서-릴리스로-전환)을 참고하세요.

## 소스 설치

Git과 [uv](https://docs.astral.sh/uv/getting-started/installation/)를 준비하세요.

```bash
git clone https://github.com/movingwoo/yia.git
cd yia
uv sync --locked --python 3.12
```

개발과 [로컬 테스트](acceptance.md#로컬-검증)에는 여기까지면 충분합니다. 실행 중인 봇이 있다면 별도 복제본에서 테스트하세요. `uv sync`는 해당 폴더의 가상환경을 변경합니다.

소스에서 직접 봇을 실행하려면 아래 명령으로 설정 파일을 준비하세요.

```bash
umask 077
.venv/bin/yia sync-env
cp -n config/persona.example.md config/persona.md
cp -n config/providers.example.toml config/providers.toml
cp -n config/projects.example.toml config/projects.toml
```

[Telegram 봇 만들기](../README.md#2-telegram-봇-만들기)와 [구독 로그인](operations.md#구독-로그인)을 마친 뒤 `.venv/bin/yia doctor`로 점검합니다. 소스 설치에서는 `.venv/` 안의 번들 CLI로 로그인하세요. 터미널에서 `uv run --frozen --env-file .env yia run`으로 실행합니다. 백그라운드 실행은 [운영 안내](operations.md#실행과-종료)를 참고하세요.

## 배포판 구성

`scripts/build_release.py`는 지정한 소스와 SQL, 설정 예시, 문서, [MIT 라이선스](../LICENSE), 플랫폼별 스크립트만 압축합니다. 개발자의 `.env`, 사용자 설정, 인증서, DB와 가상환경은 포함하지 않습니다. 두 파일 모두 `yia/` 폴더로 풀립니다. 서로 다른 빈 폴더에서 검증하세요.

- 최상위 `install.sh`가 설치된 uv를 찾고, 없으면 [고정한 uv 릴리스](https://github.com/astral-sh/uv/releases/tag/0.13.15)의 운영체제·CPU별 파일을 다운로드합니다. SHA-256을 확인한 후 `.tools/uv`에 설치합니다.
- `app/vX.Y.Z/`에 고정한 의존성과 가상환경을 준비합니다. `current` 링크가 실제 실행할 버전을 가리킵니다. 설치 후 입력하는 명령과 서비스 경로는 버전이 바뀌어도 유지됩니다.
- `.env`, `config/`, `data/`, `runtime/`은 버전 밖에 보관합니다. 배포판 루트에서 `./update.sh`를 실행하면 공개 저장소의 최신 정식 릴리스를 확인합니다. 일일 점검용 저장소와 토큰 설정은 사용하지 않습니다.

## 발행 전 검증

먼저 `git fetch origin --tags`와 `git tag --list 'v*' --sort=-version:refname`으로 기존 태그를 확인하세요. `pyproject.toml`의 `project.version`을 직전 정식 릴리스보다 높은 새 버전 `X.Y.Z`로 지정하고 `uv lock`으로 잠금 파일을 갱신합니다. `./update.sh`는 설치한 버전보다 높은 정식 버전만 받습니다.

[변경 내역](../CHANGELOG.md) 맨 위에 `## X.Y.Z - YYYY-MM-DD` 형식으로 새 버전과 발행일을 적으세요. 버전 앞에 `v`를 붙이지 않습니다. 주제마다 `<details>`로 접을 수 있는 목록을 만들고 `<summary>`에 제목을 적으세요. 사용자가 체감할 변화와 수정한 문제를 한국어로 짧게 적습니다.

아래 `scripts/release_notes.py` 명령으로 GitHub에 표시될 본문을 미리 확인하세요. 해당 버전의 제목 아래부터 다음 버전 제목 직전까지가 본문입니다. 해당 버전이 없거나 두 번 이상 나오거나 본문이 비어 있으면 발행을 중단합니다.

변경 사항과 `uv.lock`을 함께 검토하고 [로컬 검증](acceptance.md#로컬-검증)을 실행하세요. README의 설치 명령과 `doc/`의 링크도 확인하세요. 문서를 추가했다면 `scripts/build_release.py`의 `DOCS` 목록에 포함해야 배포판에서도 열립니다.

공개 전 `git status --short`로 커밋할 파일을 확인하세요. `git ls-files --cached --ignored --exclude-standard`에 파일이 표시되면 이미 추적 중인 파일이 현재 제외 규칙과 겹친다는 뜻입니다. `.gitignore`는 이전 커밋에 들어간 파일을 지우지 않으므로 공개할 이력도 확인하세요. 배포판은 별도로 `scripts/build_release.py`에서 지정한 파일만 포함합니다.

```bash
(
  set -eu
  tag="v$(uv version --short --frozen)"
  uv run --frozen python scripts/release_notes.py "$tag"
  uv run --frozen python scripts/build_release.py --tag "$tag"
  case "$(uname -s)" in
    Linux)  (cd dist && sha256sum -c SHA256SUMS)
            scripts/smoke_release.sh "dist/yia-$tag-linux.tar.gz" ;;
    Darwin) (cd dist && shasum -a 256 -c SHA256SUMS)
            scripts/smoke_release.sh "dist/yia-$tag-macos.tar.gz" ;;
  esac
)
```

두 운영체제의 압축파일과 `dist/SHA256SUMS`를 만들고 두 파일의 체크섬을 확인합니다. `scripts/smoke_release.sh`는 현재 운영체제용 파일을 임시 폴더에 설치하고 설정 생성과 보존, 워커 등록 정보 복원, `doctor --skip-login`의 인증서 누락 감지, 라이선스와 패키지 메타데이터, 번들 CLI, SQL 파일, 정지 상태를 확인합니다. Telegram 연결, 구독 요청, 자동 시작 서비스 등록은 수행하지 않습니다.

## 태그로 발행

PR 병합 후 `git fetch origin main --tags`와 `git log -1 --oneline origin/main`으로 발행할 커밋을 확인하세요. 해당 커밋의 Ubuntu와 macOS CI가 모두 성공했는지 확인합니다. Release 워크플로는 새 `v*` 태그가 가리키는 커밋이 `main` 이력에 포함돼야 진행됩니다.

**아래 명령은 태그를 푸시해 실제 발행을 시작합니다.** 이 예시는 깨끗한 작업 폴더에서 검증한 커밋이 `origin/main`의 최신 커밋과 같을 때만 실행합니다. 같은 태그가 이미 있으면 태그를 옮기거나 덮어쓰지 말고 버전을 다시 확인하세요.

```bash
(
  set -eu
  test -z "$(git status --porcelain)"
  test "$(git rev-parse HEAD)" = "$(git rev-parse origin/main)"
  uv lock --check
  tag="v$(uv version --short --frozen)"
  git tag -a "$tag" -m "YIA $tag" HEAD
  git push origin "refs/tags/$tag"
)
```

[Release 워크플로](https://github.com/movingwoo/yia/actions/workflows/release.yml)는 태그가 가리키는 커밋의 `CHANGELOG.md`에서 해당 버전의 본문을 추출합니다. 태그와 패키지 버전이 일치하는지 검사하고 Linux와 macOS에서 테스트, 패키징, 설치 검증을 수행합니다. 두 작업이 성공하면 추출한 본문과 함께 검증한 두 압축파일과 `SHA256SUMS`를 [GitHub Release](https://github.com/movingwoo/yia/releases)에 발행합니다. 발행 작업에만 저장소 쓰기 권한을 줍니다. 실패하면 Actions 로그와 미완성 초안 여부를 확인하세요. 이미 발행한 배포판 파일을 변경해야 한다면 새 버전으로 발행하세요.
