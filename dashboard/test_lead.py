"""python3 dashboard/test_lead.py  (임시 메일함과 가짜 tmux. 메일은 임시 폴더에만 쓴다)"""

import json
import os
import subprocess
import sys
import tempfile
from pathlib import Path

import lead
from modules.agent_team import parse_inbox
from test_watchdog import BUSY, EMPTY, NOW, MIN, mail, Team

HERE = Path(__file__).resolve().parent
AGENTS = "main:claude:m\nmain-gpt:codex:m\ncode2:claude:m\n"


def box(tmp, *mails):
    maildir = tmp / ".agent-mail"
    maildir.mkdir(parents=True)
    (maildir / "agents.conf").write_text(AGENTS)
    (maildir / "inbox.md").write_text("".join(mails))
    return maildir


def mails(maildir):
    return parse_inbox((maildir / "inbox.md").read_text())


def run(maildir, *argv):
    return subprocess.Popen([sys.executable, "-B", str(HERE / "lead.py"), *argv], stdout=subprocess.PIPE, stderr=subprocess.PIPE,
                            text=True, env={**os.environ, "MAILDIR": str(maildir)})


def done(p):
    out, err = p.communicate(timeout=30)
    return p.returncode, (out + err).strip()


def check_commands(tmp):
    m = box(tmp / "cmd")
    assert done(run(m, "show")) == (0, "미확인")
    assert done(run(m, "set", "nobody"))[0] != 0 and not (m / "lead.json").exists()
    assert done(run(m, "set", "main"))[0] == 0 and lead.load(m)["term"] == 1
    assert done(run(m, "show"))[1].startswith("main (term 1")
    code, out = done(run(m, "assign", "main-gpt", "code2", "33", "일", "본문"))
    assert code and "팀장만" in out and mails(m) == []
    assert done(run(m, "assign", "main", "code2", "#33", "일", "제목: 새 일\n\n본문")) == (0, "MSG-0001")
    assert mails(m)[0]["body"] == "제목: 새 일\n이슈: #33\n\n본문" and mails(m)[0]["display_title"] == "새 일"
    code, out = done(run(m, "assign", "main", "code2", "33", "다시", "본문"))
    assert code and "MSG-0001" in out and len(mails(m)) == 1
    assert done(run(m, "mine", "code2")) == (0, "MSG-0001  [미확인]  새 일")
    with open(m / "inbox.md", "a") as f:
        f.write(mail(2, "code2", "main", 1, "업무: 막힘", reply=1))
    assert done(run(m, "mine", "code2"))[1] == "MSG-0001  [막힘]  새 일"
    assert done(run(m, "assign", "main", "code2", "33", "다시", "본문"))[0]   # 막힌 업무도 끝난 것이 아니다
    with open(m / "inbox.md", "a") as f:
        f.write(mail(3, "code2", "main", 2, "업무: 완료", reply=1))
    assert done(run(m, "assign", "main", "code2", "33", "다시", "본문"))[0] == 0
    (m / "lead.json").write_text("{깨짐")
    assert lead.load(m) is None and "읽지 못함" in done(run(m, "show"))[1]
    assert done(run(m, "assign", "main", "code2", "34", "일", "본문"))[0]
    assert done(run(m, "set", "main"))[0] == 0 and lead.load(m)["lead"] == "main"


def check_races(tmp):
    m = box(tmp / "race")
    lead.swap(m, 0, "main", "처음")
    go = tmp / "go"
    code = ("import sys,time,pathlib,lead\n"
            "while not pathlib.Path(sys.argv[2]).exists(): time.sleep(0.005)\n"
            "print(bool(lead.swap(pathlib.Path(sys.argv[1]), 1, 'main-gpt', '동시')))")
    procs = [subprocess.Popen([sys.executable, "-B", "-c", code, str(m), str(go)], cwd=HERE, stdout=subprocess.PIPE, text=True) for _ in range(6)]
    go.write_text("")
    assert sorted(p.communicate(timeout=30)[0].strip() for p in procs) == ["False"] * 5 + ["True"] and lead.load(m)["term"] == 2
    procs = [run(m, "assign", "main-gpt", "code2", "7", "일", "본문") for _ in range(6)]
    assert sorted(done(p)[0] for p in procs) == [0] + [1] * 5 and len(mails(m)) == 1


class Duo(Team):
    """main(팀장 claude), main-gpt(codex), code2. 모두 쉬고 있고 한도는 새 값이다."""

    def __init__(self, tmp, *messages, term=True):
        super().__init__(tmp, *(messages or [mail(1, "main", "code2", 0)]))
        (self.dir / "agents.conf").write_text(AGENTS)
        self.io.screens = {"t/main": BUSY, "t/main-gpt": BUSY, "t/code2": BUSY}
        if term:
            lead.swap(self.dir, 0, "main", "사용자 지정")
        self.dog = self.start(auto_lead=True)
        self.limits = {"claude": 10, "codex": 10}
        self.resets = 300

    def at(self, minute, idle=False):
        data = {cli: {"5시간": [pct, NOW + self.resets * MIN]} for cli, pct in self.limits.items()}
        (self.dir / "usage-limits.json").write_text(json.dumps({"_at": NOW + minute * MIN, "data": data}))
        return super().at(minute, idle)

    def now_lead(self):
        return lead.load(self.dir)["lead"]

    def handoff(self):
        path = self.dir / "handoff"
        return path.read_text().strip() if path.exists() else None


