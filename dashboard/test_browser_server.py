"""test_browser.js가 띄우는 가짜 서버. 넘겨받은 임시 폴더 밖에는 쓰지 않고, 실제 한도·GitHub·tmux를 부르지 않는다.

임시 폴더에 fail-save, fail-registry, fail-scan, fail-usage 파일을 만들면 그 동작이 실패한다.
"""

import subprocess
import sys
import time
from pathlib import Path

import core.limits as limits
import modules.agent_team as agent_team
import modules.projects as projects
import server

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


limits.control_center_usage = fail_when("usage", lambda teams: {"providers": [
    provider("claude", "Claude Code", "connected", WINDOWS), provider("codex", "Codex", "backoff", [], now + 600),
    {**provider("antigravity", "Antigravity", "connected", AGY_WINDOWS), "token_usage": {"status": "unverified", "entries": []}}]})
projects.scan_teams = fail_when("scan", projects.scan_teams)


class NoUsage:
    def get(self):
        return {}


class NoIssues:
    def get(self, repo):
        return {"issues": [], "error": None, "status": "no_repo"}


registry = projects.Registry(base / "conf/projects.json", [base / "scanned"], base / "made")
registry.save = fail_when("save", registry.save)
registry.load = fail_when("registry", registry.load)
srv = server.ThreadingHTTPServer(("127.0.0.1", 0), server.make_handler(
    {"가짜-팀": (team, "가짜-팀", mail, NoUsage())}, NoIssues(), registry=registry))
print(srv.server_port, flush=True)
srv.serve_forever()
