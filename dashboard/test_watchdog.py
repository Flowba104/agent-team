"""python3 dashboard/test_watchdog.py  (임시 폴더, 가짜 tmux와 시계. 진짜 tmux를 부르지 않는다)"""

import json
import tempfile
import time
from pathlib import Path

import watchdog
from core.session_log import current
from core.activity import SGR_RE, composer

RULE = "\x1b[38;5;244m" + "─" * 40
NOW = time.mktime((2026, 1, 2, 9, 0, 0, 0, 0, -1))
MIN = 60


def claude(inner):
    return "\n".join(["대화", RULE, inner, RULE, "  ⏵⏵ bypass permissions on"])


def codex(inner, extra=()):
    return "\n".join(["• 답", "", inner, *extra, "", "  \x1b[38;2;2;2;2mGPT medium\x1b[39m · ~/p", "  ? for shortcuts"])


EMPTY = claude("\x1b[38;5;248m❯\xa0\x1b[39m")
TYPED = claude("\x1b[38;5;248m❯\xa0\x1b[39m고치던 글")
BUSY = EMPTY + " · esc to interrupt"


def check_composer():
    cases = [
        ("claude", EMPTY, "empty"),
        ("claude", claude("❯\xa0\x1b[7mT\x1b[0m\x1b[2mry \"fix lint\"\x1b[0m"), "empty"),     # 흐린 안내 문구와 커서
        ("claude", claude("❯\xa0\x1b[7m \x1b[0m"), "empty"),
        ("claude", TYPED, "typed"),
        ("claude", claude("❯\xa0\x1b[7ma\x1b[0m"), "typed"),
        ("claude", claude("❯\xa0\n  둘째 줄"), "typed"),
        ("claude", claude("! ls"), "unknown"),
        ("claude", "Do you want to proceed?\n❯ 1. Yes", "unknown"),
        ("codex", codex("\x1b[1m›\x1b[0m \x1b[2mAsk Codex to do anything\x1b[0m"), "empty"),
        ("codex", codex("\x1b[1m›\x1b[0m 쓰던 글"), "typed"),
        ("codex", codex("\x1b[1m›\x1b[0m ", ["  둘째 줄"]), "typed"),
        ("codex", codex("› 1. Yes, proceed"), "typed"),
        ("codex", "› 지난 메시지", "unknown"),
        ("antigravity", "\n".join([RULE, "\x1b[38;5;111m>\x1b[39m", RULE, "? for shortcuts"]), "empty"),
        ("antigravity", "\n".join([RULE, "> 쓰던 글", RULE, "? for shortcuts"]), "typed"),
        ("antigravity", "\n".join([RULE, "> \x1b[38;5;109mAuto mode: edits & safe commands auto-approved (shift+tab to cycle)\x1b[39m", RULE, "? for shortcuts"]), "empty"),
        ("antigravity", "Do you trust?\n> Yes", "unknown"),
        ("unknown-cli", EMPTY, "unknown"),
    ]
    for cli, screen, expected in cases:
        assert composer(cli, screen) == expected, (cli, screen, composer(cli, screen))


class Fake:
    def __init__(self):
        self.screens = {"t/main": EMPTY, "t/code2": EMPTY}
        self.sent = []
        self.works = True   # 보내면 작업 중으로 바뀌는가

    def sessions(self):
        return {name: 0 for name in self.screens}

    def screen(self, session):
        return self.screens.get(session, "")

    def capture(self, session):
        return SGR_RE.sub("", self.screens.get(session, "")).split("\n")

    def keys(self, session, *keys):
        if keys[0] == "-l":
            self.text = keys[1]
            self.screens[session] = claude("❯\xa0" + keys[1][:30] + "\n  " + keys[1][30:])   # 긴 글은 다음 줄로 넘어간다
        else:
            self.sent.append((session, self.text))
            self.screens[session] = BUSY if self.works else EMPTY
        return True


def mail(i, sender, to, minute, head="", reply=None):
    ref = f"Reply-To: MSG-{reply:04d}\n" if reply else "Subject: s\n"
    return f"## MSG-{i:04d}\nFrom: {sender}\nTo: {to}\n{ref}Time: 2026-01-02 09:{minute:02d}\n\n{head}\n\n---\n"


