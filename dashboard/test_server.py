"""python3 dashboard/test_server.py"""

import json
import os
import shutil
import subprocess
import sys
import tempfile
import threading
import time
import types
import urllib.error
import urllib.parse
import urllib.request
from datetime import datetime
from pathlib import Path

import server
import test_agy_state
import test_lead
import test_session_log
import test_watchdog
import core.limits as limit_module
import modules.agent_team as agent_team
import modules.projects as projects_module
import modules.repo as repo_module

RELAY = """[2026-01-02 03:04:05] watch.py 시작
[2026-01-02 03:04:06] MSG-0001 -> =team/code1: 알림 전송 (depth=0)
[2026-01-02 03:04:07] MSG-0002 =team/code2:에게 tmux send-keys 타임아웃 (자동 배달 실패)
[2026-01-02 03:04:08] MSG-0003 depth=2 (1회 왕복 초과, 자동 배달 안 함)
[2026-01-02 03:04:09] MSG-0004: 알 수 없는 수신자 'ghost' (agents.conf에 없음)
[2026-01-02 03:04:10] MSG-0005: main-gpt 앞 메일 알림을 인계자 main-claude에게 돌림 (handoff)
"""
assert server.parse_relay("[2026-01-02 08:00:00] MSG-0001: 알 수 없는 수신자 '사용자' (agents.conf에 없음)") == {}
got = {k: [(x["to"], x["state"]) for x in v] for k, v in server.parse_relay(RELAY).items()}
assert got == {"MSG-0001": [("code1", "sent")], "MSG-0002": [("code2", "failed")],
               "MSG-0003": [(None, "held")], "MSG-0004": [("ghost", "unknown")]}, got

assert server.parse_attn(["MSG-0003: a: b", "MSG-0003: c", "그 밖의 줄"]) == {"MSG-0003": ["a: b", "c"]}
assert server.epoch("2026-01-02 03:04") and server.epoch("") is None and server.epoch("어제") is None

state_cases = [
    ("trust", ["Trust this folder?", "", "❯ No, exit", "  Yes, I trust this folder", "", "enter to confirm · esc to cancel"],
     [], ("waiting", "직접 확인 필요")),
    ("actual-height trust", ["────────────────────", " Trust this folder?", "",
                              " /tmp/fixture", "", " Files here can run code without asking. Learn more", "",
                              " ❯ No, exit", "   Yes, I trust this folder", "", " enter to confirm · esc to cancel"],
     [], ("waiting", "직접 확인 필요")),
    ("permission", ["Do you want to proceed?", "", "❯ 1. Yes", "  2. No", "", "Esc to cancel"],
     [], ("waiting", "직접 확인 필요")),
    ("prompt", ["────────────────────────", "❯\xa0", "────────────────────────", "  ⏵⏵ bypass permissions on (shift+tab to cycle)"],
     [], ("idle", "쉬는 중")),
    ("prompt with mail", ["❯", "────────────", "  bypass permissions on (shift+tab to cycle)"],
     ["mail"], ("waiting", "처리할 메일 있음")),
    ("explicit work", ["✻ Thinking…", "esc to interrupt", "────────", "❯ "],
     [], ("busy", "작업 중")),
    ("activity fallback", ["Ordinary output"], [], ("busy", "작업 중")),
    ("historical trust prompt", ["Trust this folder?", "❯ No, exit", "Yes, I trust this folder", "enter to confirm · esc to cancel",
                                  "Ready", "────────", "❯ ", "────────", "  bypass permissions on"],
     [], ("idle", "쉬는 중")),
]
class NoUsageStub:
    def get(self):
        return {}


# 본문 맨 앞의 제목·요약 줄만 읽고, 본문은 그대로 둔다
def shown_as(body):
    m = server.parse_inbox(f"## MSG-0001\nFrom: a\nTo: b\nSubject: s\nTime: t\n\n{body}\n\n---\n")[0]
    assert m["body"] == body and m["subject"] == "s"
    return m["display_title"], m["display_summary"]


assert shown_as("제목: 가 \n요약: 나\n\n본문") == ("가", "나")
assert shown_as("요약: 나\n본문\n제목: 중간") == (None, "나")
assert shown_as("본문\n제목: 중간") == (None, None)
assert shown_as("제목:\n요약:   \n본문") == (None, None)

# 지시 변경과 업무 상태
def box(*mails):
    """(from, to, 본문, reply_to) -> {id: 스레드}. id는 순서대로 MSG-0001부터."""
    text = "".join(f"## MSG-{i:04d}\nFrom: {a}\nTo: {b}\n" + (f"Reply-To: MSG-{r:04d}\n" if r else "Subject: s\n") + f"Time: t\n\n{body}\n\n---\n"
                   for i, (a, b, body, r) in enumerate(mails, 1))
    return {t["id"][-1]: t for t in server.build_threads(server.parse_inbox(text), ["main", "code1", "code2"])}


first = ("code1", "code2", "일", None)
for line, state, to in (("대체: MSG-0001", "대체됨", None), ("취소: MSG-0001", "취소됨", None), ("담당 변경: MSG-0001 → code1", "담당 변경됨", "code1")):
    t = box(first, ("main", "code1", f"제목: 새\n{line}\n\n본문", None))
    assert t["1"]["work"] == {"state": state, "by": "MSG-0002", "to": to} and t["2"]["changes"] == ["MSG-0001"]
    assert t["1"]["status"] == "open" and t["1"]["missing"] == ["code2"]
assert box(first, ("code1", "code2", "취소: MSG-0001", None))["1"]["work"]["state"] == "취소됨"   # 원래 발신자
t = box(("main", "code1", "제목: 새\n답장: 불필요\n\n본문", None), ("code1", "main", "답장: 불필요", 1))   # 보낸 이가 적었을 때만 답장을 기다리지 않는다
assert t["1"]["work"]["state"] == "안내" and not agent_team.waiting(t["1"]) and "답장이 아닌" in t["1"]["replies"][0]["ignored"][0]["reason"]
for sender, line, reason in (("main", "답장: 나중에", "불필요만"), ("code2", "취소: MSG-0001", "main"), ("main", "취소: MSG-0002", "앞선"), ("main", "취소: MSG-0009", "없습니다"),
                             ("main", "담당 변경: MSG-0001 → code2", "받는 사람"), ("main", "업무: 완료", "답장에만")):
    t = box(first, (sender, "code1", line, None))
    assert t["1"]["work"]["state"] == "미확인" and reason in t["2"]["ignored"][0]["reason"], line
assert box(first, ("main", "code1", "취소: MSG-0001", None), ("main", "code1", "대체: MSG-0001", None))["1"]["work"] == {"state": "대체됨", "by": "MSG-0003", "to": None}
assert box(first, ("code2", "code1", "업무: 막힘\n\n본문", 1))["1"]["work"]["state"] == "막힘"
assert box(first, ("code2", "code1", "업무: 완료", 1), ("main", "code2", "취소: MSG-0001", None))["1"]["work"]["state"] == "취소됨"
plain = box(first, ("code2", "code1", "답", 1))["1"]
assert plain["work"] == {"state": "미확인", "by": None, "to": None} and plain["status"] == "done" and plain["changes"] == []
with tempfile.TemporaryDirectory() as tmp:
    for name, extra, count in (("old", "", 1), ("cut", "## MSG-0002\nFrom: main\nTo: main\nSubject: c\nTime: t\n\n취소: MSG-0001\n\n---\n", 1)):
        maildir = Path(tmp) / name
        maildir.mkdir()
        (maildir / "agents.conf").write_text("main:claude:m\ncode1:claude:m\n")
        (maildir / "inbox.md").write_text("## MSG-0001\nFrom: main\nTo: code1\nSubject: 일\nTime: t\n\n본문\n\n---\n" + extra)
        state = server.snapshot(Path(tmp), name, maildir, NoUsageStub())
        shown = server.overview((Path(tmp), name, maildir))["threads"]
        code1 = state["agents"][1]
        # 취소 뒤에는 취소를 알린 메일만 답장을 기다린다
        assert state["thread_counts"]["open"] == count and [x["id"] for x in shown] == (["MSG-0001"] if not extra else ["MSG-0002"])
        assert [p["id"] for p in code1["pending"]] == ([] if extra else ["MSG-0001"]), name

# 역할과 팀장은 파일에 적힌 것만 쓰고, 팀장 읽기는 lead.py와 같은 기준이다
import lead
with tempfile.TemporaryDirectory() as tmp:
    maildir = Path(tmp)
    (maildir / "agents.conf").write_text("main:claude:m\ncode1:claude:m\n")
    (maildir / "roles").mkdir()
    (maildir / "roles/code1.md").write_text("# code1\n  기본 역할: 들여쓴 줄\n기본 역할: 개발 \n\n## 역할 / 목적\n\n- 구현\n\n## 다음\n\n제외\n")
    (maildir / "roles/main.md").write_text("기본 역할:\n## 역할 / 목적\n")
    agents = lambda: server.snapshot(maildir, "t", maildir, NoUsageStub())["agents"]
    assert [(a["role"], a["duties"], a["is_lead"], a["wait_reason"]) for a in agents()] == [(None, None, None, None), ("개발", "- 구현", None, None)]
    for text in ('{"lead": "code1", "term": 1}', '{"lead": "code1"}', '{"lead": 1, "term": 1}', "[]", "깨짐"):
        (maildir / "lead.json").write_text(text)
        data = lead.load(maildir)
        assert (agent_team.lead_data(maildir) or {}).get("lead") == (data["lead"] if data else None), text
    (maildir / "lead.json").write_text('{"lead": "code1", "term": 1}')
    assert [a["is_lead"] for a in agents()] == [False, True]
asked = [{"to": ["a", "b"]}, {"to": ["a"]}]
assert agent_team.wait_reason("idle", "쉬는 중", asked) == "a, b의 답장 대기"
assert agent_team.wait_reason("waiting", "직접 확인 필요", asked) == "승인 대기"
assert agent_team.wait_reason("limit", "한도 소진", []) == "한도 소진"
assert [agent_team.wait_reason(s, l, asked) for s, l in (("busy", "작업 중"), ("off", "꺼짐"), ("waiting", "처리할 메일 있음"))] == [None] * 3
assert agent_team.wait_reason("idle", "쉬는 중", []) is None

