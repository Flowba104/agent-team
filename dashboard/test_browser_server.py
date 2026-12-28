"""test_browser.js가 띄우는 가짜 서버. 넘겨받은 임시 폴더 밖에는 쓰지 않고, 실제 한도·GitHub·tmux를 부르지 않는다.

임시 폴더에 fail-save, fail-registry, fail-scan, fail-usage 파일을 만들면 그 동작이 실패한다.
"""

import json
import os
import re
import subprocess
import sys
import threading
import time
from pathlib import Path

import core.limits as limits
import modules.agent_team as agent_team
import modules.projects as projects
import server
from core.access import Access
from core.provider import ProviderError
from reports.briefing import Briefing

base = Path(sys.argv[1]).resolve()
for d in ("work/가짜-서점/안쪽", "work/가짜-날씨", "scanned/가짜-팀/.agent-mail", "made"):
    (base / d).mkdir(parents=True)
team = base / "scanned/가짜-팀"
mail = team / ".agent-mail"


def message(i, sender, to, subject, reply=""):
    return f"## MSG-{i:04d}\nFrom: {sender}\nTo: {to}\n{reply}Subject: {subject}\nTime: 2026-01-02 08:00\n\n가짜 본문 {i}\n\n---\n"


(mail / "agents.conf").write_text("main:claude:opus\ncode1:codex:m\n")
(mail / "roles").mkdir()
(mail / "roles/code1.md").write_text("기본 역할: 기능 개발\n\n## 역할 / 목적\n\n- 지정된 파일만 고친다\n")
(mail / "lead.json").write_text('{"lead": "main", "term": 1}')
(mail / "inbox.md").write_text(message(1, "main", "code1", "끝난 요청") + message(2, "code1", "main", "답장", "Reply-To: MSG-0001\n")
                               + message(3, "main", "code1", "열린 요청")
                               # 제목·요약 줄이 있는 새 메일 (위의 셋은 없는 옛 메일). HTML은 글자로만 나와야 한다
                               + "## MSG-0010\nFrom: main\nTo: code1\nSubject: 내부 제목\nTime: 2026-01-02 08:01\n\n제목: 로그인 화면 정리\n요약: 버튼 배치를 한 줄로 바꿉니다\n\n숨겨야 할 본문 #12\n\n---\n"
                               + "## MSG-0011\nFrom: code1\nTo: main\nSubject: 내부 제목\nTime: 2026-01-02 08:02\n\n제목: <b>굵게</b>\n요약: <img src=x onerror=alert(1)>\n\n숨겨야 할 본문\n\n---\n"
                               # 대체된 지시, 새 지시, 업무 상태를 적은 답장
                               + message(12, "main", "code1", "옛 지시")
                               + "## MSG-0013\nFrom: main\nTo: code1\nSubject: 새 지시\nTime: 2026-01-02 08:03\n\n대체: MSG-0012\n\n새 지시 본문\n\n---\n"
                               + "## MSG-0014\nFrom: code1\nTo: main\nReply-To: MSG-0013\nTime: 2026-01-02 08:04\n\n업무: 진행 중\n\n확인\n\n---\n")
FAILED = "자동 배달 실패"
(mail / "NEEDS_ATTN").write_text(f"MSG-0001: =가짜-팀/code1:에게 {FAILED}\nMSG-0002: =가짜-팀/main:에게 {FAILED}\nMSG-0003: =가짜-팀/code1:에게 {FAILED}\n")
agent_team.tmux_sessions = lambda: {}


def broken(name):
    return (base / f"fail-{name}").exists()


def fail_when(name, fn):
    def wrapped(*args):
        if broken(name):
            raise OSError(5, "가짜 실패")
        return fn(*args)
    return wrapped


now = time.time()
WINDOWS = [{"label": "5시간", "pct": 38, "resets": now + 7200}, {"label": "7일", "pct": 84, "resets": now + 400000}]
AGY_WINDOWS = [{"group": group, "label": label, "pct": pct, "resets": resets} for label, group, pct, resets in (
    ("5시간", "Gemini Models", 12, now + 7200), ("5시간", "Claude and GPT models", 0, None),
    ("7일", "Gemini Models", 41, now + 400000), ("7일", "Claude and GPT models", 0, None))]
TOKENS = {"repo_name": "가짜-팀", "teams": ["가짜-팀"], "input_tokens": 100, "output_tokens": 10, "cache_read_tokens": 30,
          "cache_write_tokens": 0, "total_tokens": 110, "updated_at": now}