class Team:
    def __init__(self, tmp, *mails):
        self.dir = Path(tmp) / ".agent-mail"
        self.dir.mkdir(parents=True)
        (self.dir / "agents.conf").write_text("main:claude:m\ncode2:claude:m\n")
        (self.dir / "inbox.md").write_text("".join(mails or [mail(1, "main", "code2", 0)]))
        self.now, self.io = NOW, Fake()
        self.dog = self.start()

    def start(self, **more):
        return watchdog.Watchdog("t", self.dir, self.io, clock=lambda: self.now, sleep=lambda s: None, say=lambda line: None, **more)

    def add(self, text):
        with open(self.dir / "inbox.md", "a") as f:
            f.write(text)

    def at(self, minute, idle=True):
        """NOW에서 minute분 뒤에 한 번 살핀다. 그때까지 보낸 수."""
        self.now = NOW + minute * MIN
        if idle and self.io.screens.get("t/code2") == BUSY:
            self.io.screens["t/code2"] = EMPTY
        self.dog.cycle()
        return len(self.io.sent)

    def attn(self):
        path = self.dir / "NEEDS_ATTN"
        return path.read_text().splitlines() if path.exists() else []


def check_schedule(tmp):
    t = Team(tmp / "a")
    assert [t.at(m) for m in (4, 5, 19, 20, 64, 65, 109)] == [0, 1, 1, 2, 2, 3, 3]
    assert t.io.sent[0] == ("t/code2", "[MAIL] 답하지 않은 업무 1건 (MSG-0001). .agent-mail/inbox.md 확인하세요.")
    assert t.attn() == []
    assert t.at(110) == 3 and t.attn() == ["MSG-0001: code2이(가) 알림 3회 뒤에도 답하지 않음"]
    t.dog = t.start()   # 다시 켜도 또 적거나 보내지 않는다
    assert t.at(300) == 3 and len(t.attn()) == 1
    # 새 메일은 그 메일부터 센다. 포기한 메일은 빠진다
    t.add(mail(2, "main", "code2", 0).replace("09:00", "14:00"))
    assert t.at(304) == 3 and t.at(305) == 4 and "(MSG-0002)" in t.io.sent[-1][1]
    assert json.loads((t.dir / "watchdog.json").read_text())["agents"]["code2"]["mails"]["MSG-0002"]["n"] == 1

    # 여러 업무는 한 줄. 새 메일의 횟수는 따로다
    t = Team(tmp / "b", mail(1, "main", "code2", 0), mail(2, "main", "code2", 10))
    assert t.at(5) == 1 and t.at(20) == 2 and "업무 2건 (MSG-0001, MSG-0002)" in t.io.sent[-1][1]
    mails = t.dog.state["code2"]["mails"]
    assert (mails["MSG-0001"]["n"], mails["MSG-0002"]["n"]) == (2, 1)

    # 답장, 취소, 대체, 막힘은 빠지고 진행 중은 그 답장부터 다시 센다
    t = Team(tmp / "c", mail(1, "main", "code2", 0), mail(2, "main", "code2", 0), mail(3, "main", "code2", 0), mail(4, "main", "code2", 0),
             mail(5, "main", "main", 1, "취소: MSG-0001"), mail(6, "main", "code2", 1, "대체: MSG-0002"),
             mail(7, "code2", "main", 1, "업무: 막힘", reply=3), mail(8, "code2", "main", 1, "업무: 완료", reply=4),
             mail(9, "code2", "main", 2, "업무: 진행 중", reply=6))
    t.at(7)
    assert [text.split("(")[1].split(")")[0] for to, text in t.io.sent if to == "t/code2"] == ["MSG-0006"]