# 진행 중이거나 막혔다고 답한 업무는 배정된 업무에 남고, 바뀐 지시의 전달 실패는 사람이 볼 일에서 빠진다
with tempfile.TemporaryDirectory() as tmp:
    maildir = Path(tmp)
    (maildir / "agents.conf").write_text("main:claude:m\ncode1:claude:m\n")
    (maildir / "NEEDS_ATTN").write_text("MSG-0001: 실패\nMSG-0002: 실패\n")
    mail_text = lambda i, a, b, body, head="Subject: s": f"## MSG-{i:04d}\nFrom: {a}\nTo: {b}\n{head}\nTime: t\n\n{body}\n\n---\n"
    (maildir / "inbox.md").write_text(mail_text(1, "main", "code1", "일") + mail_text(2, "main", "code1", "일") + mail_text(3, "main", "main", "취소: MSG-0001")
                                      + mail_text(4, "code1", "main", "업무: 막힘", "Reply-To: MSG-0002"))
    state = server.snapshot(maildir, "t", maildir, NoUsageStub())
    assert [(p["id"], p["work"]) for p in state["agents"][1]["pending"]] == [("MSG-0002", "막힘")]
    assert state["needs_attn"] == ["MSG-0002: 실패"]

for name, lines, pending, expected in state_cases:
    assert server.agent_state({"cli": "claude"}, 99, lines, pending, {}, 100) == expected, name
assert server.agent_state({"cli": "codex"}, 99, ["❯ "], [], {}, 100) == ("busy", "작업 중")
assert server.agent_state({"cli": "claude"}, None, [], [], {}, 100) == ("off", "꺼짐")
# 창에 막힘: Claude의 선택 창은 "esc to cancel" 때문에 작업 중으로 보이지만 input_block은 잡는다
from core.activity import input_block
picker = "─" * 20 + "\n 어떤 방식으로 할까요?\n ❯ 1. 가\n   2. 나\n\n Enter to select · ↑/↓ to navigate · Esc to cancel"
assert server.agent_state({"cli": "claude"}, 50, picker.split("\n"), [], {}, 100) == ("busy", "작업 중")
box = lambda text: "─" * 20 + f"\n❯ {text}\n" + "─" * 20
block = lambda screen, act=50, lines=None, state="busy", label="작업 중": (input_block("claude", state, label, act, (screen or "").split("\n") if lines is None else lines, lambda: screen, 100) or {}).get("kind")
assert [block(picker), block(box("쓰던 글")), block(box("")), block(picker, act=99), block(picker, act=None)] == ["unknown", "typed", None, None, None]
assert block(box("") + "\n esc to interrupt") is None and block(picker, lines=["✻ 생각 중 (esc to interrupt)"]) is None
assert block("", state="idle", label="쉬는 중", lines=[]) == "unknown" and block(None, state="waiting", label="직접 확인 필요") == "approval"
assert server.agent_state({"cli": "claude"}, 99, [], [], {"claude": {"windows": [{"pct": 100}]}}, 100) == ("limit", "한도 소진")
assert server.agent_state({"cli": "claude"}, 99, [], [], {"claude": {"windows": [{"pct": 100, "resets": 101}]}}, 100)[0] == "limit"
assert server.agent_state({"cli": "claude"}, 99, [], [], {"claude": {"windows": [{"pct": 100, "resets": 100}]}}, 100)[0] != "limit"
# 메일함이 사라지거나 막힌 팀은 "확인할 항목 없음"이 아니라 오류다. 아직 메일이 없는 새 팀은 오류가 아니다
with tempfile.TemporaryDirectory() as tmp:
    box = Path(tmp) / ".agent-mail"
    assert server.overview((tmp, "t", box))["error"] == "메일함을 읽지 못했습니다"
    box.mkdir()
    assert "error" not in server.overview((tmp, "t", box))
    (box / "inbox.md").write_text("")
    (box / "inbox.md").chmod(0)
    if not os.access(box / "inbox.md", os.R_OK):   # root는 권한을 무시한다
        assert server.overview((tmp, "t", box))["error"]

codex_approval = ["Would you like to run the following command?", "$ git status", "", "❯ 1. Yes, proceed", "  2. No, and tell Codex what to do differently", "Esc to cancel"]
assert agent_team.codex_approval(codex_approval)
assert server.agent_state({"cli": "codex"}, 99, codex_approval, [], {}, 100) == ("waiting", "직접 확인 필요")
assert not agent_team.codex_approval(["Would you like to run the following command?", "$ git status", "❯ "])
assert not agent_team.codex_approval(["Would you like to run the following command?", "1. Yes", "Esc to cancel", "Command finished", "❯ "])
assert not agent_team.codex_approval(["❯ ", "  bypass approvals on"])

clock, calls = [0.0], []
issues_json = json.dumps([
    {"number": 13, "title": "결정이 필요한 변경", "url": "https://github.com/acme/demo/issues/13", "labels": [{"name": "결정 필요"}], "updatedAt": "2026-01-02T00:00:00Z"},
    {"number": 14, "title": "외부 링크 제외", "url": "https://example.com/issues/14", "labels": [{"name": "결정 필요"}]},
    {"number": 15, "title": "일반 이슈 제외", "url": "https://github.com/acme/demo/issues/15", "labels": [{"name": "bug"}]},
    {"number": 16, "title": "잘못된 포트 제외", "url": "https://github.com:bad/acme/demo/issues/16", "labels": [{"name": "결정 필요"}]},
])

def gh_ok(argv, *, cwd, timeout, text, capture_output, env=None):
    if argv == ["git", "remote", "-v"]:
        return subprocess.CompletedProcess(argv, 0, "origin\thttps://github.com/acme/demo.git (fetch)\n", "")
    calls.append((argv, cwd, timeout))
    return subprocess.CompletedProcess(argv, 0, issues_json, "")

repo_clock = repo_module.IssueCache(run=gh_ok, clock=lambda: clock[0])
got = repo_clock.get(Path("/tmp/demo"))
assert [i["number"] for i in got["issues"]] == [13] and got["error"] is None, got
assert "updatedAt" in calls[0][0][calls[0][0].index("--json") + 1] and got["issues"][0]["updated_at"] == "2026-01-02T00:00:00Z"   # 댓글이나 다시 열기로 바뀐 이슈를 안 읽음으로 돌린다
assert repo_clock.get(Path("/tmp/demo")) == got and len(calls) == 1
assert "--state" in calls[0][0] and "open" in calls[0][0] and "결정 필요" in calls[0][0]
assert calls[0][1] == str(Path("/tmp/demo").resolve()) and calls[0][2] == 8
clock[0] = 60
repo_clock.get(Path("/tmp/demo"))
assert len(calls) == 2

empty_calls = []
def gh_empty(argv, **kwargs):
    if argv == ["git", "remote", "-v"]:
        return subprocess.CompletedProcess(argv, 0, "origin\thttps://github.com/acme/demo.git (fetch)\n", "")
    empty_calls.append(argv)
    return subprocess.CompletedProcess(argv, 0, "[]", "")

empty_cache = repo_module.IssueCache(run=gh_empty, clock=lambda: clock[0])
assert empty_cache.get(Path("/tmp/empty")) == {"issues": [], "error": None, "status": "connected"}
assert empty_cache.get(Path("/tmp/empty")) == {"issues": [], "error": None, "status": "connected"} and len(empty_calls) == 1

concurrent_calls = []
def gh_slow(argv, **kwargs):
    if argv == ["git", "remote", "-v"]:
        return subprocess.CompletedProcess(argv, 0, "origin\thttps://github.com/acme/demo.git (fetch)\n", "")
    concurrent_calls.append(argv)
    time.sleep(0.02)
    return subprocess.CompletedProcess(argv, 0, "[]", "")

concurrent_cache = repo_module.IssueCache(run=gh_slow)
workers = [threading.Thread(target=concurrent_cache.get, args=(Path("/tmp/shared"),)) for _ in range(6)]
for worker in workers: worker.start()
for worker in workers: worker.join()
assert len(concurrent_calls) == 1

failure_calls = []
def gh_fail(argv, **kwargs):
    if argv == ["git", "remote", "-v"]:
        return subprocess.CompletedProcess(argv, 0, "origin\thttps://github.com/acme/demo.git (fetch)\n", "")
    failure_calls.append(argv)
    return subprocess.CompletedProcess(argv, 1, "", "authentication required")

failed_cache = repo_module.IssueCache(run=gh_fail, clock=lambda: clock[0])
failed = failed_cache.get(Path("/tmp/no-auth"))
assert failed["error"] and failed_cache.get(Path("/tmp/no-auth")) == failed and len(failure_calls) == 1

# R2 repo reads use fixed argv, registered-repo cwd, output caps and a timeout; errors stay unavailable.
repo_calls = []
all_issues = json.dumps([
    {"number": 31, "title": "열린", "url": "https://github.com/acme/demo/issues/31", "state": "OPEN",
     "createdAt": "2026-12-20T01:00:00Z", "body": "body"},
    {"number": 32, "title": "닫힌", "url": "https://github.com/acme/demo/issues/32", "state": "CLOSED",
     "createdAt": "2026-12-19T01:00:00Z", "closedAt": "2026-12-20T02:00:00Z", "body": "body"},
])
def issue_status_ok(argv, **kwargs):
    if argv == ["git", "remote", "-v"]:
        return subprocess.CompletedProcess(argv, 0, "origin\tgit@github.com:acme/demo.git (fetch)\n", "")
    repo_calls.append((argv, kwargs))
    return subprocess.CompletedProcess(argv, 0, all_issues, "")
issue_result = repo_module.issue_status(Path("/tmp/registered"), timeout=5, run=issue_status_ok)
assert [x["state"] for x in issue_result["issues"]] == ["OPEN", "CLOSED"]
assert issue_result["issues"][1]["closed_at"] == "2026-12-20T02:00:00Z"
assert "--state" in repo_calls[0][0] and "all" in repo_calls[0][0] and "--label" not in repo_calls[0][0]
assert repo_calls[0][1]["cwd"] == str(Path("/tmp/registered").resolve()) and repo_calls[0][1]["timeout"] == 5
def commit_log_ok(argv, **kwargs):
    repo_calls.append((argv, kwargs))
    return subprocess.CompletedProcess(argv, 0, "abcdef012345\t2026-12-20T01:00:00+00:00\tfixture\n", "")
commit_result = repo_module.commit_activity(Path("/tmp/registered"), timeout=4, run=commit_log_ok)
assert commit_result["items"][0]["hash"] == "abcdef012345"
assert "--format=%H%x09%aI%x09%s" in repo_calls[-1][0] and repo_calls[-1][1]["timeout"] == 4
def issue_timeout(argv, **kwargs):
    raise subprocess.TimeoutExpired(argv, kwargs["timeout"])
