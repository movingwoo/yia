# YIA 사용 안내

처음 설치한다면 [첫 대화 시작하기](../README.md)를 따라 하세요.

## 사용과 운영

| 하고 싶은 일 | 문서 |
|---|---|
| 대화, 기억, 프로젝트 작업, 알림과 브리핑 예약 | [Telegram 명령어와 예시](commands.md) |
| 작업 폴더, 백엔드, 모델 설정 | [환경 변수](operations.md#공통-준비) · [작업 폴더](operations.md#dm에서-소스-확인과-수정) · [구독 로그인](operations.md#구독-로그인) · [모델 선택](operations.md#모델-선택) |
| 설치 확인 또는 운영 폴더 이전 | [설치 상태 점검](operations.md#설치-상태-점검) · [소스 설치에서 릴리스로 전환](operations.md#소스-설치에서-릴리스로-전환) |
| 봇을 계속 실행하거나 업데이트 | [실행과 종료](operations.md#실행과-종료) · [Linux](operations.md#linux) · [macOS](operations.md#macos) · [환경 설정 동기화](operations.md#환경-설정-동기화) · [백업과 업데이트](operations.md#관측과-업데이트) |
| 봇 하나에 여러 기기 연결 | [자동 승계](cluster.md#자동-승계) · [고정 허브와 워커](cluster.md#고정-허브와-워커) · [워커 깨우기](cluster.md#워커-깨우기) |
| 접근 권한과 사용량 확인 | [보안과 비용](security.md) · [작업 승인](security.md#작업-승인) · [사고 대응](security.md#사고-대응) |

## 개발과 검증

- [소스 설치와 릴리스 발행](release.md)에서 개발 환경과 태그 배포 절차를 확인합니다.
- [현재 구조](architecture.md)에서 서버 연결, 메시지 처리와 대화 상태를 설명합니다.
- [로컬 검증과 수락 시나리오](acceptance.md)에서 테스트 명령과 실환경 확인 항목을 구분합니다.
