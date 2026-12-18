# 소스 설치와 릴리스 발행

지원 환경은 Linux(glibc, x86_64 또는 ARM64)와 macOS(Apple Silicon, arm64)입니다. 일반 설치는 [배포판 안내](../README.md)를 따르세요. 아래 명령은 개발용 Git 저장소 루트에서 실행합니다.

## 소스 설치

Git과 [uv](https://docs.astral.sh/uv/getting-started/installation/)를 준비하세요.

```bash
git clone https://github.com/movingwoo/yia.git
cd yia
uv sync --locked --python 3.12
umask 077
.venv/bin/yia sync-env
cp -n config/persona.example.md config/persona.md
cp -n config/providers.example.toml config/providers.toml
cp -n config/projects.example.toml config/projects.toml
```

[Telegram 봇 만들기](../README.md#2-telegram-봇-만들기)와 [구독 로그인](operations.md#구독-로그인)을 마친 뒤 `uv run --frozen --env-file .env yia run`으로 실행합니다. 백그라운드 실행은 [운영 안내](operations.md#실행과-종료)를 참고하세요.

## 배포판 구성

`scripts/build_release.py`는 지정한 소스와 SQL, 설정 예시, 문서, [MIT 라이선스](../LICENSE), 플랫폼별 스크립트만 압축합니다. 개발자의 `.env`, 사용자 설정, 인증서, DB와 가상환경은 포함하지 않습니다. 두 파일 모두 `yia/` 폴더로 풀립니다. 서로 다른 빈 폴더에서 검증하세요.

- 최상위 `install.sh`가 설치된 uv를 찾고, 없으면 [고정한 uv 릴리스](https://github.com/astral-sh/uv/releases/tag/0.13.15)의 운영체제·CPU별 파일을 다운로드합니다. SHA-256을 확인한 후 `.tools/uv`에 설치합니다.
- `app/vX.Y.Z/`에 고정한 의존성과 가상환경을 준비합니다. `current` 링크가 실제 실행할 버전을 가리킵니다. 설치 후 입력하는 명령과 서비스 경로는 버전이 바뀌어도 유지됩니다.
- `.env`, `config/`, `data/`, `runtime/`은 버전 밖에 보관합니다. 배포판 루트에서 `./update.sh`를 실행하면 공개 저장소의 최신 정식 릴리스를 확인합니다. 일일 점검용 저장소와 토큰 설정은 사용하지 않습니다.

## 발행 전 검증

`pyproject.toml`의 `project.version`을 정식 버전 `X.Y.Z`로 지정하고 `uv lock`으로 프로젝트 버전을 맞춥니다. 변경 사항과 `uv.lock`을 함께 검토하고 [로컬 검증](acceptance.md#로컬-검증)을 실행하세요.

```bash
uv run --frozen python scripts/build_release.py
# 아래 예시의 버전을 실제 버전으로 바꾸고 현재 OS에 맞는 한 줄을 실행합니다.
scripts/smoke_release.sh dist/yia-v0.1.0-linux.tar.gz
scripts/smoke_release.sh dist/yia-v0.1.0-macos.tar.gz
```

이 검증은 임시 폴더에서 설치, 설정 생성, 라이선스 파일과 패키지 메타데이터, 번들 CLI, SQL 파일, 정지 상태를 확인합니다. Telegram 연결, 구독 요청, 자동 시작 서비스 등록은 수행하지 않습니다.

## 태그로 발행

PR을 병합하면 CI만 실행됩니다. 릴리스를 발행할 때는 원격 `main`에 포함된 커밋을 선택하세요. 다음 명령으로 새 버전 태그를 푸시하면 발행 절차가 시작됩니다.

```bash
tag=v0.1.0
git tag -a "$tag" -m "YIA $tag"
git push origin "$tag"
```

[Release 워크플로](https://github.com/movingwoo/yia/actions/workflows/release.yml)는 태그가 패키지 버전과 맞는지 검사하고 Linux와 macOS에서 테스트, 패키징, 설치 검증을 수행합니다. 두 작업이 성공하면 검증한 두 압축파일과 `SHA256SUMS`를 같은 [GitHub Release](https://github.com/movingwoo/yia/releases)에 발행합니다. 발행 작업에만 저장소 쓰기 권한을 줍니다. 실패하면 Actions 로그와 미완성 초안 여부를 확인하세요. 이미 발행한 버전을 수정할 때는 새 버전으로 발행하세요.