assert repo_module.issue_status(Path("/tmp/registered"), run=issue_timeout)["error"]

# Repositories without a GitHub remote are quietly disconnected; real GitHub lookup failures stay errors.
remote_calls = []
def remote_result(stdout="", returncode=0, stderr="", gh_stderr=""):
    def run(argv, **kwargs):
        remote_calls.append((argv, kwargs))
        if argv != ["git", "remote", "-v"]:
            return subprocess.CompletedProcess(argv, 1 if gh_stderr else 0, "[]", gh_stderr)
        return subprocess.CompletedProcess(argv, returncode, stdout, stderr)
    return run
no_remote = repo_module.issue_status(Path("/tmp/registered"), run=remote_result())
assert no_remote["status"] == "no_remote" and no_remote["issues"] == [] and no_remote["error"] is None
assert remote_calls[-1][0] == ["git", "remote", "-v"] and remote_calls[-1][1]["env"]["LC_ALL"] == "C"
non_github = repo_module.issue_status(Path("/tmp/registered"), run=remote_result(
    "origin\thttps://example.com/acme/demo.git (fetch)\n", gh_stderr="none of the git remotes configured for this repository point to a known GitHub host"))
assert non_github["status"] == "not_connected" and non_github["error"] is None
remote_failure = repo_module.issue_status(Path("/tmp/registered"), run=remote_result(returncode=128, stderr="fatal: not a git repository"))
assert remote_failure["status"] == "no_repo" and remote_failure["error"] is None
remote_error = repo_module.issue_status(Path("/tmp/registered"), run=remote_result(returncode=128, stderr="fatal: detected dubious ownership"))
assert remote_error["status"] == "error" and remote_error["error"]
github = repo_module.issue_status(Path("/tmp/registered"), run=remote_result("origin\tgit@work-alias:acme/demo.git (fetch)\n"))
assert github["status"] == "connected" and github["error"] is None
assert remote_calls[-1][0][0:2] == ["gh", "issue"]
def gh_missing(argv, **kwargs):
    if argv == ["git", "remote", "-v"]:
        return subprocess.CompletedProcess(argv, 0, "origin\thttps://github.com/acme/demo.git (fetch)\n", "")
    raise FileNotFoundError()
gh_missing = repo_module.issue_status(Path("/tmp/registered"), run=gh_missing)
assert gh_missing["status"] == "error" and gh_missing["error"]

# 저장소 없음, 로컬만, 원격 있음, 실제 오류를 서로 다른 값으로 나눈다 (진짜 git, 임시 폴더)
with tempfile.TemporaryDirectory() as tmp:
    where = Path(tmp)
    def git(*argv):
        subprocess.run(["git", "-c", "user.name=t", "-c", "user.email=t@example.com", *argv], cwd=where, check=True, capture_output=True)
    assert repo_module.git_info(where) == {"status": "no_repo"}
    assert repo_module.commit_activity(where) == {"items": [], "error": None, "status": "no_repo"}
    git("init", "-b", "work")
    assert repo_module.git_info(where) == {"status": "no_remote", "branch": "work", "changed": 0, "last_commit": None}
    assert repo_module.commit_activity(where)["error"] is None   # 아직 커밋이 없는 것은 오류가 아니다
    (where / "a").write_text("1")
    git("add", "a")
    git("commit", "-m", "첫 커밋")
    (where / "a").write_text("2")
    (where / "b").write_text("1")
    local = repo_module.git_info(where)
    assert (local["branch"], local["changed"], local["last_commit"]["subject"]) == ("work", 2, "첫 커밋")
    git("remote", "add", "origin", "https://github.com/acme/demo.git")
    assert repo_module.git_info(where) == {"status": "connected"}
    (where / ".git/config").write_text("[broken")
    assert repo_module.git_info(where) == {"status": "error"} and repo_module.commit_activity(where)["error"]

assert server.static_file("/") == server.HERE / "index.html"
assert server.static_file("/views/overview.js") == server.HERE / "views/overview.js"
assert server.static_file("/views/settings.js") == server.HERE / "views/settings.js"
assert server.static_file("/static/icons/mail.svg") == server.HERE / "static/icons/mail.svg"
for bad in ("/static", "/static/../server.py", "/server.py", "/vendor", "/vendor/../server.py", "/vendor/../app.js", "/../README.md", "//etc/passwd", "/design-ref/ui-reference/app.js"):
    assert server.static_file(bad) is None, bad

