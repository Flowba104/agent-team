"""python3 dashboard/test_server.py"""

import server

RELAY = """[2026-01-02 03:04:05] watch.py 시작
[2026-01-02 03:04:06] MSG-0001 -> =team/code1: 알림 전송 (depth=0)
[2026-01-02 03:04:07] MSG-0002 =team/code2:에게 tmux send-keys 타임아웃 (자동 배달 실패)
[2026-01-02 03:04:08] MSG-0003 depth=2 (1회 왕복 초과, 자동 배달 안 함)
[2026-01-02 03:04:09] MSG-0004: 알 수 없는 수신자 'ghost' (agents.conf에 없음)
[2026-01-02 03:04:10] MSG-0005: main-gpt 앞 메일 알림을 인계자 main-claude에게 돌림 (handoff)
"""
got = {k: [(x["to"], x["state"]) for x in v] for k, v in server.parse_relay(RELAY).items()}
assert got == {"MSG-0001": [("code1", "sent")], "MSG-0002": [("code2", "failed")],
               "MSG-0003": [(None, "held")], "MSG-0004": [("ghost", "unknown")]}, got

assert server.parse_attn(["MSG-0003: a: b", "MSG-0003: c", "그 밖의 줄"]) == {"MSG-0003": ["a: b", "c"]}
assert server.epoch("2026-01-02 03:04") and server.epoch("") is None and server.epoch("어제") is None

assert server.static_file("/") == server.HERE / "index.html"
assert server.static_file("/static/icons/mail.svg") == server.HERE / "static/icons/mail.svg"
for bad in ("/static", "/static/../server.py", "/server.py", "/vendor", "/vendor/../server.py", "/vendor/../app.js", "/../README.md", "//etc/passwd", "/design-ref/ui-reference/app.js"):
    assert server.static_file(bad) is None, bad
print("ok")
