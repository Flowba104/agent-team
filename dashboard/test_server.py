"""python3 dashboard/test_server.py"""

import json
import os
import shutil
import subprocess
import tempfile
import threading
import time
import types
import urllib.error
import urllib.parse
import urllib.request
from pathlib import Path

import server
import core.limits as limit_module
import modules.agent_team as agent_team
import modules.repo as repo_module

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
for name, lines, pending, expected in state_cases:
    assert server.agent_state({"cli": "claude"}, 99, lines, pending, {}, 100) == expected, name
assert server.agent_state({"cli": "codex"}, 99, ["❯ "], [], {}, 100) == ("busy", "작업 중")
assert server.agent_state({"cli": "claude"}, None, [], [], {}, 100) == ("off", "꺼짐")
assert server.agent_state({"cli": "claude"}, 99, [], [], {"claude": {"windows": [{"pct": 100}]}}, 100) == ("limit", "한도 소진")

codex_approval = ["Would you like to run the following command?", "$ git status", "", "❯ 1. Yes, proceed", "  2. No, and tell Codex what to do differently", "Esc to cancel"]
assert agent_team.codex_approval(codex_approval)
assert server.agent_state({"cli": "codex"}, 99, codex_approval, [], {}, 100) == ("waiting", "직접 확인 필요")
assert not agent_team.codex_approval(["Would you like to run the following command?", "$ git status", "❯ "])
assert not agent_team.codex_approval(["Would you like to run the following command?", "1. Yes", "Esc to cancel", "Command finished", "❯ "])
assert not agent_team.codex_approval(["❯ ", "  bypass approvals on"])

clock, calls = [0.0], []
issues_json = json.dumps([
    {"number": 13, "title": "결정이 필요한 변경", "url": "https://github.com/acme/demo/issues/13", "labels": [{"name": "결정 필요"}]},
    {"number": 14, "title": "외부 링크 제외", "url": "https://example.com/issues/14", "labels": [{"name": "결정 필요"}]},
    {"number": 15, "title": "일반 이슈 제외", "url": "https://github.com/acme/demo/issues/15", "labels": [{"name": "bug"}]},
    {"number": 16, "title": "잘못된 포트 제외", "url": "https://github.com:bad/acme/demo/issues/16", "labels": [{"name": "결정 필요"}]},
])

def gh_ok(argv, *, cwd, timeout, text, capture_output):
    calls.append((argv, cwd, timeout))
    return subprocess.CompletedProcess(argv, 0, issues_json, "")

repo_clock = repo_module.IssueCache(run=gh_ok, clock=lambda: clock[0])
got = repo_clock.get(Path("/tmp/demo"))
assert [i["number"] for i in got["issues"]] == [13] and got["error"] is None, got
assert repo_clock.get(Path("/tmp/demo")) == got and len(calls) == 1
assert "--state" in calls[0][0] and "open" in calls[0][0] and "결정 필요" in calls[0][0]
assert calls[0][1] == str(Path("/tmp/demo").resolve()) and calls[0][2] == 8
clock[0] = 60
repo_clock.get(Path("/tmp/demo"))
assert len(calls) == 2

empty_calls = []
def gh_empty(argv, **kwargs):
    empty_calls.append(argv)
    return subprocess.CompletedProcess(argv, 0, "[]", "")

empty_cache = repo_module.IssueCache(run=gh_empty, clock=lambda: clock[0])
assert empty_cache.get(Path("/tmp/empty")) == {"issues": [], "error": None}
assert empty_cache.get(Path("/tmp/empty")) == {"issues": [], "error": None} and len(empty_calls) == 1

concurrent_calls = []
def gh_slow(argv, **kwargs):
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
assert "--format=%H%x09%cI%x09%s" in repo_calls[-1][0] and repo_calls[-1][1]["timeout"] == 4
def issue_timeout(argv, **kwargs):
    raise subprocess.TimeoutExpired(argv, kwargs["timeout"])