# 한도 조회: 429면 10분부터 두 배씩(최대 1시간) 쉬고, 성공하면 5분 동안 다시 묻지 않는다. 팀이 여럿이어도 한 번만 묻는다.
with tempfile.TemporaryDirectory() as tmp:
    home = Path(tmp)
    (home / ".claude").mkdir()
    (home / ".claude/.credentials.json").write_text('{"claudeAiOauth": {"accessToken": "x"}}')
    old_home, os.environ["HOME"] = os.environ.get("HOME"), tmp
    clock, calls, reply = [0.0], [], [None]
    fake_time = types.SimpleNamespace(time=lambda: clock[0])

    def fake_http(url, headers, timeout=15):
        calls.append(clock[0])
        if isinstance(reply[0], Exception):
            raise reply[0]
        return reply[0]

    def too_many(retry=None):
        return urllib.error.HTTPError("u", 429, "Too Many Requests", {"Retry-After": retry} if retry else {}, None)

    mods = [server.Usage(server.HERE.parent, f"t{i}", home / f"mail{i}").mod for i in range(2)]
    for m in mods:
        m.http_json, m.time, m.CACHE = fake_http, fake_time, home / f"{id(m)}.json"
    real_time, limit_module.time, limit_module.LIMITS = limit_module.time, fake_time, limit_module.Limits()
    real_agy, limit_module.AGY_LIMITS, limit_module.subprocess = limit_module.AGY_LIMITS, limit_module.Limits(), types.SimpleNamespace(
        run=lambda *a, **k: (_ for _ in ()).throw(FileNotFoundError()), DEVNULL=subprocess.DEVNULL)   # 실제 agy를 부르지 않는다
    try:
        def at(t):
            clock[0] = t
            return limit_module.LIMITS.get(mods[0])["claude"]

        reply[0] = too_many()
        for t, n in ((0, 1), (599, 1), (600, 2), (1799, 2), (1800, 3), (4200, 4), (7799, 4), (7800, 5), (11399, 5)):
            got = at(t)
            assert len(calls) == n and got["error"] == "조회 제한 중", (t, calls, got)
        assert got["retry_at"] == 11400   # 10, 20, 40, 60, 60분
        reply[0] = {"five_hour": {"utilization": 10, "resets_at": None}}
        assert at(11400)["windows"][0]["pct"] == 10 and len(calls) == 6
        reply[0] = too_many("120")
        assert at(11699)["stale"] is False and len(calls) == 6
        got = at(11700)
        assert len(calls) == 7 and got["stale"] and got["at"] == 11400 and got["retry_at"] == 11820, got
        at(11819)
        assert len(calls) == 7
        stale, = [x for x in limit_module.control_center_usage([("/r", "t", None, type("U", (), {"mod": mods[0], "get_local": lambda self: {"tokens": {}}})())])["providers"] if x["id"] == "claude"]
        assert (stale["status"], stale["error"], stale["observed_at"], stale["retry_at"]) == ("stale", "조회 제한 중", 11400, 11820), stale
        assert len(calls) == 7
        reply[0] = urllib.error.URLError("down")
        assert at(11820)["retry_at"] == 11820 + 1200 and len(calls) == 8   # 백오프는 Retry-After와 따로 늘어난다

        # 팀 두 개가 같은 결과를 쓴다
        limit_module.LIMITS, reply[0] = limit_module.Limits(), {"five_hour": {"utilization": 1, "resets_at": None}}
        n = len(calls)
        assert limit_module.LIMITS.get(mods[0]) == limit_module.LIMITS.get(mods[1]) and len(calls) == n + 1

        # usage.py 단독 실행(tmux usage 창)도 429면 10분 동안 다시 묻지 않는다
        reply[0], n = too_many(), len(calls)
        for t, k in ((20000, 1), (20030, 1), (20599, 1), (20600, 2)):
            clock[0] = t
            assert mods[0].live_limits()[0]["claude"].startswith("조회 제한 중") and len(calls) == n + k, (t, calls)

        # Codex가 사용률을 주지 않은 창은 0%로 지어내지 않고 빼며, 실제 0%는 남긴다 (#18). /api/usage까지 그대로 간다
        (home / ".codex").mkdir()
        (home / ".codex/auth.json").write_text('{"tokens": {"access_token": "x"}}')
        (home / ".claude/.credentials.json").unlink()

        def quota(primary, secondary):
            return {"plan_type": "plus", "rate_limit": {"primary_window": primary, "secondary_window": secondary}}

        five, week = {"limit_window_seconds": 18000, "reset_at": 30000}, {"limit_window_seconds": 604800, "reset_at": 90000}
        for primary, secondary, windows in (
                (five, {**week, "used_percent": 0}, {"7일": (0, 90000)}),
                ({**five, "used_percent": 0}, {**week, "used_percent": None}, {"5시간": (0, 30000)}),
                ({**five, "used_percent": 12.5}, None, {"5시간": (12.5, 30000)}),
                (five, week, {})):
            reply[0] = quota(primary, secondary)
            assert mods[0].codex_limits() == {"_plan": "plus", **windows}, (primary, secondary)

        reply[0], limit_module.LIMITS = quota(five, {**week, "used_percent": 0}), limit_module.Limits()
        # Codex의 입력에는 캐시 읽기가 이미 들어 있어 합계에 다시 더하지 않는다. 다른 저장소의 로그는 섞이지 않는다
        repo, logs = home.resolve() / "repo", home / ".codex/sessions/2026/12/22"
        mail = repo / ".agent-mail"
        for d in (mail, logs):
            d.mkdir(parents=True)
        (mail / "agents.conf").write_text("code1:codex:m\n")
        stamp = datetime.now().astimezone().isoformat()
        for name, cwd, used in (("mine", repo, (100, 10, 30)), ("other", home / "other", (7000, 7000, 7000))):
            (logs / f"rollout-{name}.jsonl").write_text("\n".join(json.dumps({"timestamp": stamp, "payload": x}, ensure_ascii=False) for x in (
                {"cwd": str(cwd)}, {"text": "# code1 역할 정의"},
                {"thread_token_usage": dict(zip(("input_tokens", "output_tokens", "cached_input_tokens"), used)), "response_id": "x",
                 "usage": dict(zip(("input_tokens", "output_tokens", "cached_input_tokens"), used))})) + "\n")
        usage = server.Usage(repo, "u", mail, server.HERE.parent / "scripts/agent-team")
        usage.mod.http_json = fake_http
        srv = server.ThreadingHTTPServer(("127.0.0.1", 0), server.make_handler({"u": (repo, "u", mail, usage)}))
        threading.Thread(target=srv.serve_forever, daemon=True).start()
        n = len(calls)
        for _ in range(2):   # 다시 열어도 새로 조회하지 않는다
            with urllib.request.urlopen(f"http://127.0.0.1:{srv.server_port}/api/usage") as r:
                answer = json.load(r)
                shown = {x["id"]: x for x in answer["providers"]}
        srv.shutdown()
        srv.server_close()
        assert len(calls) == n + 1, calls
        assert shown["codex"]["status"] == "connected" and shown["codex"]["windows"] == [{"label": "7일", "pct": 0, "resets": 90000}], shown["codex"]
        # 막대그래프의 값: usage.py가 찾은 이름과 폴더로 이 저장소의 것만 센다
        row, = answer["history"]["agents"]
        assert (row["repo_name"], row["agent"], row["cli"], row["today"]["total"], row["week"]["replies"]) == ("repo", "code1", "codex", 110, 1), answer["history"]
        # 토큰 기록이 없는 로그를 "0 토큰"으로 보이지 않는다
        usage.get_local = lambda: {"tokens": {"code1": dict.fromkeys(("inp", "out", "cache_r", "cache_w"), 0)}}
        nothing = {x["id"]: x for x in limit_module.control_center_usage([(repo, "u", mail, usage)])["providers"]}
        assert nothing["codex"]["token_usage"]["status"] == "no_data" and nothing["codex"]["token_usage"]["entries"] == []
        entry, = shown["codex"]["token_usage"]["entries"]
        assert (entry["repo_name"], entry["teams"]) == ("repo", ["u"])
        assert [entry[k] for k in ("input_tokens", "output_tokens", "cache_read_tokens", "total_tokens")] == [100, 10, 30, 110], entry
        assert shown["claude"]["status"] == "not_connected" and shown["claude"]["windows"] == []
        for name in ("gemini",):
            assert shown[name]["status"] == "unverified" and shown[name]["windows"] == [] and shown[name]["token_usage"]["entries"] == []
    finally:

        # Antigravity: 고정 명령 하나를 5분에 한 번만 부르고, 묶음마다 사용 %로 바꾼다. 초기화 시각은 없으면 비운다
        agy_calls, agy_reply = [], [None]

        def agy_run(argv, **options):
            agy_calls.append((argv, options))
            if isinstance(agy_reply[0], Exception):
                raise agy_reply[0]
            return subprocess.CompletedProcess(argv, *agy_reply[0])

        def antigravity(t):
            clock[0] = t
            return next(x for x in limit_module.control_center_usage([])["providers"] if x["id"] == "antigravity")

        limit_module.subprocess.run = agy_run
        terminal = """Quota:
Gemini Models          Weekly Limit Remaining     100%  2026-01-09 02:17 KST
Gemini Models          Five Hour Limit Remaining  98.5%  2026-01-02 07:17 KST
Claude and GPT models  Weekly Limit Remaining     100%
Claude and GPT models  Five Hour Limit Remaining  0%
"""
        piped = ("Gemini Models\tWeekly Limit Remaining\t100%\t2026-01-08T17:17:00Z\n"
                 "Gemini Models\tFive Hour Limit Remaining\t98.5%\t2026-01-01T22:17:00Z\n"
                 "Claude and GPT models\tWeekly Limit Remaining\t100%\t\nClaude and GPT models\tFive Hour Limit Remaining\t0%\t\n")
        assert limit_module.parse_agy_usage(terminal) == limit_module.parse_agy_usage(piped) == {
            ("Gemini Models", "7일"): (0, 1767892620), ("Gemini Models", "5시간"): (1.5, 1767305820),
            ("Claude and GPT models", "7일"): (0, None), ("Claude and GPT models", "5시간"): (100, None)}
        assert limit_module.agy_reset("2026-01-02 07:17 XYZ") is None   # 모르는 시간대는 지어내지 않는다
        for i, (answer, status) in enumerate((
                (FileNotFoundError(), "not_connected"), (subprocess.TimeoutExpired("agy", 15), "unavailable"),
                ((1, "", "Error: Please sign in to view account usage."), "not_connected"),
                ((1, "", "unknown command"), "unavailable"), ((0, "", ""), "unavailable"))):
            limit_module.AGY_LIMITS, agy_reply[0] = limit_module.Limits(), answer
            got = antigravity(50000)
            assert (got["status"], got["windows"], got["observed_at"]) == (status, [], None), (answer, got)
            assert len(agy_calls) == i + 1 and antigravity(50599)["status"] == status and len(agy_calls) == i + 1   # 실패하면 10분 쉰다
        limit_module.AGY_LIMITS, agy_reply[0], agy_calls[:] = limit_module.Limits(), (0, piped, ""), []
        got = antigravity(60000)
        assert (got["status"], got["observed_at"]) == ("connected", 60000)
        assert [(w["group"], w["label"], w["pct"]) for w in got["windows"]] == [
            ("Gemini Models", "5시간", 1.5), ("Claude and GPT models", "5시간", 100), ("Gemini Models", "7일", 0), ("Claude and GPT models", "7일", 0)]
        antigravity(60299)
        assert len(agy_calls) == 1 and agy_calls[0][0] == ["agy", "usage"] and agy_calls[0][1]["timeout"] == 15 and not agy_calls[0][1].get("shell")
        agy_reply[0] = subprocess.TimeoutExpired("agy", 15)
        got = antigravity(60300)
        assert len(agy_calls) == 2 and (got["status"], got["observed_at"], got["retry_at"]) == ("stale", 60000, 60900)
        # 한 묶음이 소진돼도 팀원 상태를 정하는 limits에는 들어가지 않는다
        assert set(limit_module.LIMITS.get(mods[0])) == {"claude", "codex"}
        limit_module.time, limit_module.LIMITS, limit_module.AGY_LIMITS, limit_module.subprocess = real_time, limit_module.Limits(), real_agy, subprocess
        if old_home is not None:
            os.environ["HOME"] = old_home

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

    def serve(teams, issue_cache=None, repo_reader=None, issue_status_reader=None):
        srv = server.ThreadingHTTPServer(("127.0.0.1", 0), server.make_handler(
            {k: (*t, NoUsage()) for k, t in teams.items()}, issue_cache, repo_reader, issue_status_reader))
        threading.Thread(target=srv.serve_forever, daemon=True).start()

        def get(path):
            try:
                with urllib.request.urlopen(f"http://127.0.0.1:{srv.server_port}{path}") as r:
                    return r.status, json.load(r)
            except urllib.error.HTTPError as e:
                return e.code, json.load(e)
        get.port = srv.server_port
        return get

    get = serve(teams)
    cards = get("/api/projects")[1]["projects"]
    assert [(c["team"], c["agents"], c["busy"], c["open"], c["needs_attn"]) for c in cards] == [("alpha", 2, 0, 1, 1), ("베타 1", 2, 0, 1, 0)], cards
    a, b = get("/api/state?team=alpha")[1], get("/api/state?team=%EB%B2%A0%ED%83%80%201")[1]
    assert [t["subject"] for t in a["threads"]] == ["A의 일"] and [t["subject"] for t in b["threads"]] == ["B의 일"]
    assert a["threads"][0]["attn"] == ["이유"] and b["threads"][0]["attn"] == [] and b["needs_attn"] == []
    assert get("/api/state")[0] == 400 and get("/api/state?team=ghost")[0] == 404
    # 예전부터 있던 응답 필드. 늘리는 것은 괜찮고 빼거나 이름을 바꾸면 기존 화면과 링크가 깨진다
    contract = [
        (cards[0], "team repo agents busy limited open needs_attn"),
        (a, "now team repo maildir tmux_ok agents threads thread_counts context relay needs_attn handoff usage"),
        (a["agents"][0], "name cli model session state label last_output tail pending delegated tokens role duties is_lead wait_reason"),
        (a["threads"][0], "id from to subject time body ts attn delivery replies missing status"),
        (get("/api/settings")[1]["projects"][0], "team repo maildir"),
        (get("/api/overview")[1], "now teams attention threads agents scan_errors"),
    ]
    for got_fields, wanted in contract:
        assert set(wanted.split()) <= set(got_fields), set(wanted.split()) - set(got_fields)
    (Path(repos[1]) / ".agent-mail/NEEDS_ATTN").write_text("NEW malformed check line\n")
    overview = get("/api/overview")[1]
    assert [x["team"] for x in overview["teams"]] == ["alpha", "베타 1"]
    assert [(x["team"], x["id"], x["text"]) for x in overview["attention"]] == [("alpha", "MSG-0001", "MSG-0001: 이유"), ("베타 1", None, "NEW malformed check line")]
    assert [(x["team"], x["to"], x["subject"]) for x in overview["threads"]] == [("alpha", ["code1"], "A의 일"), ("베타 1", ["code1"], "B의 일")]
    assert "본문" not in json.dumps(overview) and '"tail"' not in json.dumps(overview)
    assert len({f"{item['team']}:{item['key']}" for item in overview["attention"]}) == 2
    old_overview = server.overview
    def fails_for_beta(team, marks=()):
        if team[1] == "베타 1": raise OSError("fixture read failed")
        return old_overview(team, marks)
    server.overview = fails_for_beta
    try:
        isolated = get("/api/overview")[1]
        assert [x["team"] for x in isolated["teams"] if not x.get("error")] == ["alpha"]
        assert next(x for x in isolated["teams"] if x["team"] == "베타 1")["error"]
    finally:
        server.overview = old_overview
    settings = get("/api/settings")[1]
    assert [(x["team"], x["repo"]) for x in settings["projects"]] == [("alpha", repos[0]), ("베타 1", repos[1])]

    class FakeIssues:
        def __init__(self): self.calls = []
        def get(self, repo):
            self.calls.append(str(repo))
            return {"issues": [{"number": 31, "title": "결정", "url": "https://github.com/a/b/issues/31"}], "error": None}
    fake_issues = FakeIssues()
    same_repo = serve({"alpha": teams["alpha"], "alpha-alt": teams["alpha"]}, fake_issues)
    issue_data = same_repo("/api/issues")[1]["repositories"]
    assert len(issue_data) == 1 and issue_data[0]["teams"] == ["alpha", "alpha-alt"] and len(fake_issues.calls) == 1

    # 실제 분석은 한 번의 팀 스냅샷에서 계산되고, GitHub open/closed와 실제 repo 이벤트를 합친다
    alpha_inbox = Path(repos[0]) / ".agent-mail/inbox.md"
    alpha_original_inbox = alpha_inbox.read_text()
    alpha_inbox.write_text(alpha_original_inbox + """## MSG-0002
From: code1
To: main-claude
Subject: 결정 필요 #31
Time: 2026-01-02 04:04

이 메일은 #31 이슈와 연결됩니다.

---
""")
    issue_rows = [{"number": 31, "title": "열린 이슈", "state": "OPEN", "created_at": "2026-01-02T01:00:00Z", "body": ""},
                  {"number": 32, "title": "닫힌 이슈", "state": "CLOSED", "created_at": "2026-01-01T23:00:00Z",
                   "closed_at": "2026-01-02T02:00:00Z", "body": ""}]
    analysis = serve(teams, repo_reader=lambda repo: {"items": [{"hash": "abcdef012345", "time": "2026-01-02T03:00:00+00:00",
                                                                 "subject": "fixture commit"}], "error": None},
                     issue_status_reader=lambda repo: {"issues": issue_rows, "error": None})
    assert analysis("/api/analysis")[0] == 400 and analysis("/api/analysis?team=ghost")[0] == 404
    report = analysis("/api/analysis?team=alpha")[1]
    assert report["team"] == "alpha" and len(report["datasets"]) == 9
    assert [row["state"] for row in report["datasets"]["issue_status"]["rows"]] == ["열림", "닫힘"]
    assert report["datasets"]["issue_status"]["row_refs"][0] == ["issue:#31", "MSG-0002"]
    timeline = report["datasets"]["timeline_events"]["items"]
    assert {item["type"] for item in timeline} >= {"commit", "issue_open", "issue_close"}
    assert timeline == sorted(timeline, key=lambda item: item["ts"])
    assert all(block["type"] in {"bar_chart", "line_chart", "table", "timeline", "dependency_graph", "diagram"}
               for block in report["blocks"])
    assert analysis("/api/mail?team=alpha&id=MSG-0001")[1]["message"]["subject"] == "A의 일"
    assert analysis("/api/mail?team=%EB%B2%A0%ED%83%80%201&id=MSG-0001")[1]["message"]["subject"] == "B의 일"
    assert analysis("/api/mail?team=alpha&id=../../server.py")[0] == 400
    assert analysis("/api/mail?team=alpha&id=MSG-0099")[0] == 404

    unavailable = serve(teams, repo_reader=lambda repo: {"items": [], "error": "git timeout"},
                        issue_status_reader=lambda repo: {"issues": [], "error": "gh denied"})
    mail_only = unavailable("/api/analysis?team=alpha")[1]
    assert mail_only["availability"]["commits"]["state"] == mail_only["availability"]["issues"]["state"] == "unavailable"
    assert "커밋" not in [series["name"] for series in mail_only["datasets"]["daily_activity"]["series"]]
    assert "issue-status" not in [block["id"] for block in mail_only["blocks"]]
    alpha_inbox.write_text(alpha_original_inbox)
    (Path(repos[1]) / ".agent-mail/NEEDS_ATTN").unlink()

    # 보고서 샘플 스트림: sample, status, 블록을 순서대로, done. 모르는 샘플 이름은 404 (파일 경로로 쓰지 않는다)
    assert get("/api/report/stream?sample=../datasets")[0] == 404
    with urllib.request.urlopen(f"http://127.0.0.1:{get.port}/api/report/stream?sample=invalid&delay=0") as r:
        assert r.headers["Content-Type"].startswith("text/event-stream")
        events = [e.split("\n", 1) for e in r.read().decode().strip().split("\n\n")]
    sample = json.loads((server.SAMPLES / "report-invalid.json").read_text(encoding="utf-8"))
    assert [k for k, _ in events] == ["event: sample", "event: status", *["event: block"] * len(sample["blocks"]), "event: done"]
    assert [json.loads(d[6:])["index"] for k, d in events if k == "event: block"] == list(range(len(sample["blocks"])))
    assert "expected" not in events[0][1]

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
with tempfile.TemporaryDirectory() as tmp:
    root = Path(tmp)
    maildir = root / ".agent-mail"
    maildir.mkdir()
    (maildir / "agents.conf").write_text("")
    (maildir / "inbox.md").write_text("".join(
        f"## MSG-{i:04d}\nFrom: main-gpt\nTo: code1\nSubject: Request {i}\nTime: 2026-12-21 08:00\n\nPrivate body {i}\n\n---\n"
        for i in range(1, 62)))
    old_sessions = agent_team.tmux_sessions
    agent_team.tmux_sessions = lambda: {}
    try:
        usage = types.SimpleNamespace(get=lambda: {})
        normal = agent_team.snapshot(root, root.name, maildir, usage)
        linked = agent_team.snapshot(root, root.name, maildir, usage, "MSG-0061")
        assert "MSG-0061" not in {thread["id"] for thread in normal["threads"]}
        assert "MSG-0061" in {thread["id"] for thread in linked["threads"]}
    finally:
        agent_team.tmux_sessions = old_sessions

