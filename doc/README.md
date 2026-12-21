# YIA 사용 안내

처음 설치한다면 [첫 대화 시작하기](../README.md)를 따라 하세요. 업데이트 전에는 [버전별 변경 내역](../CHANGELOG.md)을 확인하세요.

## 사용과 운영

| 하고 싶은 일 | 문서 |
|---|---|
| 대화와 코드 작업 | [Telegram 명령어와 예시](commands.md) · [보관 기록 정리](commands.md#보관-기록-정리) · [알림과 브리핑 예약](commands.md#알림과-브리핑-예약) |
| 작업 폴더, 백엔드, 모델 설정 | [환경변수](operations.md#공통-준비) · [작업 폴더](operations.md#dm에서-소스-확인과-수정) · [구독 로그인](operations.md#구독-로그인) · [모델 선택](operations.md#모델-선택) |
| 봇 실행과 자동 시작 | [실행과 종료](operations.md#실행과-종료) · [Linux](operations.md#linux) · [macOS](operations.md#macos) · [Telegram 그룹 연결](operations.md#telegram-연결) |
| 시작 오류와 연결 문제 확인 | [설치 상태 점검](operations.md#설치-상태-점검) · [로그 확인](operations.md#로그-확인) · [환경 설정 동기화](operations.md#환경-설정-동기화) |
| 백업과 업데이트 | [DB 백업](operations.md#db-백업) · [릴리스 설치본](operations.md#릴리스-설치본) · [소스 설치본](operations.md#소스-설치본-업데이트) · [소스에서 릴리스로 전환](operations.md#소스-설치에서-릴리스로-전환) |
| 봇 하나에 여러 기기 연결 | [자동 승계](cluster.md#자동-승계) · [고정 허브와 워커](cluster.md#고정-허브와-워커) · [워커 깨우기](cluster.md#워커-깨우기) |
| 접근 권한과 사용량 확인 | [보안과 비용](security.md) · [작업 승인](security.md#작업-승인) · [사고 대응](security.md#사고-대응) |

## 개발과 검증

- [소스 설치](release.md#소스-설치), [발행 전 검증](release.md#발행-전-검증), [태그로 발행](release.md#태그로-발행) 순서로 릴리스를 준비합니다.
- [현재 구조](architecture.md)에서 서버 연결, 메시지 처리와 대화 상태를 설명합니다.
- [로컬 검증과 수락 시나리오](acceptance.md)에서 테스트 명령과 실환경 확인 항목을 구분합니다.