assert repo_module.issue_status(Path("/tmp/registered"), run=issue_timeout)["error"]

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
        for name, cwd, used in (("mine", repo, (100, 10, 30)), ("other", home / "other", (7000, 7000, 7000))):
            (logs / f"rollout-{name}.jsonl").write_text("\n".join(json.dumps({"payload": x}, ensure_ascii=False) for x in (
                {"cwd": str(cwd)}, {"text": "# code1 역할 정의"},
                {"thread_token_usage": dict(zip(("input_tokens", "output_tokens", "cached_input_tokens"), used))})))
        usage = server.Usage(repo, "u", mail, server.HERE.parent / "scripts/agent-team")
        usage.mod.http_json = fake_http
        srv = server.ThreadingHTTPServer(("127.0.0.1", 0), server.make_handler({"u": (repo, "u", mail, usage)}))
        threading.Thread(target=srv.serve_forever, daemon=True).start()
        n = len(calls)
        for _ in range(2):   # 다시 열어도 새로 조회하지 않는다
            with urllib.request.urlopen(f"http://127.0.0.1:{srv.server_port}/api/usage") as r:
                shown = {x["id"]: x for x in json.load(r)["providers"]}
        srv.shutdown()
        srv.server_close()
        assert len(calls) == n + 1, calls
        assert shown["codex"]["status"] == "connected" and shown["codex"]["windows"] == [{"label": "7일", "pct": 0, "resets": 90000}], shown["codex"]
        # 토큰 기록이 없는 로그를 "0 토큰"으로 보이지 않는다
        usage.get_local = lambda: {"tokens": {"code1": dict.fromkeys(("inp", "out", "cache_r", "cache_w"), 0)}}
        nothing = {x["id"]: x for x in limit_module.control_center_usage([(repo, "u", mail, usage)])["providers"]}
        assert nothing["codex"]["token_usage"]["status"] == "no_data" and nothing["codex"]["token_usage"]["entries"] == []
        entry, = shown["codex"]["token_usage"]["entries"]
        assert (entry["repo_name"], entry["teams"]) == ("repo", ["u"])
        assert [entry[k] for k in ("input_tokens", "output_tokens", "cache_read_tokens", "total_tokens")] == [100, 10, 30, 110], entry
        assert shown["claude"]["status"] == "not_connected" and shown["claude"]["windows"] == []
        for name in ("gemini", "antigravity"):
            assert shown[name]["status"] == "unverified" and shown[name]["windows"] == [] and shown[name]["token_usage"]["entries"] == []
    finally:
        limit_module.time, limit_module.LIMITS = real_time, limit_module.Limits()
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
    (Path(repos[1]) / ".agent-mail/NEEDS_ATTN").write_text("NEW malformed check line\n")
    overview = get("/api/overview")[1]
    assert [x["team"] for x in overview["teams"]] == ["alpha", "베타 1"]
    assert [(x["team"], x["id"], x["text"]) for x in overview["attention"]] == [("alpha", "MSG-0001", "MSG-0001: 이유"), ("베타 1", None, "NEW malformed check line")]
    assert [(x["team"], x["to"], x["subject"]) for x in overview["threads"]] == [("alpha", ["code1"], "A의 일"), ("베타 1", ["code1"], "B의 일")]
    assert "본문" not in json.dumps(overview) and '"tail"' not in json.dumps(overview)
    assert len({f"{item['team']}:{item['key']}" for item in overview["attention"]}) == 2
    old_overview = server.overview
    def fails_for_beta(team):
        if team[1] == "베타 1": raise OSError("fixture read failed")
        return old_overview(team)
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
        assert local["attention"] == [{"key": "0", "id": "MSG-0002", "thread": "MSG-0001", "text": "MSG-0002: needs human"}]
    finally:
        agent_team.tmux_sessions = old_sessions
print("ok")