with tempfile.TemporaryDirectory() as tmp:
    root = Path(tmp)
    maildir = root / ".agent-mail"
    maildir.mkdir()
    (maildir / "agents.conf").write_text("")
    (maildir / "inbox.md").write_text(
        "## MSG-0001\nFrom: main-gpt\nTo: code1\nSubject: Check\nTime: 2026-12-21 08:00\n\nBody\n\n---\n"
        "## MSG-0002\nFrom: code1\nTo: main-gpt\nReply-To: MSG-0001\nSubject: Reply\nTime: 2026-12-21 08:01\n\nBody\n\n---\n")
    (maildir / "NEEDS_ATTN").write_text("MSG-0002: needs human\n")
    old_sessions = agent_team.tmux_sessions
    agent_team.tmux_sessions = lambda: {}
    try:
        local = agent_team.overview((root, root.name, maildir))
        assert local["attention"] == [{"key": "0", "id": "MSG-0002", "thread": "MSG-0001", "text": "MSG-0002: needs human",
                                   "time": agent_team.parse_inbox((maildir / "inbox.md").read_text())[1]["time"]}] and local["attention"][0]["time"]
    finally:
        agent_team.tmux_sessions = old_sessions

# --repo로 띄운 팀도 자기 폴더의 옛 usage.py가 아니라 이 저장소 것을 쓴다 (#18). 읽을 팀이 없을 때만 pending이다
with tempfile.TemporaryDirectory() as tmp:
    repo = Path(tmp).resolve() / "old"
    (repo / ".agent-mail").mkdir(parents=True)
    (repo / "scripts/agent-team").mkdir(parents=True)
    (repo / "scripts/agent-team/usage.py").write_text("raise SystemExit('옛 사본을 실행했다')")
    started = []

    class FakeServer:
        def __init__(self, address, handler):
            pass

        def serve_forever(self):
            raise KeyboardInterrupt

    def fake_handler(teams, **kwargs):
        started.append(teams)

    real = server.ThreadingHTTPServer, server.make_handler, server.sys.argv
    server.ThreadingHTTPServer, server.make_handler, server.sys.argv = FakeServer, fake_handler, ["server.py", "--repo", str(repo), "--team", "old"]
    try:
        server.main()
    finally:
        server.ThreadingHTTPServer, server.make_handler, server.sys.argv = real
    used = started[0]["old"][3]
    assert used.err is None and Path(used.mod.__file__) == server.HERE.parent / "scripts/agent-team/usage.py", used.err
real, limit_module.LIMITS = limit_module.LIMITS, limit_module.Limits()
try:
    limit_module.AGY_LIMITS.state["antigravity"] = {"value": None, "at": None, "next": float("inf"), "wait": 0, "error": "조회 불가 (FileNotFoundError)"}
    assert [x["status"] for x in limit_module.control_center_usage([])["providers"]] == ["pending", "pending", "not_connected", "unverified"]
finally:
    limit_module.LIMITS = real