def provider(name, label, status, windows, retry=None):
    return {"id": name, "label": label, "status": status, "observed_at": now if windows else None, "retry_at": retry, "error": None,
            "plan": None, "windows": windows,
            "token_usage": {"source": "로컬 세션 로그", "scope": limits.TOKEN_SCOPE, "status": "available", "entries": [TOKENS]}}


def used(total, output, replies):
    return {"input": 100, "output": output, "cache_read": total - output - 100, "cache_write": 0, "total": total, "replies": replies}


def history_row(agent, cli, today, week):
    return {"repo_name": "가짜-팀", "teams": ["가짜-팀"], "agent": agent, "cli": cli, "today": today, "week": week, "last_at": now if week else None}


HISTORY = {"unread": [], "agents": [
    history_row("code2", "claude", used(1_000_000, 4_000, 20), used(102_893_761, 599_326, 478)),
    history_row("main-claude", "claude", used(4_000_000, 30_000, 60), used(130_086_776, 796_030, 601)),
    history_row("code1", "codex", used(2_000_000, 9_000, 31), used(42_389_451, 233_258, 375)),
    history_row("review-ui", "antigravity", None, used(4_213_569, 52_996, 92))]}
limits.control_center_usage = fail_when("usage", lambda teams: {"history": HISTORY, "providers": [
    provider("claude", "Claude Code", "connected", WINDOWS), provider("codex", "Codex", "backoff", [], now + 600),
    {**provider("antigravity", "Antigravity", "connected", AGY_WINDOWS), "token_usage": {"status": "unverified", "entries": []}}]})
projects.scan_teams = fail_when("scan", projects.scan_teams)


class NoUsage:
    def get(self):
        return {}


class NoIssues:
    def get(self, repo):
        return {"issues": [], "error": None, "status": "no_repo"}


# 설명하기가 읽을 가짜 저장소. 커밋 이름과 주소도 가짜다
GIT = {**os.environ, "GIT_AUTHOR_NAME": "fake", "GIT_AUTHOR_EMAIL": "fake@example.invalid",
       "GIT_COMMITTER_NAME": "fake", "GIT_COMMITTER_EMAIL": "fake@example.invalid"}
shop = base / "work/가짜-서점"
for name, text in (("README.md", "가짜-서점은 책을 찾아 장바구니에 담는 연습용 가게입니다.\n"),
                   ("PROGRESS.md", "책 목록과 검색은 구현했고 장바구니는 아직 확인하지 못했습니다.\n"),
                   ("TODO.md", "다음에는 결제 방식을 정해야 합니다.\n")):
    (shop / name).write_text(text)
for argv in (["init", "-q", "-b", "fake-main"], ["add", "-A"], ["commit", "-q", "-m", "가짜 커밋: 책 목록을 만들었습니다"]):
    subprocess.run(["git", *argv], cwd=shop, env=GIT, check=True)


class FakeProvider:
    """받은 첫 자료를 인용하는 블록을 돌려준다. 부른 횟수와 섹션은 calls 파일에 남긴다."""

    def __init__(self, id, label, installed):
        self.id, self.label, self.installed = id, label, installed

    def available(self):
        return self.installed

    def run(self, system, prompt):
        sections = re.search(r"이번에 쓸 섹션: (.*)", system).group(1).split(", ")
        with (base / "calls").open("a") as f:
            f.write(",".join(sections) + "\n")
        time.sleep(1)   # 진행 표시가 보일 시간
        if broken("provider"):
            raise ProviderError("사용 한도를 넘었습니다")
        found = [(json.loads(r), t) for _, r, t in re.findall(r'<<DATA (\w+) ref=("[^"\n]*")>>\n(.*?)\n<<END \1>>', prompt, re.S)]
        ref, text = next((r, t) for r, t in found if r.startswith(("file:", "project:", "commit:")))
        quote = [x.lstrip("+ ").strip() for x in text.splitlines() if len(x.strip()) >= 10][-1][:60]   # diff의 + 표시는 원문이 아니다
        cite = {"refs": [ref], "evidence": [{"ref": ref, "quote": quote}]}
        round_ = len((base / "calls").read_text().splitlines())
        rows = []
        for section in sections:
            blocks = [
                {"type": "summary", "id": "sum", "lead": f"가짜 설명 {round_}번: 책을 찾아 담는 연습용 가게입니다.",
                 "points": [{"text": "<img src=x onerror=alert(1)> 검색은 구현됐습니다.", **cite},
                            {"text": "결제는 결정을 기다립니다.", **cite}], **cite},
                {"type": "task_list", "id": "task", "items": [
                    {"text": "결제 방식 결정", "status": "blocked", **cite}, {"text": "장바구니 확인", "status": "todo", **cite}]},
                {"type": "diagram", "id": "flow", "layout": "lr", "caption": "화면에서 저장까지의 흐름",
                 "nodes": [{"id": "a", "label": "책 목록", **cite}, {"id": "b", "label": "장바구니", **cite}],
                 "edges": [{"from": "a", "to": "b", "label": "담기", **cite}]},
                {"type": "bar_chart", "id": "chart", "data_ref": "daily_activity", "caption": "날짜별 커밋"},
                {"type": "table", "id": "projects", "data_ref": "projects", "caption": "프로젝트 현황"},
                {"type": "nope", "id": "bad"},
            ]
            rows += [json.dumps({"section": section, "block": b}, ensure_ascii=False) for b in blocks]
        return "\n".join(rows)


