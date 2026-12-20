"""python3 dashboard/test_server.py"""

import json
import shutil
import tempfile
import threading
import urllib.error
import urllib.parse
import urllib.request
from pathlib import Path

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

def fails(fn, *a):
    try:
        fn(*a)
    except SystemExit:
        return True


# 팀 두 개: 메일 번호와 에이전트 이름이 같아도 섞이지 않아야 한다
class NoUsage:
    def get(self):
        return {}


with tempfile.TemporaryDirectory() as tmp:
    repos = []
    for name, subject in (("alpha", "A의 일"), ("베타 1", "B의 일")):
        mail = Path(tmp).resolve() / name / ".agent-mail"
        mail.mkdir(parents=True)
        repos.append(str(mail.parent))
        (mail / "agents.conf").write_text("main-claude:claude:opus\ncode1:claude:sonnet\n")
        (mail / "inbox.md").write_text(f"## MSG-0001\nFrom: main-claude\nTo: code1\nSubject: {subject}\nTime: 2026-01-02 03:04\n\n본문\n\n---\n")
    (Path(repos[0]) / ".agent-mail/NEEDS_ATTN").write_text("MSG-0001: 이유\n")

    teams = server.load_teams(repos, None)
    assert list(teams) == ["alpha", "베타 1"]
    assert fails(server.load_teams, repos, "alpha") and fails(server.load_teams, [repos[0]] * 2, None)
    assert fails(server.load_teams, [tmp + "/없음"], None)

    # usage.py는 전역 변수로 메일함을 기억하므로 팀마다 따로 불러와야 한다
    for r in repos:
        shutil.copytree(server.HERE.parent / "scripts/agent-team", Path(r) / "scripts/agent-team")
    mods = [server.Usage(*t).mod for t in teams.values()]
    assert [m.CACHE.parent.parent for m in mods] == [m.REPO_ROOT for m in mods] == [Path(r) for r in repos]

    def serve(teams):
        srv = server.ThreadingHTTPServer(("127.0.0.1", 0), server.make_handler({k: (*t, NoUsage()) for k, t in teams.items()}))
        threading.Thread(target=srv.serve_forever, daemon=True).start()

        def get(path):
            try:
                with urllib.request.urlopen(f"http://127.0.0.1:{srv.server_port}{path}") as r:
                    return r.status, json.load(r)
            except urllib.error.HTTPError as e:
                return e.code, json.load(e)
        return get

    get = serve(teams)
    cards = get("/api/projects")[1]["projects"]
    assert [(c["team"], c["agents"], c["busy"], c["open"], c["needs_attn"]) for c in cards] == [("alpha", 2, 0, 1, 1), ("베타 1", 2, 0, 1, 0)], cards
    a, b = get("/api/state?team=alpha")[1], get("/api/state?team=%EB%B2%A0%ED%83%80%201")[1]
    assert [t["subject"] for t in a["threads"]] == ["A의 일"] and [t["subject"] for t in b["threads"]] == ["B의 일"]
    assert a["threads"][0]["attn"] == ["이유"] and b["threads"][0]["attn"] == [] and b["needs_attn"] == []
    assert get("/api/state")[0] == 400 and get("/api/state?team=ghost")[0] == 404

    one = serve({"alpha": teams["alpha"]})
    assert one("/api/state")[1]["team"] == "alpha" and len(one("/api/projects")[1]["projects"]) == 1

    # --scan: 실행 중에 팀이 늘고 줄어도 서로 섞이지 않는다. 한도는 실제로 조회하지 않는다
    server.Usage.get = lambda self: {"tokens": {"code1": {"maildir": str(self.mod.lib.MAILDIR)}}}

    def add(path, subject):
        mail = Path(tmp).resolve() / path
        mail.mkdir(parents=True)
        (mail / "agents.conf").write_text("code1:claude:sonnet\n")
        (mail / "inbox.md").write_text(f"## MSG-0001\nFrom: main-claude\nTo: code1\nSubject: {subject}\nTime: 2026-01-02 03:04\n\n본문\n\n---\n")
        return mail

    (Path(repos[0]) / "scripts/agent-team/usage.py").write_text("raise SystemExit('찾은 프로젝트의 코드를 실행했다')")
    add("a/b/너무깊음/.agent-mail", "")
    live, scan = {}, ([Path(tmp).resolve()], set(), set())
    server.refresh(live, *scan)
    assert sorted(live) == ["alpha", "베타 1"], live
    before = dict(live)
    srv = server.ThreadingHTTPServer(("127.0.0.1", 0), server.make_handler(live))
    threading.Thread(target=srv.serve_forever, daemon=True).start()

    def state(team):
        url = f"http://127.0.0.1:{srv.server_port}/api/state?team={urllib.parse.quote(team)}"
        try:
            with urllib.request.urlopen(url) as r:
                d = json.load(r)
        except urllib.error.HTTPError as e:
            return e.code
        assert d["agents"][-1]["tokens"]["maildir"] == d["maildir"], d   # 사용량도 자기 메일함 것
        return [t["subject"] for t in d["threads"]], len(d["needs_attn"])

    gamma = add("group/gamma/.agent-mail", "C의 일")
    add("alpha/.agent-mail-feat", "D의 일")
    add("group/alpha/.agent-mail", "이름이 겹침")
    server.refresh(live, *scan)
    assert {n: state(n) for n in live} == {"alpha": (["A의 일"], 1), "베타 1": (["B의 일"], 0), "gamma": (["C의 일"], 0), "feat": (["D의 일"], 0)}
    assert all(live[n] is t for n, t in before.items())   # 보고 있던 팀은 그대로 (사용량 캐시 유지)

    shutil.rmtree(gamma)
    server.refresh(live, *scan)
    assert state("gamma") == 404 and state("feat") == (["D의 일"], 0) and live["alpha"] is before["alpha"]
    shutil.rmtree(Path(repos[0]) / ".agent-mail")   # 이름이 겹치던 팀이 사라지면 남은 팀이 그 자리에 온다
    server.refresh(live, *scan)
    assert state("alpha") == (["이름이 겹침"], 0)
    server.refresh(live, [], {"베타 1"}, set())   # --repo로 준 팀은 빼지 않는다
    assert list(live) == ["베타 1"]
print("ok")