# 프로젝트 등록 (#17). 임시 폴더와 주입한 경로만 쓴다
assert server.static_file("/views/projects.js") == server.HERE / "views/projects.js"
assert server.static_file("/modules/projects.py") is None
with tempfile.TemporaryDirectory() as tmp:
    base = Path(tmp).resolve()
    work, scanned, made, conf = base / "work", base / "scanned", base / "made", base / "conf/projects.json"
    for d in ("work/app/inner", "work/.hidden", "work/other", "scanned/found/.agent-mail", "scanned/plain", "made", "secret/x"):
        (base / d).mkdir(parents=True)
    (work / "file.txt").write_text("")
    (work / "out").symlink_to(base / "secret")
    (work / "alias").symlink_to(work / "app")
    now = [1000.0]

    def new_registry():
        return projects_module.Registry(conf, [scanned], made, clock=lambda: now[0])

    def refused(status, fn, *a):
        try:
            fn(*a)
        except projects_module.RegistryError as e:
            assert e.status == status, (e.status, e)
            return e
        raise AssertionError("거부돼야 한다")

    reg = new_registry()
    first = reg.view()
    assert first["projects"] == [] and not conf.exists()   # 읽기만으로는 파일을 만들지 않는다
    assert first["scan_roots"] == [{"path": str(scanned), "confirmed": False, "exists": True}]

    # --scan 경로는 추천의 출처일 뿐이다. 확인하기 전에는 목록도, 추천에 없는 폴더의 등록도 안 된다
    assert reg.candidates()["candidates"] == [{"path": str(scanned / "found"), "name": "found", "teams": ["found"]}]
    refused(403, reg.folders, str(scanned))
    refused(403, reg.register, {"path": str(scanned / "plain")})
    # 범위 밖은 있는 폴더든 없는 폴더든 같은 답이다
    outside = {str(refused(403, reg.register, {"path": str(p)})) for p in (work / "app", base / "secret/x", base / "no-such")}
    assert len(outside) == 1
    for bad in ("work/app", "", None, 3, "/a\0b"):
        refused(400, reg.register, {"path": bad})

    refused(400, reg.add_root, {"path": str(work / "file.txt")})
    for disk in ("/", "//", "/etc/..", "/mnt", "/mnt/c", "/mnt/D/"):
        assert "디스크 전체" in str(refused(400, reg.add_root, {"path": disk})), disk
    reg.add_root({"path": str(work)})
    reg.add_root({"path": str(work) + "/"})
    assert reg.load()["scan_roots"] == [str(work)]
    listing = reg.folders(str(work))
    assert [(f["name"], f["path"]) for f in listing["folders"]] == [("alias", str(work / "app")), ("app", str(work / "app")), ("other", str(work / "other"))]
    assert reg.folders(str(work), "app")["parent"] == "." and reg.folders(str(work), "app")["folders"][0]["name"] == "inner"
    for escape in ("..", "../secret", "out", "/etc"):
        refused(403, reg.folders, str(work), escape)
    refused(404, reg.folders, str(work), "nope")

    # 정규 경로가 같으면 링크로 들어와도 하나다
    app = reg.register({"path": str(work / "alias"), "display_name": "앱", "icon": "bot"})
    assert app["status"] == "registered" and app["project"]["canonical_path"] == str(work / "app")
    assert reg.register({"path": str(work / "app/../app")}) == {"status": "existing", "project": app["project"]}
    refused(403, reg.register, {"path": str(work / "out/x")})
    refused(404, reg.register, {"path": str(work / "nope")})
    refused(400, reg.register, {"path": str(work / "other"), "icon": "<svg>"})
    app_id = app["project"]["id"]

    # 별표·이름은 최근 시각을 건드리지 않고, 보관 중 진입도 마찬가지다. 다시 시작해도 남는다
    reg.update({"id": app_id, "favorite": True, "display_name": " 새 이름 "})
    refused(400, reg.update, {"id": app_id, "favorite": "yes"})
    refused(404, reg.update, {"id": "ghost", "favorite": True})
    assert reg.view()["projects"][0]["last_opened_at"] is None
    reg.opened({"id": app_id})
    now[0] = 2000.0
    refused(403, reg.register, {"path": str(scanned / "found")})   # 직접 입력은 추천 후보여도 같은 제한을 받는다
    refused(403, reg.register, {"path": str(scanned / "plain"), "candidate": True})
    found = reg.register({"path": str(scanned / "found"), "candidate": True})["project"]
    reg.archive({"id": found["id"]})
    reg.archive({"id": app_id})
    reg.opened({"id": app_id})
    assert reg.candidates()["candidates"] == [] and reg.register({"path": str(scanned / "found")})["status"] == "archived"
    reg = new_registry()
    kept = reg.restore({"id": app_id})["project"]
    assert (kept["display_name"], kept["favorite"], kept["last_opened_at"], kept["archived_at"]) == ("새 이름", True, 1000.0, None)
    assert reg.view([(work / "app", "alpha", None)])["projects"][0]["teams"] == ["alpha"]

    # 읽음은 요청과 버전만 남기고, 오래된 것부터 지운다
    assert reg.view()["seen_requests"] == {}
    for i in range(3):
        reg.seen({"key": f"t:{i}", "version": "v1"})
    reg.seen({"key": "t:0", "version": "v2"})
    assert list(new_registry().view()["seen_requests"].items())[-1] == ("t:0", "v2")
    old_limit, projects_module.MAX_SEEN = projects_module.MAX_SEEN, 2
    reg.seen({"key": "t:1", "version": "v1"})
    projects_module.MAX_SEEN = old_limit
    assert reg.view()["seen_requests"] == {"t:0": "v2", "t:1": "v1"}
    for bad in ({}, {"key": "a"}, {"key": "a", "version": 1}, {"key": "a" * 501, "version": "v"}):
        refused(400, reg.seen, bad)

    # 확인함은 key와 시각만 남기고, 등록 파일을 못 읽으면 숨기지 않는다
    reg.check({"key": "a" * 32})
    assert new_registry().check_marks() == {"a" * 32: int(reg.clock())} and set(reg.view()["seen_requests"]) == {"t:0", "t:1"}
    for bad in ({}, {"key": 1}, {"key": "A" * 32}, {"key": "a" * 33}, {"key": "a" * 32 + "\n"}):
        refused(400, reg.check, bad)

    # 두 탭(서버 객체 두 개)이 동시에 서로 다른 것을 바꿔도 잃지 않는다
    regs = [new_registry() for _ in range(8)]
    workers = [threading.Thread(target=r.register, args=({"path": str(work / "other")},)) for r in regs]
    workers += [threading.Thread(target=r.update, args=({"id": app_id, "display_name": "동시"},)) for r in regs]
    for w in workers: w.start()
    for w in workers: w.join()
    names = [p["display_name"] for p in reg.view()["projects"]]
    assert sorted(names) == ["found", "other", "동시"], names
    assert conf.stat().st_mode & 0o777 == 0o600 and [p.name for p in conf.parent.glob(".*")] == []

    # 새 폴더: 확인한 경로 하나만 만들고, 다시 보내도 같은 결과다
    for bad in ("../x", "a/b", "..", ".git", "a\\b", "", "a.", "-rf", "a\nb", None):
        refused(400, reg.preview_create, {"name": bad})
    preview = reg.preview_create({"name": "새 작업", "display_name": "작업"})
    assert preview["path"] == str(made / "새 작업") and list(made.iterdir()) == []
    refused(409, reg.create_empty_project, {})
    refused(409, reg.create_empty_project, {"confirm": "x"})
    results = []
    workers = [threading.Thread(target=lambda: results.append(reg.create_empty_project({"confirm": preview["confirm"]}))) for _ in range(4)]
    for w in workers: w.start()
    for w in workers: w.join()
    assert len(results) == 4 and all(r == results[0] for r in results) and results[0]["project"]["display_name"] == "작업"
    assert [p.name for p in made.iterdir()] == ["새 작업"] and list((made / "새 작업").iterdir()) == []
    refused(409, reg.preview_create, {"name": "새 작업"})

    expired = reg.preview_create({"name": "late"})
    now[0] += projects_module.CONFIRM_SEC
    refused(409, reg.create_empty_project, {"confirm": expired["confirm"]})
    a, b = reg.preview_create({"name": "race"}), reg.preview_create({"name": "race"})
    reg.create_empty_project({"confirm": a["confirm"]})
    refused(409, reg.create_empty_project, {"confirm": b["confirm"]})
    taken = reg.preview_create({"name": "taken"})
    (made / "taken").symlink_to(base / "secret")
    refused(409, reg.create_empty_project, {"confirm": taken["confirm"]})
    assert [p.name for p in (base / "secret").iterdir()] == ["x"]

    # 저장만 실패하면 폴더와 경로를 알려 주고, 같은 확인이나 직접 등록으로 이어서 할 수 있다
    def disk_full(data):
        raise OSError(28, "full")
    for name in ("half", "half2"):
        half = reg.preview_create({"name": name})
        reg.save = disk_full
        assert refused(500, reg.create_empty_project, {"confirm": half["confirm"]}).extra == {"created_path": str(made / name)}
        del reg.save
        assert (made / name).is_dir() and name not in [p["display_name"] for p in reg.view()["projects"]]
        now[0] += projects_module.CONFIRM_SEC   # 만든 뒤에는 시간이 지나고 다른 확인이 생겨도 등록을 이어서 할 수 있다
        reg.preview_create({"name": "unrelated"})
        if name == "half":
            assert reg.create_empty_project({"confirm": half["confirm"]})["project"]["canonical_path"] == str(made / name)
        else:
            refused(403, new_registry().register, {"path": str(made / name)})   # 생성 위치라는 이유로 범위가 넓어지지 않는다
            reg.add_root({"path": str(made)})
            assert new_registry().register({"path": str(made / name)})["status"] == "registered"
            reg.remove_root({"path": str(made)})

    # 만든 폴더가 사라졌으면 같은 확인으로 다시 만들지 않는다. 끝난 확인은 만료되면 정리된다
    gone = reg.preview_create({"name": "gone"})
    reg.save = disk_full
    refused(500, reg.create_empty_project, {"confirm": gone["confirm"]})
    del reg.save
    (made / "gone").rmdir()
    for _ in range(2):
        refused(409, reg.create_empty_project, {"confirm": gone["confirm"]})
    assert not (made / "gone").exists()
    now[0] += projects_module.CONFIRM_SEC
    last = reg.preview_create({"name": "last"})
    assert [k for k, c in reg.confirms.items() if c["path"].name != "half2"] == [last["confirm"]]   # half2는 다른 길로 등록했다

    # 확인과 생성 사이에 생성 위치가 링크로 바뀌면 만들지 않는다
    swapped = reg.preview_create({"name": "swap"})
    made.rename(base / "made-old")
    made.symlink_to(base / "secret")
    refused(409, reg.create_empty_project, {"confirm": swapped["confirm"]})
    refused(409, reg.preview_create, {"name": "swap"})
    assert not (base / "secret/swap").exists()
    made.unlink()
    (base / "made-old").rename(made)

    # HTTP: 토큰, 같은 출처, localhost, JSON이 모두 맞아야 쓴다
    srv = server.ThreadingHTTPServer(("127.0.0.1", 0), server.make_handler({"alpha": (work / "app", "alpha", work, None)}, registry=reg))
    threading.Thread(target=srv.serve_forever, daemon=True).start()
    here = f"127.0.0.1:{srv.server_port}"

    def call(path, body=None, **headers):
        data = None if body is None else body if isinstance(body, bytes) else json.dumps(body).encode()
        head = {"Host": here, **({} if data is None else {"Origin": f"http://{here}", "X-Control-Token": reg.token, "Content-Type": "application/json"}),
                **{k.replace("_", "-"): v for k, v in headers.items()}}
        req = urllib.request.Request(f"http://{here}/api/{path}", data, {k: v for k, v in head.items() if v is not None})
        try:
            with urllib.request.urlopen(req) as r:
                return r.status, json.load(r)
        except urllib.error.HTTPError as e:
            return e.code, json.load(e)

    got = call("registry")[1]
    assert got["token"] == reg.token and got["projects"][0]["teams"] == ["alpha"]
    for host in ("evil.example", "[", "[::1", ""):
        assert call("registry", Host=host)[0] == 403, host
    ok = {"id": app_id, "favorite": False}
    for bad in ({"X_Control_Token": None}, {"X_Control_Token": "틀림".encode().decode("latin-1")}, {"Origin": "http://evil.example"},
                {"Origin": None}, {"Host": "evil.example", "Origin": "http://evil.example"}):
        assert call("registry/update", ok, **bad)[0] == 403, bad
    assert call("registry/update", ok, Content_Type="text/plain")[0] == 400
    assert call("registry/update", b"[1]")[0] == call("registry/update", b"{")[0] == 400
    assert call("registry/update", b" " * (server.MAX_BODY + 1))[0] == 400
    assert call("registry/nope", {})[0] == call("projects", {})[0] == call("registry/nope")[0] == 404
    assert reg.view()["projects"][0]["favorite"] is True
    assert call("registry/update", ok)[1]["project"]["favorite"] is False
    assert call(f"registry/folders?root={urllib.parse.quote(str(work))}&path=..")[0] == 403
    assert call("registry/candidates") == (200, {"candidates": [], "unreadable": []})

    # 조회가 실패해도 오류 JSON으로 끝나고 등록 정보는 그대로다
    kept_file, real_scan = conf.read_text(), projects_module.scan_teams
    def scan_fails(folders):
        raise PermissionError(13, "denied")
    projects_module.scan_teams = scan_fails
    try:
        assert call("registry/candidates") == (500, {"error": "파일을 읽거나 쓰지 못했습니다: PermissionError"})
        assert call("registry/register", {"path": str(scanned / "plain"), "candidate": True})[0] == 500
    finally:
        projects_module.scan_teams = real_scan
    assert conf.read_text() == kept_file and call("registry")[1]["projects"] == reg.view([(work / "app", "alpha")])["projects"]

    # 깨진 파일은 오류로 알리고 덮어쓰지 않는다. 폴더도 만들지 않는다
    before_break = reg.preview_create({"name": "never"})
    for broken in ("{", "[]", '{"schema_version": 3, "scan_roots": [], "projects": []}',
                   '{"schema_version": 1, "scan_roots": [], "projects": [], "seen_requests": []}'):
        conf.write_text(broken)
        assert call("registry")[0] == 500 and set(call("registry")[1]) == {"error"}
        assert call("registry/add-root", {"path": str(work)})[0] == 500 and conf.read_text() == broken
        refused(500, reg.create_empty_project, {"confirm": before_break["confirm"]})
    assert not (made / "never").exists()

    # 사용량은 code1의 함수에 팀 목록만 넘긴다. 실패해도 숫자를 만들지 않는다
    real = getattr(limit_module, "control_center_usage", None)
    try:
        limit_module.control_center_usage = lambda teams: {"providers": [t[1] for t in teams]}
        assert call("usage") == (200, {"providers": ["alpha"], "briefing_calls": None})
        limit_module.control_center_usage = lambda teams: 1 / 0
        assert call("usage")[0] == 500 and call("usage")[1]["providers"] == []
    finally:
        if real: limit_module.control_center_usage = real
        else: del limit_module.control_center_usage