def check_states(tmp):
    t = Team(tmp / "s")
    for screen in (BUSY, TYPED, "알 수 없는 화면\n❯ 1. 고르기"):
        t.io.screens["t/code2"] = screen
        t.io.sessions = lambda: {"t/code2": 0}
        assert t.at(6, idle=False) == 0, screen
    assert t.attn() == []

    # 승인 창: 글자를 넣지 않고 10분 뒤 한 번 적는다
    t.io.screens["t/code2"] = "Do you want to proceed?\n❯ 1. Yes\nesc to cancel"
    assert t.at(10) == 0 and t.at(19) == 0 and t.attn() == []
    assert t.at(20) == 0 and t.at(40) == 0 and len(t.attn()) == 1 and "10분" in t.attn()[0]

    # 꺼짐: 한 번
    t = Team(tmp / "off")
    del t.io.screens["t/code2"]
    assert t.at(6) == 0 and t.at(30) == 0 and t.attn() == ["MSG-0001: code2 세션이 꺼져 있어 알리지 못함"]
    t.io.screens = {}
    assert t.at(60) == 0 and len(t.attn()) == 1   # 팀 전체가 없으면 아무것도 하지 않는다

    # 한도: 초기화까지 안 보내고, 풀리면 바로 한 번. 횟수에 넣지 않는다
    t = Team(tmp / "lim")

    def limits(at, resets):
        (t.dir / "usage-limits.json").write_text(json.dumps({"_at": NOW + at * MIN, "data": {"claude": {"5시간": [100, NOW + resets * MIN]}}}))
    limits(6, 8)
    assert t.at(6) == 0 and t.at(7) == 0
    assert t.at(9) == 1 and t.dog.state["code2"]["mails"]["MSG-0001"]["n"] == 0
    assert t.at(13) == 1 and t.at(14) == 2
    limits(0, 999)
    assert watchdog.account_limits(t.dir, NOW + 11 * MIN) == {}   # 오래된 값은 모름

    # 전달 실패: 작업 중으로 바뀌지 않으면 실패로 센다
    t = Team(tmp / "fail")
    t.io.works = False
    assert t.at(5) == 1 and t.at(20) == 2 and t.dog.state["code2"]["mails"]["MSG-0001"]["failed"] == 2
    assert t.attn() == []
    # 그사이 사람이 쓴 글이 섞이면 Enter를 누르지 않는다
    pressed = []
    t.io.keys = lambda session, *keys: pressed.append(keys[0]) or t.io.screens.__setitem__(session, claude("❯\xa0쓰던 글" + keys[-1])) or True
    t.at(65)
    assert pressed == ["-l"] and t.dog.state["code2"]["mails"]["MSG-0001"]["failed"] == 3 and "입력창에 남아" in t.attn()[0]
    # 살핀 뒤 보내기 직전에 쓰기 시작했으면 아무것도 넣지 않는다
    t.io.screens["t/code2"], pressed[:] = TYPED, []
    assert not watchdog.send(t.io, "t/code2", "claude", "알림", lambda s: None) and pressed == []

    # 모양이 다른 상태 파일은 처음부터 다시 센다
    for broken in ('{"agents": []}', '{"agents": {"code2": []}}', "[]", "{"):
        t = Team(tmp / f"broken{len(broken)}")
        (t.dir / "watchdog.json").write_text(broken)
        t.dog = t.start()
        assert t.at(5) == 1, broken

    # dry-run은 보내지도 쓰지도 않는다
    t = Team(tmp / "dry")
    t.dog = t.start(dry_run=True)
    assert t.at(60) == 0 and sorted(p.name for p in t.dir.iterdir()) == ["agents.conf", "inbox.md"]

    # 하나만 돈다
    first = watchdog.lock(t.dir)
    assert first and watchdog.lock(t.dir) is None
    first.close()
    second = watchdog.lock(t.dir)
    assert second
    second.close()


def check_stall(tmp):
    """작업 중인데 오래 멈춘 에이전트: 한 번만 적고, 다시 움직였다 멈추면 또 적는다. 터미널은 건드리지 않는다."""
    t = Team(tmp / "stall")
    t.io.screens["t/code2"] = BUSY
    seen = {"last": NOW, "call": None}
    t.dog.activity = lambda agent, state, label, output_at, session: current(
        state, label, seen["call"], seen["last"], None, t.dog.clock(), True)
    assert t.at(1, idle=False) == 0 and t.attn() == []   # 아직 정체가 아니다
    assert t.at(20, idle=False) == 0 and t.at(40, idle=False) == 0 and len(t.attn()) == 1, t.attn()
    assert t.attn()[0].startswith("MSG-0001: code2") and "20분째" in t.attn()[0] and "(추정)" in t.attn()[0]
    seen["last"] = NOW + 41 * MIN   # 다시 움직였다
    assert t.at(42, idle=False) == 0 and len(t.attn()) == 1
    assert t.at(70, idle=False) == 0 and len(t.attn()) == 2

    for name, activity in (("tool", lambda *a: current("busy", "작업 중", (NOW, "테스트 실행", None, "observed"), NOW, None, NOW + 60 * MIN, True)),
                           ("none", lambda *a: current("busy", "작업 중", None, None, None, NOW + 60 * MIN, False)),
                           ("broken", lambda *a: {}["없음"])):
        t = Team(tmp / name)
        t.io.screens["t/code2"] = BUSY
        t.dog.activity = activity
        assert t.at(60, idle=False) == 0 and t.attn() == [], name


def check():
    check_composer()
    with tempfile.TemporaryDirectory() as tmp:
        check_schedule(Path(tmp))
        check_states(Path(tmp))
        check_stall(Path(tmp))


if __name__ == "__main__":
    check()
    print("ok")
