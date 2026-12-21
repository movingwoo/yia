"""Read-only Telegram help. Each example also supplies its command name to the index."""

import re
from itertools import batched

from telegram import InlineKeyboardButton, InlineKeyboardMarkup, MessageEntity

SECTIONS = {
    "chat": (
        "대화",
        {
            "start": "시작 안내와 서버 목록",
            "help": "전체 명령어와 사용 예시",
            "status": "서버, 모델, 컨텍스트 사용률, 보관 기록 수 확인. DM은 작업 경로와 승인 설정도 표시",
            "usage": "이 서버의 오늘과 이번 주 사용량 확인",
            "use codex": "Codex 대화로 전환",
            "use claude": "Claude 대화로 전환",
            "model": "현재 백엔드의 모델과 추론 강도 목록 확인 및 버튼으로 선택",
            "model gpt-6.3-astra high": "Codex 모델과 추론 강도 선택",
            "model sonnet": "Claude 모델 선택. 전체 모델명도 가능",
            "model default": "이 대화의 현재 백엔드 기본값 복구",
            "new": "현재 대화를 보관하고 새 대화 시작",
            "undo": "이전 대화 복구",
            "clean": "30일 이상 된 YIA 보관 기록을 확인 후 삭제",
            "clean 7": "7일 이상 된 기록만 정리. 현재 대화와 Telegram·CLI 원본은 유지",
            "compact": "현재 대화 압축 요청",
        },
        "DM에서 ‘폴더 목록 보여줘’, ‘notes-app 로그인 코드 찾아줘’처럼 요청해 보세요.",
    ),
    "memory": (
        "기억",
        {
            "remember 차를 좋아해": "기억 추가",
            "memory": "기억 목록과 번호 확인",
            "forget 1": "1번 기억 삭제",
        },
        "기억은 선택한 서버의 대화들이 공유해요.",
    ),
    "host": (
        "서버",
        {
            "hosts": "서버 목록과 연결 상태 확인",
            "host": "현재 서버 확인",
            "host linux1": "이 대화에서 linux1 선택. 오프라인이면 가능한 경우 깨우기",
            "wake": "현재 서버 깨우기",
            "wake linux1": "서버 선택을 바꾸지 않고 linux1 깨우기",
        },
        "서버 선택은 DM과 토픽마다 저장돼요. 같은 LAN에서 WoL이 감지된 기기만 깨울 수 있어요.",
    ),
    "work": (
        "프로젝트",
        {
            "projects": "선택한 서버의 프로젝트 목록 확인",
            "bind notes-app": "이 토픽을 notes-app에 연결",
            "unbind": "이 토픽의 연결 해제",
        },
        "연결과 해제는 그룹의 전용 프로젝트 토픽에서만 가능해요.",
    ),
    "jobs": (
        "예약",
        {
            "remind 18:00 퇴근": "다음 오후 6시에 한 번 알림",
            "remind YYYY-MM-DDTHH:MM 약속": "날짜와 시각을 지정해 한 번 알림",
            'job add morning "0 8 * * 1-5" 오늘의 뉴스 요약': "평일 오전 8시에 모델 실행",
            'job add walk "0 14 * * *" --reminder 산책': "매일 오후 2시에 문구만 알림",
            "jobs": "예약 이름과 다음 실행 시각 확인",
            "job pause morning": "일시 정지",
            "job resume morning": "재개",
            "job rm morning": "삭제",
        },
        "반복 예약은 시간표 뒤에 --timezone=Asia/Seoul을 넣을 수 있어요. "
        "모델 실행에는 --provider=codex와 대화를 유지하는 --keep도 쓸 수 있어요.",
    ),
    "stop": (
        "중단",
        {
            "stop": "이 대화의 현재 작업 중단",
            "panic": "연결된 모든 서버에 중단 요청, 승인 취소 및 프로젝트 작업 잠금",
        },
        "전체 중단 후 프로젝트 작업을 다시 허용하려면 봇을 재시작하세요.",
    ),
}

PAIRING = {
    "pair": "5분간 유효한 일회용 등록 코드 발급",
    "pair linux1": "linux1 전용 등록 코드 발급",
    "unpair linux1": "linux1 연결 종료 및 등록 해제",
}


def help_page(topic, *, username, group, can_pair, auto=False):
    topic = topic.strip().lower().removeprefix("/")
    suffix = f"@{username}" if group else ""
    lines = ["야 · 명령어 안내", ""]
    buttons = []
    for key, (title, examples, note) in SECTIONS.items():
        if key == "work" and not group:
            examples = {
                "work notes-app 로그인 테스트 추가해줘": "이 폴더에서 바로 작업 요청",
                **examples,
            }
            note = (
                "DM에서는 폴더를 탐색하고 소스를 읽은 뒤 ‘그 부분 고쳐줘’라고 해도 돼요. "
                "공백이 있는 폴더명은 큰따옴표로 감싸세요. "
                "Git push나 PR 생성은 요청 후 ‘일반 CLI’를 선택하세요. "
                "이 요청에 한해 서버 계정의 파일과 네트워크에 접근할 수 있어요. "
                "/status로 경로와 승인 설정을 확인하세요. " + note
            )
        if key == "host":
            note += "\n설치 상태는 해당 서버의 설치 폴더에서 .venv/bin/yia doctor로 점검하세요."
            if auto:
                note += "\n먼저 합류한 기기가 마스터예요. 장애가 나면 /hosts에 표시된 슬레이브 순서대로 승계해요."
            elif can_pair:
                examples = examples | PAIRING
                note += (
                    "\n새 서버에서 yia join 실행 후 코드를 입력하고 DM에서 키 지문을 확인하세요."
                )
            else:
                note += "\n새 서버는 허브 모드에서 소유자가 DM으로 등록할 수 있어요."
        names = dict.fromkeys(example.split()[0] for example in examples)
        if topic in (key, title) or topic in names:
            lines = [f"야 · {title}", ""]
            for example, description in examples.items():
                name, space, args = example.partition(" ")
                target = f"@{username}" if name in {"bind", "unbind"} else suffix
                lines.append(f"/{name}{target}{space}{args} · {description}")
            lines.extend(["", note])
            buttons = [InlineKeyboardButton("전체 명령어", callback_data="help:")]
            pattern = r"^/.*?(?= · )"
            break
        lines.append(f"{title} · " + " ".join(f"/{name}" for name in names))
        buttons.append(InlineKeyboardButton(title, callback_data=f"help:{key}"))
    else:
        if topic:
            lines.extend(["", "해당 항목을 찾지 못했어요."])
        if group:
            lines.extend(["", f"그룹에서는 명령어에 봇 이름({suffix})을 붙이세요."])
        lines.extend(
            [
                "",
                "버튼을 누르면 사용 예시를 볼 수 있어요.",
                f"예약 도움말 바로 보기 · /help{suffix} jobs",
            ]
        )
        pattern = r"/\w+(?:@\w+)?(?: [^/\n]+$)?"

    text = "\n".join(lines)
    # Format examples as copyable code so tapping a command such as /panic won't run it.
    entities = [
        MessageEntity("code", m.start(), len(m[0])) for m in re.finditer(pattern, text, re.M)
    ]
    return dict(
        text=text, entities=entities, reply_markup=InlineKeyboardMarkup(tuple(batched(buttons, 2)))
    )