# 화면으로 나가는 메일에서만 비밀값을 가린다
note = agent_team.hide({"subject": "x", "display_title": None, "body": "curl -u alice:pw12345678 https://a.example\n키 이름은 key: value"})
assert note["body"] == "curl -u alice:*** https://a.example\n키 이름은 key: value" and note["display_title"] is None

# 터미널 사용량 표: codex의 입력에는 캐시가 들어 있어 합계에 다시 더하지 않는다 (#19)
with tempfile.TemporaryDirectory() as tmp:
    (Path(tmp) / "agents.conf").write_text("main:claude:opus\ncode1:codex:sol\n")
    table = subprocess.run([sys.executable, "-B", "-c", """
import sys, time; sys.path.insert(0, sys.argv[1])
import usage
row = {"inp": 1000, "out": 10, "cache_r": 900, "cache_w": 0}
usage.collect = lambda: {"main": (row, None, 0), "code1": (row, None, 0)}
usage.live_limits = lambda: ({"claude": "x", "codex": "x"}, 0)
usage.human = str
usage.main()""", str(server.HERE.parent / "scripts/agent-team")], capture_output=True, text=True, env={**os.environ, "MAILDIR": tmp, "TEAM": "t"})
    totals = {l.split()[0]: l.split()[-2] for l in table.stdout.splitlines() if l.startswith(("main ", "code1 "))}
    assert totals == {"main": "1910", "code1": "1010"}, table.stdout + table.stderr

test_agy_state.check()
test_watchdog.check()
test_lead.check()
test_session_log.check()
# ── 프로젝트별 설정(#28)과 상세의 공통 구역 ─────────────────────────────────
def project_settings():
    with tempfile.TemporaryDirectory() as tmp:
        work = Path(tmp).resolve()
        solo, shared = work / "solo", work / "shared"
        solo.mkdir()
        (shared / ".agent-mail").mkdir(parents=True)
        (shared / ".agent-mail/agents.conf").write_text("main:claude:opus\n")
        (shared / ".agent-mail/inbox.md").write_text("## MSG-0001\nFrom: main\nTo: main\nTime: 2026-01-02 08:00\n\n본문\n\n---\n")
        (shared / ".agent-mail/NEEDS_ATTN").write_text("MSG-0001: 자동 배달 실패\n")
        conf = work / "projects.json"
        rows = [{"id": "a" * 12, "display_name": "혼자", "canonical_path": str(solo), "extra": {"k": 1}},
                {"id": "b" * 12, "display_name": "함께", "canonical_path": str(shared), "default_provider": "other",
                 "enabled_modules": ["agent_team", "repo", "youtube"]}]
        conf.write_text(json.dumps({"schema_version": 1, "scan_roots": [], "projects": rows, "note": "x"}))
        original = conf.read_bytes()
        reg = projects_module.Registry(conf, [], work)
        bak = work / "projects.json.v1.bak"
        shown = reg.view()["projects"]
        assert shown[0]["modules"] == {"agent_team": True, "repo": True} and shown[0]["default_provider"] is None
        assert shown[1]["default_provider"] == "other" and "youtube" in shown[1]["enabled_modules"]
        reg.settings({"id": "a" * 12, "default_provider": None, "modules": {"repo": True}})   # 바뀐 것이 없다
        reg.settings({"id": "b" * 12, "default_provider": "other"})
        assert conf.read_bytes() == original and not bak.exists()
        for bad in ({"default_provider": "gpt"}, {"modules": {"youtube": False}}, {"modules": {"repo": 1}}, {"modules": []}):
            try:
                reg.settings({"id": "a" * 12, **bad})
            except projects_module.RegistryError as e:
                assert e.status == 400, bad
            else:
                raise AssertionError(bad)
        reg.settings({"id": "a" * 12, "default_provider": "codex"})
        assert bak.read_bytes() == original and bak.stat().st_mode & 0o777 == 0o600
        reg.settings({"id": "b" * 12, "modules": {"agent_team": False}})
        saved = json.loads(conf.read_text())
        assert bak.read_bytes() == original and saved["schema_version"] == 2 and saved["note"] == "x"
        assert saved["projects"][0] == {**rows[0], "default_provider": "codex"}
        assert saved["projects"][1] == {**rows[1], "enabled_modules": ["repo", "youtube"]}

        live = {"shared": (shared, "shared", shared / ".agent-mail", NoUsage())}
        asked = []

        class Cache:
            def get(self, repo):
                asked.append(str(repo))
                return {"issues": [], "error": None, "status": "no_repo"}

        def status(repo):
            asked.append(str(repo))
            return {"issues": [], "error": None, "status": "no_repo"}

        srv = server.ThreadingHTTPServer(("127.0.0.1", 0), server.make_handler(live, Cache(), issue_status_reader=status, registry=reg))
        threading.Thread(target=srv.serve_forever, daemon=True).start()

        def get(path):
            try:
                with urllib.request.urlopen(f"http://127.0.0.1:{srv.server_port}{path}") as r:
                    return r.status, json.load(r)
            except urllib.error.HTTPError as e:
                return e.code, json.load(e)

        code, info = get(f"/api/project?id={'a' * 12}")
        assert code == 200 and info["teams"] == [] and info["git"] == {"status": "no_repo"} and info["last_activity"] is None
        assert get("/api/project?id=nope")[0] == 404 and get(f"/api/project?path={solo}")[0] == 404
        info = get(f"/api/project?id={'b' * 12}")[1]   # agent_team 끔
        assert info["teams"] == [] and info["attention"]["data"]["attention"] == []
        assert get("/api/overview")[1]["attention"] == []
        asked.clear()
        reg.settings({"id": "b" * 12, "modules": {"agent_team": True, "repo": False}})
        info = get(f"/api/project?id={'b' * 12}")[1]
        assert info["git"] is None and info["issues"] is None and info["teams"] == ["shared"] and info["last_activity"]["source"] == "메일"
        assert get("/api/overview")[1]["attention"] and get("/api/issues")[1] == {"repositories": []}
        assert get("/api/state?team=shared")[1]["git"] == {"status": "off"} and asked == []
        srv.shutdown()


project_settings()