registry = projects.Registry(base / "conf/projects.json", [base / "scanned"], base / "made")
registry.save = fail_when("save", registry.save)
registry.load = fail_when("registry", registry.load)
teams = {"가짜-팀": (team, "가짜-팀", mail, NoUsage())}
briefing = Briefing(base / "knowledge", registry, teams, ttl=0,
                    providers=[FakeProvider("claude", "Claude Code", True), FakeProvider("codex", "Codex", False)],
                    issue_reader=lambda repo: {"issues": [], "error": None, "status": "no_repo"})
# 두 번째 인자가 empty면 처음 켠 상태: 팀이 없고, 등록하면 그 폴더의 팀이 연결된다
rescan = None
if sys.argv[2:] == ["empty"]:
    teams.clear()
    agent_team.Usage = lambda *args: NoUsage()
    rescan = lambda: agent_team.refresh(teams, [], set(), set(), registry)
    limits.control_center_usage = lambda found: {"history": {"unread": [], "agents": []}, "providers": [
        provider("claude", "Claude Code", "pending", []), provider("codex", "Codex", "not_connected", []),
        {**provider("antigravity", "Antigravity", "unavailable", []), "token_usage": {"status": "unverified", "entries": []}}]}
# 두 번째 인자가 remote면 원격 모드. tmux는 가짜다: main은 빈 입력창, code1은 승인 대기
access = None
if sys.argv[2:] == ["remote"]:
    access = Access(base / "conf/access-token")
    empty = "─" * 20 + "\n❯ \n" + "─" * 20
    ask = "Do you want to proceed?\n❯ 1. Yes\n  2. No\n\nEsc to cancel"
    screens = {"가짜-팀/main": empty, "가짜-팀/code1": ask}
    server.tmux_sessions = lambda: {name: now - 60 for name in screens}
    server.capture = lambda session: screens[session].split("\n")
    server.tmux = lambda *args: "0" if args[0] == "display-message" else screens.get(args[-1].strip("=:"), "")
    # 화면에 보이는 상태도 같은 가짜 창을 본다
    agent_team.tmux_sessions, agent_team.capture, agent_team.tmux = server.tmux_sessions, server.capture, server.tmux
    (mail / "agents.conf").write_text("main:claude:opus\ncode1:claude:sonnet\n")
def serve(port):
    again = access and Access(base / "conf/access-token")   # 다시 켠 서버는 토큰 파일을 새로 읽는다
    return server.ThreadingHTTPServer(("127.0.0.1", port), server.make_handler(teams, NoIssues(), registry=registry, briefing=briefing, access=again, rescan=rescan))


srv = serve(0)
port = srv.server_port


def restart_when_asked():
    """임시 폴더에 restart 파일이 생기면 같은 포트의 서버를 껐다 켠다."""
    global srv
    while True:
        time.sleep(0.1)
        if (base / "restart").exists():
            srv.shutdown()
            srv.server_close()
            time.sleep(4)   # 화면이 끊김을 알아챌 시간
            srv = serve(port)
            (base / "restart").unlink()
            threading.Thread(target=srv.serve_forever, daemon=True).start()


print(port, flush=True)
threading.Thread(target=srv.serve_forever, daemon=True).start()
restart_when_asked()