def check_succession(tmp):
    # 꺼짐 -> 승계. 열린 업무는 그대로이고 다시 보내지 않는다
    t = Duo(tmp / "off")
    before = (t.dir / "inbox.md").read_text()
    del t.io.screens["t/main"]
    t.at(1)
    assert t.now_lead() == "main-gpt" and t.handoff() == "main main-gpt watchdog"
    new = mails(t.dir)[-1]
    assert (t.dir / "inbox.md").read_text().startswith(before) and len(mails(t.dir)) == 2
    assert (new["from"], new["to"]) == ("watchdog", ["main-gpt"]) and "- MSG-0001 (code2)" in new["body"]
    assert lead.open_work(lead.threads_in(t.dir), "main-gpt") == []   # 안내는 업무가 아니다
    note = next(x for x in lead.threads_in(t.dir) if x["from"] == "watchdog")
    assert note["work"]["state"] == "안내" and not lead.waiting(note)   # 대시보드의 답장 대기에도 세지 않는다
    t.at(2)
    assert len(mails(t.dir)) == 2 and lead.load(t.dir)["term"] == 2
    # 복귀: handoff만 지우고 알린다. 팀장은 그대로다
    t.io.screens["t/main"] = EMPTY
    t.at(3)
    t.at(4)
    assert t.now_lead() == "main-gpt" and t.handoff() is None and mails(t.dir)[-1]["to"] == ["main"] and len(mails(t.dir)) == 3

    # 한도: 초기화가 10분 넘게 남았을 때만
    t = Duo(tmp / "limit")
    t.limits["claude"], t.resets = 100, 9
    t.at(0)
    assert t.now_lead() == "main"
    t.resets = 60
    t.at(1)
    assert t.now_lead() == "main-gpt"
    os.unlink(t.dir / "usage-limits.json")
    t.now = NOW + 20 * MIN
    t.dog.cycle()                                  # 한도를 모르는 동안에는 풀릴 시각 전에 돌아온 것으로 보지 않는다
    assert t.handoff() == "main main-gpt watchdog"

    # 알림 3회 뒤에도 답 없음
    t = Duo(tmp / "silent", mail(1, "main-gpt", "main", 0))
    t.io.screens["t/main"] = EMPTY
    for minute in (5, 20, 65, 110):
        t.at(minute, idle=False)
        t.io.screens["t/main"] = EMPTY
    assert t.now_lead() == "main-gpt" and "답이 없음" in lead.load(t.dir)["reason"]
    sent = len(t.io.sent)
    t.at(200)
    assert len(t.io.sent) == sent and t.handoff()   # 돌려진 에이전트는 따로 알리지 않는다

    # 승인 창은 사람 몫
    t = Duo(tmp / "approve")
    t.io.screens["t/main"] = "Do you want to proceed?\n❯ 1. Yes\nesc to cancel"
    t.at(30)
    assert t.now_lead() == "main" and t.handoff() is None

    # 후보 없음: 꺼짐, 한도 30% 이하, 한도 모름. 한 번만 적는다
    for name, change in (("c-off", lambda t: t.io.screens.pop("t/main-gpt")), ("c-full", lambda t: t.limits.update(codex=70)),
                         ("c-unknown", lambda t: t.limits.pop("codex"))):
        t = Duo(tmp / name)
        del t.io.screens["t/main"]
        change(t)
        t.at(1)
        t.at(2)
        assert t.now_lead() == "main" and t.handoff() is None and len([x for x in t.attn() if "이어받을 main이 없음" in x]) == 1, name

    # 사용자가 만든 handoff는 그대로 두고 넘기지 않는다
    t = Duo(tmp / "mine")
    (t.dir / "handoff").write_text("main code2\n")
    del t.io.screens["t/main"]
    t.at(1)
    t.io.screens["t/main"] = EMPTY
    t.at(2)
    assert t.now_lead() == "main" and t.handoff() == "main code2" and "직접 만든 handoff" in t.attn()[0]

    # lead.json이 없거나 깨졌으면 승계하지 않는다. --auto-lead가 없으면 아무 파일도 만들지 않는다
    for name, content, auto in (("none", None, True), ("broken", "{", True), ("manual", "main", False)):
        t = Duo(tmp / name, term=not auto)
        if content == "{":
            (t.dir / "lead.json").write_text(content)
        if not auto:
            t.dog = t.start()
        saved = (t.dir / "lead.json").read_text() if (t.dir / "lead.json").exists() else None
        del t.io.screens["t/main"]
        t.at(1)
        assert t.handoff() is None and len(mails(t.dir)) == 1, name
        assert ((t.dir / "lead.json").read_text() if (t.dir / "lead.json").exists() else None) == saved, name


def check():
    with tempfile.TemporaryDirectory() as tmp:
        check_commands(Path(tmp))
        check_races(Path(tmp))
        check_succession(Path(tmp))


if __name__ == "__main__":
    check()
    print("ok")