# ── 등록한 폴더의 팀 연결(#17) ────────────────────────────────────────────────
def registered_teams():
    with tempfile.TemporaryDirectory() as tmp:
        base = Path(tmp).resolve()
        scanned = base / "scanned"
        for d in ("scanned", "a/app/.agent-mail", "a/app/.agent-mail-qa", "b/app/.agent-mail", "c/plain"):
            (base / d).mkdir(parents=True)
        reg = projects_module.Registry(base / "conf/projects.json")
        teams, clashes = {}, set()
        scan = (teams, [scanned], set(), clashes, reg)
        srv = server.ThreadingHTTPServer(("127.0.0.1", 0), server.make_handler(
            teams, registry=reg, rescan=lambda: agent_team.refresh(*scan)))
        threading.Thread(target=srv.serve_forever, daemon=True).start()
        here = f"127.0.0.1:{srv.server_port}"

        def call(path, body=None):
            head = {} if body is None else {"Origin": f"http://{here}", "X-Control-Token": reg.token, "Content-Type": "application/json"}
            req = urllib.request.Request(f"http://{here}/api/{path}", None if body is None else json.dumps(body).encode(), head)
            with urllib.request.urlopen(req) as r:
                return json.load(r)

        for root in ("a", "b", "c"):
            call("registry/add-root", {"path": str(base / root)})
        first = call("registry/register", {"path": str(base / "a/app")})["project"]
        assert sorted(first["teams"]) == ["app", "qa"] and first["mailbox"], first
        # 이름이 겹친 팀은 빠지고, 메일함이 있다는 것은 알 수 있다
        clash = call("registry/register", {"path": str(base / "b/app")})["project"]
        assert clash["teams"] == [] and clash["mailbox"] and teams["app"][0] == base / "a/app", clash
        plain = call("registry/register", {"path": str(base / "c/plain")})["project"]
        assert plain["teams"] == [] and plain["mailbox"] is False
        reg.archive({"id": first["id"]})
        agent_team.refresh(*scan)
        assert sorted(teams) == ["app", "qa"]   # 보관해도 알림은 본다

        kept = reg.path.read_text()
        reg.path.write_text("{")
        agent_team.refresh(*scan)
        assert sorted(teams) == ["app", "qa"]
        reg.path.write_text(kept)

        def fail():
            raise OSError(5, "가짜 실패")
        broken = server.ThreadingHTTPServer(("127.0.0.1", 0), server.make_handler(teams, registry=reg, rescan=fail))
        threading.Thread(target=broken.serve_forever, daemon=True).start()
        here, first_server = f"127.0.0.1:{broken.server_port}", srv
        assert call("registry/register", {"path": str(base / "c/plain")})["status"] == "existing"
        # 제거는 보관한 것만. 폴더와 다른 항목은 그대로고, 등록 때문에 연결했던 팀은 빠진다
        here = f"127.0.0.1:{srv.server_port}"

        def refused(body):
            try:
                call("registry/remove", body)
            except urllib.error.HTTPError as e:
                with e:
                    return e.code

        others = [p for p in reg.load()["projects"] if p["id"] != first["id"]]
        assert refused({"id": clash["id"]}) == 409 and refused({"id": "none"}) == 404
        assert call("registry/remove", {"id": first["id"]}) == {"removed": first["id"]}
        assert reg.load()["projects"] == others and (base / "a/app/.agent-mail").is_dir()
        assert "qa" not in teams and teams["app"][0] == base / "b/app"

        for s in (first_server, broken):
            s.shutdown()
            s.server_close()


registered_teams()


# ── 막힌 업무, 겹친 이슈, 활동의 관련 업무 ──────────────────────────────────
def team_extras():
    def mail(i, sender, to, head, at, reply=None):
        return (f"## MSG-{i:04d}\nFrom: {sender}\nTo: {to}\n" + (f"Reply-To: MSG-{reply:04d}\n" if reply else "")
                + f"Subject: s{i}\nTime: 2026-01-02 {at}\n\n{head}\n\n본문 #99\n\n---\n")

    with tempfile.TemporaryDirectory() as tmp:
        box = Path(tmp) / ".agent-mail"
        box.mkdir()
        (box / "agents.conf").write_text("main:claude:o\ncode1:claude:s\n")
        first = (mail(1, "main", "code1", "이슈: #7", "08:00") + mail(2, "code1", "main", "업무: 막힘", "09:00", 1)
                 + mail(3, "main", "code1", "이슈: #7", "09:30") + mail(4, "main", "code1, main", "이슈: #8", "09:40")
                 + mail(5, "main", "code1", "제목: #7 이야기", "09:50"))
        (box / "inbox.md").write_text(first)
        team = (Path(tmp), "t", box)
        card = agent_team.overview(team)
        assert [(x["thread"], x["reply"], x["owner"]) for x in card["blocked"]] == [("MSG-0001", "MSG-0002", "code1")]
        msgs = agent_team.parse_inbox(first)
        for m in msgs:
            m["ts"] = agent_team.epoch(m["time"])
        threads = agent_team.build_threads(msgs)
        # #8은 한 메일을 둘이 받았을 뿐이고, 제목과 본문의 #번호는 세지 않는다
        assert [(n, sorted(t["id"] for t in ts)) for n, ts in agent_team.duplicate_work(threads)] == [(7, ["MSG-0001", "MSG-0003"])]
        at = lambda clock: (agent_team.task_at(threads, "code1", agent_team.epoch(f"2026-01-02 {clock}")) or {}).get("id")
        assert [at("07:00"), at("08:30"), at("09:00"), at("09:35")] == [None, "MSG-0001", "MSG-0001", None]
        # 끝난 업무는 겹침과 막힘에서 빠진다
        (box / "inbox.md").write_text(first + mail(6, "code1", "main", "업무: 완료", "10:00", 1))
        assert agent_team.overview(team)["blocked"] == []
        done = agent_team.build_threads(agent_team.parse_inbox((box / "inbox.md").read_text()))
        assert agent_team.duplicate_work(done) == []
        # 취소·대체해도 겹침에서 빠진다
        for word in ("취소", "대체"):
            (box / "inbox.md").write_text(first + mail(6, "main", "code1", f"{word}: MSG-0001", "10:00"))
            changed = agent_team.build_threads(agent_team.parse_inbox((box / "inbox.md").read_text()), ["main", "code1"])
            assert agent_team.duplicate_work(changed) == [], word


team_extras()


def check_lines():
    def mail(i, sender, to, head, reply=None):
        return (f"## MSG-{i:04d}\nFrom: {sender}\nTo: {to}\n" + (f"Reply-To: MSG-{reply:04d}\n" if reply else "")
                + f"Subject: s{i}\nTime: 2026-01-02 08:{i:02d}\n\n{head}\n\n본문\n\n---\n")

    secret = "ghp_" + "A1b2C3d4" * 4
    with tempfile.TemporaryDirectory() as tmp:
        box = Path(tmp) / ".agent-mail"
        box.mkdir()
        (box / "agents.conf").write_text("main:claude:o\ncode1:claude:s\n")
        first = (mail(1, "main", "code1", "일") + mail(2, "code1", "main", f"업무: 완료\n확인 요청: 홈 화면 {secret}", 1)
                 + mail(3, "code1", "main", "확인 요청: 휴대폰에서 버튼\n확인 요청: 색", 1)
                 + mail(4, "main", "code1", "확인 요청: 버려진 것") + mail(5, "main", "code1", "취소: MSG-0004"))
        (box / "inbox.md").write_text(first)
        team = (Path(tmp), "t", box)
        card = agent_team.overview(team)
        state = agent_team.snapshot(tmp, "t", box, NoUsageStub())
        assert state["checks"] == card["checks"] and state["needs_attn"] == []
        assert agent_team.project((tmp, "t", box, NoUsageStub()))["checks"] == 3
        assert [(x["thread"], x["id"], x["from"]) for x in card["checks"]] == [("MSG-0001", "MSG-0002", "code1")] + [("MSG-0001", "MSG-0003", "code1")] * 2
        assert secret not in card["checks"][0]["text"] and card["checks"][2]["text"] == "색"
        threads = {t["id"]: t for t in agent_team.build_threads(agent_team.parse_inbox(first), ["main", "code1"])}
        assert threads["MSG-0001"]["work"]["state"] == "완료"   # 확인 요청 줄은 상태를 바꾸지 않는다
        assert not any(r["ignored"] for r in threads["MSG-0001"]["replies"])
        (box / "inbox.md").write_text(first + mail(6, "main", "code1", "확인 요청: 끝", 3) + mail(7, "code1", "main", "확인 요청: 새 것", 1))
        assert [x["id"] for x in agent_team.overview(team)["checks"]] == ["MSG-0007"]

        # 닫히는 길 셋: 확인함, 답장함, 대체됨. 자기에게 보낸 요청도 같고, 처리한 것은 checks_done에 남는다
        def shown(*mails, marks=()):
            (box / "inbox.md").write_text("".join(mails))
            card, state = agent_team.overview(team, marks), agent_team.snapshot(tmp, "t", box, NoUsageStub(), marks=marks)
            assert (card["checks"], card["checks_done"]) == (state["checks"], state["checks_done"])
            assert agent_team.project((tmp, "t", box, NoUsageStub()), marks)["checks"] == len(card["checks"])
            return sorted(x["id"][-1] for x in card["checks"]), {x["id"][-1]: x["state"] for x in card["checks_done"]}, card

        self_ask = mail(1, "main", "main", "제목: 대본 승인\n확인 요청: 승인해 주세요")
        other = mail(2, "code1", "main", "제목: 색\n확인 요청: 색 보기")
        assert shown(self_ask, other)[:2] == (["1", "2"], {})
        # 사용자가 보낸 메시지는 그 에이전트의 앞선 요청만 닫는다. 다른 에이전트의 메일과 뒤에 온 요청은 그대로다
        assert shown(self_ask, other, mail(3, "사용자", "main", "승인합니다"), mail(4, "main", "main", "제목: 새 일\n확인 요청: 새로 볼 것"),
                     mail(5, "code1", "main", "제목: 답"))[:2] == (["2", "4"], {"1": "답장함"})
        # 같은 보낸이가 같은 제목이나 같은 내용으로 다시 올리면 앞의 것이 빠진다. 다른 제목, 다른 보낸이는 남는다
        assert shown(self_ask, mail(2, "main", "main", "제목: 대본 승인 (다시 요청)\n확인 요청: 고친 것 승인"),
                     mail(3, "code1", "main", "제목: 대본 승인\n확인 요청: 다른 사람의 것"),
                     mail(4, "main", "code1", "제목: 그림 승인\n확인 요청: 그림"))[:2] == (["2", "3", "4"], {"1": "대체됨"})
        assert shown(self_ask, mail(2, "main", "main", "제목: 딴 제목\n확인 요청: 승인해 주세요."))[:2] == (["2"], {"1": "대체됨"})
        assert shown(self_ask, mail(2, "main", "main", "제목: 딴 제목\n대체: MSG-0001"))[:2] == ([], {"1": "대체됨"})
        # 다시 올린 것이 닫혀도 앞의 것이 되살아나지 않는다
        assert shown(self_ask, mail(2, "main", "main", "제목: 대본 승인\n확인 요청: 또"), mail(3, "main", "main", "확인 요청: 끝", 2))[:2] == ([], {"1": "대체됨"})
        # "없음"은 요청이 아니고 앞선 요청을 닫지도 않는다
        assert shown(self_ask, mail(2, "main", "main", "확인 요청: 없음", 1))[:2] == (["1"], {})
        # 확인함은 그 요청 하나만 닫는다. 번호가 다시 쓰인 새 요청에는 옮겨 가지 않는다
        both = mail(1, "main", "main", "제목: 둘\n확인 요청: 가\n확인 요청: 나")
        key = shown(both)[2]["checks"][0]["key"]
        opened, _, card = shown(both, marks={key: 1})
        assert [x["text"] for x in card["checks"]] == ["나"] and [(x["text"], x["state"]) for x in card["checks_done"]] == [("가", "확인함")]
        assert shown(both.replace("08:01", "09:01"), marks={key: 1})[1] == {}


check_lines()

print("ok")
