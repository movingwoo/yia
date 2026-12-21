# 변경 내역

## 0.1.1 - 2026-12-21

<details>
<summary>설치 상태 점검</summary>

- 봇을 시작하기 전에 설정, 폴더 접근 권한, 워커 인증서, 구독 로그인 상태를 확인하는 `.venv/bin/yia doctor` 명령 추가.
- 구독 로그인 전에도 나머지 항목을 점검할 수 있도록 `--skip-login` 옵션 추가.
- 자동 시작 설정이 다른 설치 폴더를 가리키면 경고 표시.

</details>

<details>
<summary>워커 이전과 실행</summary>

- 고정 워커를 새 설치 폴더로 옮길 때 기존 등록 정보를 복원해도 단독 모드로 남던 문제 수정. 새 `.env`가 예시와 같고 등록 정보가 유효하면 `./install.sh`를 다시 실행할 때 워커 모드로 복구.
- `.env`에 공백만 있는 줄이나 들여쓴 주석이 있으면 시작 스크립트가 실행을 중단하던 문제 수정.

</details>

<details>
<summary>야간 점검</summary>

- 구독·요금·인증 정책과 지원 중단에 관한 변경을 중심으로 알리도록 문서 점검 방식 개선.
- 문서를 두 번 연속 불러오지 못하면 복구될 때까지 한 번만 알림.
- 점검 결과가 같아도 실행 링크가 바뀔 때마다 GitHub 이슈를 새로 만들던 문제 수정.

</details>

<details>
<summary>모델 SDK</summary>

- `openai-codex`를 0.178.0으로, `claude-agent-sdk`를 0.2.195로 업데이트.

</details>

## 0.1.0 - 2026-12-18

<details>
<summary>설치와 실행</summary>

- Linux와 Apple Silicon Mac용 첫 정식 릴리스.
- 설치 스크립트 `./install.sh`와 업데이트 스크립트 `./update.sh` 제공.
- Linux의 systemd와 macOS의 launchd로 자동 시작 지원.

</details>

<details>
<summary>대화와 기억</summary>

- Telegram에서 Codex·Claude 구독 계정으로 대화하고 `/use`와 `/model`로 백엔드와 모델 선택.
- `/new`로 새 대화를 시작하고 `/undo`로 이전 대화를 복구하는 기능 추가. `/clean`으로 오래된 보관 기록 정리.
- `/remember`로 새 대화에서도 사용할 정보 저장.

</details>

<details>
<summary>코드 작업</summary>

- DM에서 프로젝트 파일을 살펴보고 `/work`로 수정 요청. 요청마다 작업 폴더 안에서 실행할지, 일반 CLI로 실행할지, 거부할지 선택.
- Telegram 그룹의 토픽과 프로젝트를 연결하는 `/bind` 명령 추가.

</details>

<details>
<summary>여러 기기 연결</summary>

- 봇을 실행하던 기기가 꺼지면 다른 기기가 자동으로 이어받는 기능과 고정 허브·워커 구성 지원.
- `/host`로 대화마다 작업할 서버를 선택하고 `/wake`로 같은 네트워크의 워커 깨우기 지원.

</details>

<details>
<summary>예약과 사용량</summary>

- `/remind`로 일회성 알림, `/job`으로 반복 알림과 브리핑 예약.
- `/usage`로 선택한 서버의 오늘과 이번 주 사용량 확인.

</details>
