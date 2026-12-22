"""python3 dashboard/test_agy_state.py

agy 1.6.2 문구의 근거:
- 관찰: 실행 중인 창에서 본 화면. 경로는 가짜로 바꿨다.
- 문서: `agy changelog`에 적힌 문구. 화면 배치는 추정이다.
- 바이너리: 설치된 실행 파일에 든 문구. 화면 배치는 추정이다.
"""

import modules.agent_team as agent_team

STATUS = "        auto · Gemini · high"
RULE = "─" * 40
BOX = [RULE, "> Auto mode: edits & safe commands auto-approved (shift+tab to cycle)", RULE]   # 관찰
IDLE = [*BOX, "? for shortcuts" + STATUS]             # 관찰
BUSY = [*BOX, "esc to cancel" + STATUS]               # 관찰
TRUST = [                                             # 관찰
    "Accessing workspace:", "", "/tmp/example", "",
    "Do you trust the contents of this project?", "",
    "Antigravity CLI requires permission to read, edit, and execute files here.", "",
    "> Yes, I trust this folder", "  No, exit", "",
    "  ↑/↓ Navigate · enter Confirm", STATUS]
LIMIT = "You've reached your quota limit. Resets 5:00 PM."   # 바이너리
MAIL = [{"id": "MSG-0001"}]

WAIT, WORK, REST, MAILED, OUT = (
    ("waiting", "직접 확인 필요"), ("busy", "작업 중"), ("idle", "쉬는 중"),
    ("waiting", "처리할 메일 있음"), ("limit", "한도 소진"))


def ask(title, option="> Yes, allow once"):
    return [title, "  example", option, "  No, deny access", STATUS]


def check():
    cases = [
        ("신뢰 확인", TRUST, [], WAIT),
        ("신뢰 확인은 메일보다 먼저", TRUST, MAIL, WAIT),
        ("거절 쪽을 고른 화면", [l.replace("> Yes", "  Yes").replace("  No,", "> No,") for l in TRUST], [], WAIT),
        ("명령 승인", ask("Run this command?"), [], WAIT),                 # 문서
        ("URL 승인", ask("Allow access to this URL?"), [], WAIT),          # 문서
        ("도구 승인", ask("Allow calling this tool?"), [], WAIT),          # 문서
        ("파일 생성 승인", ask("Allow creation of this file?"), [], WAIT),  # 바이너리
        ("수정 승인", ask("Do you want to proceed?", "> Yes, accept this change"), [], WAIT),  # 바이너리
        ("취소 안내가 있는 승인", ask("Run this command?") + ["esc to cancel"], [], WAIT),
        ("작업 중", ["⡿ Reading files... 2s", *BUSY], [], WORK),   # 관찰
        ("빈 입력창", ["> ", "? for shortcuts" + STATUS], [], REST),   # 문서
        ("작업 중이면 메일이 있어도 작업 중", BUSY, MAIL, WORK),
        ("쉬는 중", ["Done.", *IDLE], [], REST),
        ("쉬는데 메일 있음", IDLE, MAIL, MAILED),
        ("기록에 남은 Thinking", ["Thinking... (31s)", *IDLE], [], REST),
        ("이미 답한 승인", ask("Run this command?") + ["Done.", *IDLE], [], REST),
        ("질문 문구만 인용", ["Run this command?", *IDLE], [], REST),
        ("한도 소진", [LIMIT, *IDLE], [], OUT),
        ("한도 소진은 메일보다 먼저", [LIMIT, *IDLE], MAIL, OUT),
        ("묶음 이름이 든 한도", ["You've reached your Example quota limit.", *IDLE], [], OUT),  # 바이너리
        ("외부 모델 한도", ["Error: third-party quota reached", *IDLE], [], OUT),               # 문서
        ("크레딧 부족", ["Your AI credits balance is too low to continue.", *IDLE], [], OUT),   # 문서
        ("한도 복구 메뉴", ["Quota limit reached", "> Upgrade to keep going", STATUS], [], OUT),   # 문서
        ("크레딧 복구 메뉴", ["Out of AI credits", *IDLE], [], OUT),                              # 문서
        ("한도 뒤 다시 작업", [LIMIT, "> 계속", *BUSY], [], WORK),
        ("한도 뒤 새 요청 완료", [LIMIT, "> 계속", "Done.", *IDLE], [], REST),
        ("문장 속 한도 언급", ["The docs say: " + LIMIT, *IDLE], [], REST),
    ]
    for name, lines, pending, expected in cases:
        # 마지막 출력이 1초 전이라도 화면 문구를 따른다
        got = agent_team.agent_state({"cli": "antigravity"}, 99, lines, pending, {}, 100)
        assert got == expected, (name, got)
    # 모르는 화면은 예전처럼 마지막 출력 시각으로 판단한다
    assert agent_team.agy_screen(["알 수 없는 화면"]) is None and agent_team.agy_screen([]) is None
    assert agent_team.agent_state({"cli": "antigravity"}, 99, [], [], {}, 100) == WORK
    assert agent_team.agent_state({"cli": "antigravity"}, 50, [], [], {}, 100) == REST
    # 다른 CLI에는 agy 규칙을 쓰지 않는다
    assert agent_team.agent_state({"cli": "codex"}, 50, TRUST, [], {}, 100) == REST


if __name__ == "__main__":
    check()
    print("ok")
