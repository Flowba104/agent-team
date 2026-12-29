#!/usr/bin/env python3
"""agent-team 웹 대시보드.

원본 scripts/agent-team 은 건드리지 않고, 팀이 남기는 파일과 tmux 상태만 읽어서
브라우저에 보여준다. 쓰기는 프로젝트 등록(/api/registry/*)과 설명하기, 그리고 원격 모드에서 로그인한 사람이 보내는
메시지(/api/message, agent-team send)뿐이다. 표준 라이브러리만 쓴다.

  python3 dashboard/server.py                 # cwd에서 위로 올라가며 .agent-mail 을 찾음
  python3 dashboard/server.py --repo ~/proj   # 대상 프로젝트 지정
  python3 dashboard/server.py --repo ~/a --repo ~/b   # 여러 팀을 한 화면에서
  python3 dashboard/server.py --scan ~/projects       # 폴더 아래 프로젝트를 자동으로 찾음
  python3 dashboard/server.py --team featureA # 같은 저장소의 다른 팀(.agent-mail-featureA)
  python3 dashboard/server.py --listen        # 원격 모드: 토큰으로 로그인해야 한다 (tailscale serve용)

그다음 브라우저에서 http://localhost:7777 (WSL이면 Windows 브라우저에서 그대로 열림).
"""

import argparse
import hmac
import ipaddress
import json
import os
import re
import subprocess
import sys
import threading
import time
import unicodedata
from concurrent.futures import ThreadPoolExecutor
from datetime import datetime
from http.server import BaseHTTPRequestHandler, ThreadingHTTPServer
from pathlib import Path
from urllib.parse import parse_qs, urlsplit

HERE = Path(__file__).resolve().parent

if __package__:
    from .core import limits as limits_module
    from .core.limits import BACKOFF, LIMITS, LIMITS_TTL, USAGE_TTL, Limits, Usage, rate_limited, retry_after
    from .modules import agent_team, projects as projects_module, repo as repo_module
    from .reports.engine import calculated_blocks as report_blocks
    from .modules.agent_team import (
        ACTIVE_SEC, ATTN_RE, BUSY_RE, FIELD_RE, MSG_RE, RELAY_RE, SCAN_SEC, TAIL_LINES,
        agent_state, build_threads, capture, epoch, find_repo, keep_scanning, load_teams, overview,
        parse_agents, parse_attn, parse_context, parse_inbox, parse_relay, project, read,
        refresh, repo_url, resolve, scan_teams, snapshot, tmux, tmux_sessions,
    )
    from .reports.validation import validate_report
    from .reports.briefing import Briefing
    from .core.access import COOKIE, Access
    from .core.activity import screen_block
else:
    from core import limits as limits_module
    from core.limits import BACKOFF, LIMITS, LIMITS_TTL, USAGE_TTL, Limits, Usage, rate_limited, retry_after
    from modules import agent_team, projects as projects_module, repo as repo_module
    from reports.engine import calculated_blocks as report_blocks
    from modules.agent_team import (
        ACTIVE_SEC, ATTN_RE, BUSY_RE, FIELD_RE, MSG_RE, RELAY_RE, SCAN_SEC, TAIL_LINES,
        agent_state, build_threads, capture, epoch, find_repo, keep_scanning, load_teams, overview,
        parse_agents, parse_attn, parse_context, parse_inbox, parse_relay, project, read,
        refresh, repo_url, resolve, scan_teams, snapshot, tmux, tmux_sessions,
    )
    from reports.validation import validate_report
    from reports.briefing import Briefing
    from core.access import COOKIE, Access
    from core.activity import screen_block

# ── HTTP ─────────────────────────────────────────────────────────────────────

PAGES = {"/": "index.html", "/index.html": "index.html", "/style.css": "style.css",
         "/app.js": "app.js", "/render.js": "render.js", "/report.js": "report.js",
         "/views/agent-team.js": "views/agent-team.js", "/views/overview.js": "views/overview.js",
         "/views/settings.js": "views/settings.js", "/views/projects.js": "views/projects.js",
         "/views/usage.js": "views/usage.js", "/views/briefing.js": "views/briefing.js",
         "/login": "login.html", "/login.js": "login.js"}
PUBLIC = ("/login", "/login.js", "/style.css")   # 원격 모드에서 로그인 없이 열리는 것
LOCAL_HOSTS = ("localhost", "127.0.0.1", "::1")
MAX_BODY = 64 * 1024
REPORT_MAIL_ID = re.compile(r"^MSG-\d{4,6}$")
ISSUES = repo_module.IssueCache()
SAMPLES = HERE / "design-ref" / "report-samples"
SAMPLE_NAMES = ("progress", "bottleneck", "invalid", "healthy", "stalled", "parallel")
CTYPES = {".html": "text/html; charset=utf-8", ".css": "text/css; charset=utf-8",
          ".js": "text/javascript; charset=utf-8", ".woff2": "font/woff2",
          ".svg": "image/svg+xml"}
# 메일 본문은 신뢰하지 않는다. sanitize가 뚫려도 인라인 스크립트와 외부 요청은 여기서 막힌다.
CSP = ("default-src 'none'; script-src 'self'; style-src 'self' 'unsafe-inline'; font-src 'self'; "
       "img-src 'self' data:; connect-src 'self'; base-uri 'none'; form-action 'none'; frame-ancestors 'none'")


def static_file(path):
    """URL 경로 -> 보내도 되는 파일. 목록에 있는 페이지와 vendor/, static/ 안의 파일만 허용한다."""
    if path in PAGES:
        return HERE / PAGES[path]
    f = (HERE / path.lstrip("/")).resolve()
    ok = any(f.is_relative_to(HERE / d) for d in ("vendor", "static")) and f.suffix in CTYPES and f.is_file()
    return f if ok else None


def public_path(path):
    if path in PUBLIC:
        return True
    f = static_file(path)
    return bool(f) and any(f.is_relative_to(HERE / d) for d in ("static", "vendor/fonts"))


# ── 메시지 보내기 ────────────────────────────────────────────────────────────

SENDER = agent_team.SENDER
AGENT_TEAM = HERE.parent / "scripts" / "agent-team" / "agent-team"
MAX_MESSAGE = 4000


def clean_message(body):
    """메일함을 깨뜨리지 못하게 정리한다. `---`만 있는 줄은 메일 구분선이라 뒤에 가짜 메일을 붙일 수 있다."""
    body = "\n".join(body.replace("\r\n", "\n").splitlines())   # 파서가 줄로 보는 문자를 모두 \n으로
    body = "".join(c for c in body if c in "\n\t" or unicodedata.category(c) not in ("Cc", "Cs"))
    return "\n".join("—" if line.strip() == "---" else line for line in body.split("\n")).strip()


def terminal_problem(session, agent):
    """알림은 터미널에 글자와 Enter를 넣는다. 넣어도 되는 화면인지 모르면 이유를 돌려준다."""
    act = tmux_sessions().get(session)
    if act is None or (tmux("display-message", "-p", "-t", f"={session}:", "#{pane_dead}") or "").strip() != "0":
        return "에이전트 세션이 없거나 끝났습니다."
    lines = capture(session)
    if not lines:
        return "터미널 상태를 확인할 수 없어 보내지 않았습니다."
    # agent_state가 모르는 승인·선택 창도 있다. 빈 입력창이 보일 때만 보낸다
    kind = screen_block(agent["cli"], agent_state(agent, act, lines, [], {}, time.time())[0],
                        tmux("capture-pane", "-p", "-e", "-t", f"={session}:") or "")
    if kind == "approval":
        return "승인을 기다리는 중입니다. SSH로 들어가 확인하세요."
    if kind:
        return "터미널에 빈 입력창이 보이지 않아 보내지 않았습니다. SSH로 들어가 확인하세요."
    return None


def send_message(teams, body):
    """{team, to, body} -> {"id": "MSG-…"}. 실행하는 명령은 agent-team send 하나다."""
    error = projects_module.RegistryError
    name, to, text = body.get("team"), body.get("to"), body.get("body")
    team = teams.get(name) if isinstance(name, str) else None
    if team is None:
        raise error(404, "등록된 팀을 찾을 수 없습니다.")
    repo, team_name, maildir = team[:3]
    agent = next((a for a in parse_agents(read(maildir / "agents.conf")) if a["name"] == to), None)
    if agent is None or "," in to:
        raise error(404, "이 팀에 없는 수신자입니다.")
    if not isinstance(text, str) or len(text) > MAX_MESSAGE or not (text := clean_message(text)):
        raise error(400, f"본문은 1자에서 {MAX_MESSAGE}자까지입니다.")
    problem = terminal_problem(f"{team_name}/{to}", agent)
    if problem:
        raise error(409, problem)
    title = text.split("\n", 1)[0].strip()[:60]
    mail_team = "(기본팀)" if maildir.name == ".agent-mail" else maildir.name.removeprefix(".agent-mail-")
    argv = [str(AGENT_TEAM), "--team", mail_team, "send", SENDER, to, title, f"제목: {title}\n\n{text}"]
    env = {k: v for k, v in os.environ.items() if k not in ("REPO_ROOT", "TEAM", "MAILDIR")}
    try:
        done = subprocess.run(argv, cwd=repo, env=env, capture_output=True, text=True, timeout=15, shell=False)
    except subprocess.TimeoutExpired:
        raise error(500, "15초 안에 끝나지 않았습니다. 다시 보내기 전에 메일 목록을 확인하세요.") from None
    sent = re.search(r"^MSG-\d+$", done.stdout, re.M)
    if done.returncode or not sent:
        raise error(500, f"agent-team send가 실패했습니다 (종료 코드 {done.returncode}).")
    return {"id": sent.group()}


def project_info(found, teams, briefing, issue_cache, issues_read, marks=()):
    """등록 프로젝트 하나의 공통 구역. 경로는 등록 파일에서만 온다. 끈 모듈은 조회하지 않는다."""
    repo, modules = found["canonical_path"], projects_module.Registry.modules(found)
    mine = [t for t in teams.values() if str(Path(t[0]).resolve()) == repo] if modules["agent_team"] else []
    exists = os.path.isdir(repo)
    cards, activity, decisions, git, issues = [], [], [], None, None
    for team in mine:
        card = overview(team, marks)
        cards.append(card)
        times = [epoch(m["time"]) for m in parse_inbox(read(team[2] / "inbox.md"))]
        activity += [(t, "메일") for t in times if t]
    if modules["repo"]:
        git = repo_module.repo_summary(repo) if exists else {"status": "missing"}
        issues = issues_read(repo) if exists else {"status": "missing", "open": [], "error": None, "checked_at": None}
        for commit in git.get("commits", [])[:1]:
            activity.append((datetime.fromisoformat(commit["time"]).timestamp(), "커밋"))
        if exists:
            decisions = [{"repo": repo, "teams": [found["display_name"]], **issue_cache.get(repo)}]
    reports = briefing.reports(found["id"]) if briefing else []
    last = max(activity, default=None)
    data = {key: [{**item, "team": c["team"], "repo": c["repo"]} for c in cards for item in c[key]]
            for key in ("attention", "blocked", "checks", "threads", "agents")}
    return {"id": found["id"], "exists": exists, "modules": modules, "teams": [t[1] for t in mine],
            "last_activity": last and {"time": last[0], "source": last[1]},
            "briefing": reports[0] if reports else None, "git": git, "issues": issues,
            "attention": {"data": {**data, "teams": cards}, "issues": {"repositories": decisions}}}


def make_handler(live, issue_cache=None, repo_reader=None, issue_status_reader=None, registry=None, briefing=None,
                 access=None, rescan=None):
    """live: {팀 이름: (repo, team, maildir, usage)}. --scan이면 실행 중에 바뀐다.
    access가 있으면 원격 모드: 모든 요청에 로그인 쿠키가 필요하고 메시지를 보낼 수 있다.
    registry가 없으면 등록 API를 끈다. 실제 설정 파일을 쓰는 것은 main()뿐이다."""
    if issue_cache is None:
        issue_cache = ISSUES
    if repo_reader is None:
        repo_reader = repo_module.commit_activity
    if issue_status_reader is None:
        issue_status_reader = repo_module.issue_status
    issue_lists = {}

    def open_issues(repo):
        hit = issue_lists.get(repo)
        if not hit or hit["checked_at"] < time.time() - 60:
            result = issue_status_reader(repo)
            hit = issue_lists[repo] = {"status": result.get("status"), "error": result.get("error"), "checked_at": time.time(),
                                       "open": [{k: i[k] for k in ("number", "title")} |
                                                {"url": f"{repo_url(Path(repo))}/issues/{i['number']}" if repo_url(Path(repo)) else None}
                                                for i in result["issues"] if i["state"] == "OPEN"]}
        return hit

    def off(module, repo):
        return registry is not None and str(Path(repo).resolve()) in registry.disabled(module)

    class H(BaseHTTPRequestHandler):
        def log_message(self, *a):
            pass

        def send(self, code, body, ctype, headers=None):
            self.send_response(code)
            self.send_header("Content-Type", ctype)
            self.send_header("Cache-Control", "no-store")
            self.send_header("Content-Security-Policy", CSP)
            self.send_header("X-Content-Type-Options", "nosniff")
            self.send_header("Content-Length", str(len(body)))
            for key, value in (headers or {}).items():
                self.send_header(key, value)
            self.end_headers()
            self.wfile.write(body)

        def send_json(self, code, data):
            self.send(code, json.dumps(data, ensure_ascii=False).encode(), "application/json")

        def gate(self, path):
            """모든 요청의 첫 검사. 막았으면 응답까지 보내고 False."""
            if access is None:
                # 프록시를 거치면 밖의 요청도 127.0.0.1에서 온다. 원격 모드가 아니면 다른 Host는 전부 막는다
                if self.host_name() in LOCAL_HOSTS:
                    return True
                self.send_json(403, {"error": "이 PC의 localhost 주소에서만 열 수 있습니다. 밖에서 쓰려면 --listen으로 켜세요."})
                return False
            public = public_path(path) if self.command == "GET" else path == "/api/login"
            if public or access.logged_in(self.headers.get("Cookie")):
                return True
            if path.startswith("/api/"):
                self.send_json(401, {"error": "로그인이 필요합니다."})
            else:
                # 쿠키를 들고 왔는데 맞지 않으면 로그인이 풀린 것이다. 브라우저가 #해시를 이어 준다
                had = COOKIE + "=" in (self.headers.get("Cookie") or "")
                self.send(303, b"", "text/plain", {"Location": "/login?expired" if had else "/login"})
            return False

        def host_name(self):
            try:
                return urlsplit(f"//{self.headers.get('Host', '')}").hostname
            except ValueError:
                return None

        def same_origin(self):
            schemes = ("http",) if access is None else ("http", "https")
            if self.headers.get("Origin") not in [f"{s}://{self.headers.get('Host')}" for s in schemes]:
                raise projects_module.RegistryError(403, "같은 주소의 화면에서 보낸 요청만 받습니다.")

        def json_body(self, raw):
            if self.headers.get_content_type() != "application/json" or raw is None:
                raise projects_module.RegistryError(400, "JSON 요청이 아니거나 너무 큽니다.")
            try:
                body = json.loads(raw)
            except ValueError:
                body = None
            if not isinstance(body, dict):
                raise projects_module.RegistryError(400, "JSON 객체가 필요합니다.")
            return body

        def login(self, raw):
            try:
                self.same_origin()
                token = self.json_body(raw).get("token")
            except projects_module.RegistryError as e:
                return self.send_json(e.status, {"error": str(e)})
            if not access.check(token):
                time.sleep(1)   # 요청마다 스레드가 따로라 다른 요청은 기다리지 않는다
                return self.send_json(401, {"error": "토큰이 맞지 않습니다."})
            secure = self.headers.get("X-Forwarded-Proto") == "https"
            self.send(200, b"{}", "application/json", {"Set-Cookie": access.cookie(secure)})

        def local_only(self):
            """등록 API는 이 PC의 브라우저만 쓴다. Host도 봐야 DNS rebinding으로 토큰을 읽어 가지 못한다."""
            if access is None and (not ipaddress.ip_address(self.client_address[0]).is_loopback or self.host_name() not in LOCAL_HOSTS):
                raise projects_module.RegistryError(403, "프로젝트 등록은 이 PC의 localhost 주소에서만 쓸 수 있습니다.")
            if registry is None:
                raise projects_module.RegistryError(503, "프로젝트 등록을 사용할 수 없습니다.")

        def registry_call(self, fn):
            try:
                code, data = 200, fn()
            except projects_module.RegistryError as e:
                code, data = e.status, {"error": str(e), **e.extra}
            except OSError as e:
                code, data = 500, {"error": f"파일을 읽거나 쓰지 못했습니다: {type(e).__name__}"}
            self.send_json(code, data)

        def registry_get(self, path, query, teams):
            self.local_only()
            if path == "/api/registry":
                return registry.view(teams.values())
            if path == "/api/registry/candidates":
                return registry.candidates()
            if path == "/api/registry/folders":
                return registry.folders(query.get("root", [""])[0], query.get("path", [""])[0])
            raise projects_module.RegistryError(404, "없는 주소입니다.")

        def project_get(self, query):
            self.local_only()
            found = next((p for p in registry.load()["projects"] if p["id"] == query.get("id", [None])[0]), None)
            if found is None:
                raise projects_module.RegistryError(404, "등록된 프로젝트를 찾을 수 없습니다.")
            return project_info(found, dict(live), briefing, issue_cache, open_issues, registry.check_marks())

        def post_body(self, raw):
            """쓰기 요청의 공통 검사. 통과하면 JSON 객체."""
            self.local_only()
            self.same_origin()
            if not hmac.compare_digest(self.headers.get("X-Control-Token", "").encode(), registry.token.encode()):
                raise projects_module.RegistryError(403, "화면을 새로 고친 뒤 다시 시도하세요.")
            return self.json_body(raw)

        def message_post(self, raw):
            body = self.post_body(raw)
            if access is None:
                raise projects_module.RegistryError(403, "--listen으로 켜고 로그인하면 보낼 수 있습니다.")
            return send_message(dict(live), body)

        def registry_post(self, raw):
            action = projects_module.ACTIONS.get(urlsplit(self.path).path.removeprefix("/api/registry/"))
            body = self.post_body(raw)
            if action is None:
                raise projects_module.RegistryError(404, "없는 동작입니다.")
            result = action(registry, body)
            if result.get("status") in ("registered", "created", "existing", "archived"):
                self.connect_teams(result["project"])
            elif "removed" in result:   # 등록 때문에 연결했던 팀을 바로 뺀다
                self.scan_again()
            return result

        def connect_teams(self, project):
            """등록하자마자 팀을 연결한다."""
            self.scan_again()
            project["teams"] = [name for name, team in dict(live).items() if str(Path(team[0]).resolve()) == project["canonical_path"]]

        def scan_again(self):
            """실패해도 방금 한 저장은 성공이고 다음 탐색이 다시 찾는다."""
            if rescan:
                try:
                    rescan()
                except Exception as e:
                    print(f"프로젝트 찾기 실패: {e!r}", file=sys.stderr, flush=True)

        def briefing_ready(self):
            self.local_only()
            if briefing is None:
                raise projects_module.RegistryError(503, "설명하기를 사용할 수 없습니다.")

        def briefing_post(self, raw):
            body = self.post_body(raw)
            self.briefing_ready()
            return briefing.start(body)

        def briefing_get(self, path, query):
            self.briefing_ready()
            if path == "/api/briefing/job":
                return briefing.job
            args = [query.get(k, [None])[0] for k in ("project", "type", "report")]
            if path == "/api/briefing":
                return briefing.get(*args)
            if path == "/api/briefing/markdown":
                return briefing.markdown(*args, form=query.get("form", [None])[0])
            raise projects_module.RegistryError(404, "없는 주소입니다.")

        def do_POST(self):
            length = self.headers.get("Content-Length", "")
            raw = self.rfile.read(int(length)) if re.fullmatch(r"[0-9]{1,6}", length) and int(length) <= MAX_BODY else None
            path = urlsplit(self.path).path
            if not self.gate(path):
                return
            if path == "/api/login" and access is not None:
                return self.login(raw)
            post = {"/api/briefing": self.briefing_post, "/api/message": self.message_post}.get(path, self.registry_post)
            self.registry_call(lambda: post(raw))

        def sample_stream(self, query):
            """보고서 샘플을 SSE로 흘린다 (REPORT_DESIGN 8장의 검수 모드). 검증 없이 그대로 보내고, 렌더러가 막는다."""
            name = query.get("sample", [""])[0]
            if name not in SAMPLE_NAMES:
                return self.send_json(404, {"error": f"없는 샘플입니다. {', '.join(SAMPLE_NAMES)} 중 하나"})
            try:
                delay = min(max(int(query.get("delay", ["400"])[0]), 0), 5000) / 1000
            except ValueError:
                delay = 0.4
            report = json.loads((SAMPLES / f"report-{name}.json").read_text(encoding="utf-8"))
            datasets_path = SAMPLES / f"datasets-{name}.json"
            if not datasets_path.is_file():
                datasets_path = SAMPLES / "datasets.json"
            datasets = json.loads(datasets_path.read_text(encoding="utf-8"))
            mails_path = SAMPLES / f"mails-{name}.json"
            if not mails_path.is_file():
                mails_path = SAMPLES / "mails.json"
            # shortcut: 에이전트 이름은 샘플 데이터셋에서 뽑는다, 2단계에서 팀의 agents.conf로 바꾼다
            meta = {"title": report.get("title"), "question": report.get("question"), "datasets": datasets,
                    "agents": datasets["msg_counts_by_agent"]["labels"],
                    "mails": json.loads(mails_path.read_text(encoding="utf-8"))}
            self.send_response(200)
            for k, v in (("Content-Type", "text/event-stream; charset=utf-8"), ("Cache-Control", "no-store"),
                         ("Content-Security-Policy", CSP), ("X-Content-Type-Options", "nosniff")):
                self.send_header(k, v)
            self.end_headers()

            def event(kind, data):
                self.wfile.write(f"event: {kind}\ndata: {json.dumps(data, ensure_ascii=False)}\n\n".encode())
                self.wfile.flush()
            try:
                event("sample", meta)
                event("status", {"phase": "compose", "detail": "샘플 블록을 보내는 중"})
                for i, block in enumerate(report["blocks"]):
                    time.sleep(delay)
                    event("block", {"index": i, "block": block})
                event("done", {"report_id": report["id"], "verification": None, "usage": None})
            except (BrokenPipeError, ConnectionResetError):   # 화면에서 다른 샘플을 골랐다
                pass

        def do_GET(self):
            path, query = urlsplit(self.path).path, parse_qs(urlsplit(self.path).query)
            if not self.gate(path):
                return
            teams = dict(live)   # 요청을 처리하는 동안 목록이 바뀌지 않게
            if path == "/api/report/stream":
                return self.sample_stream(query)
            if path == "/api/registry" or path.startswith("/api/registry/"):
                return self.registry_call(lambda: self.registry_get(path, query, teams))
            if path == "/api/project":
                return self.registry_call(lambda: self.project_get(query))
            if path == "/api/briefing/markdown":
                try:
                    body = self.briefing_get(path, query).encode("utf-8", "replace")
                except projects_module.RegistryError as e:
                    return self.send_json(e.status, {"error": str(e)})
                except OSError as e:
                    return self.send_json(500, {"error": f"파일을 읽지 못했습니다: {type(e).__name__}"})
                download = {"Content-Disposition": f'attachment; filename="briefing-{query["type"][0]}.md"'}
                return self.send(200, body, "text/markdown; charset=utf-8", None if "form" in query else download)
            if path == "/api/briefing" or path.startswith("/api/briefing/"):
                return self.registry_call(lambda: self.briefing_get(path, query))
            if path == "/api/usage":
                try:
                    data = limits_module.control_center_usage(list(teams.values()))
                except Exception as e:
                    return self.send_json(500, {"providers": [], "error": f"사용량을 읽지 못했습니다: {type(e).__name__}"})
                return self.send_json(200, {**data, "briefing_calls": briefing and briefing.calls()})
            if path == "/api/projects":
                marks = registry.check_marks() if registry else ()
                with ThreadPoolExecutor(8) as pool:   # 한도 조회가 느린 팀이 있어도 시간이 더해지지 않게
                    self.send_json(200, {"now": time.time(), "projects": list(pool.map(lambda team: project(team, marks), teams.values()))})
                return
            if path == "/api/settings":
                projects = [{"team": name, "repo": str(team[0]), "maildir": str(team[2])}
                            for name, team in teams.items()]
                self.send_json(200, {"projects": projects})
                return
            if path == "/api/overview":
                muted = registry.disabled("agent_team") if registry else set()
                marks = registry.check_marks() if registry else ()

                def local(team):
                    if str(Path(team[0]).resolve()) in muted:   # 끈 모듈은 읽지 않고, 팀 이름만 남긴다
                        return {"team": team[1], "repo": str(team[0]), "attention": [], "blocked": [], "checks": [], "threads": [], "agents": [], "sent": []}
                    try:
                        return overview(team, marks)
                    except Exception as e:
                        return {"team": team[1], "repo": str(team[0]), "error": repr(e),
                                "attention": [], "blocked": [], "checks": [], "threads": [], "agents": [], "sent": []}
                with ThreadPoolExecutor(max_workers=max(1, min(8, len(teams)))) as pool:
                    cards = list(pool.map(local, teams.values()))
                data = {"now": time.time(), "teams": cards,
                        "checks_done": [{**item, "team": card["team"], "repo": card["repo"]} for card in cards for item in card.get("checks_done", [])],
                        "scan_errors": projects_module.unreadable(registry.scan_folders) if registry else []}
                for key in ("attention", "blocked", "checks", "threads", "agents"):
                    data[key] = [{**item, "team": card["team"], "repo": card["repo"]}
                                 for card in cards for item in card[key]]
                data["sent"] = sorted(({**item, "team": card["team"], "repo": card["repo"]} for card in cards for item in card["sent"]),
                                      key=lambda x: x["time"], reverse=True)[:agent_team.SENT_SHOW]
                self.send_json(200, data)
                return
            if path == "/api/issues":
                groups = {}
                for name, team in teams.items():
                    repo = Path(team[0]).resolve()
                    if off("repo", repo):
                        continue
                    group = groups.setdefault(str(repo), {"repo": str(repo), "teams": [], "path": repo})
                    group["teams"].append(name)
                def issues(group):
                    try:
                        result = issue_cache.get(group["path"])
                        return {"repo": group["repo"], "teams": group["teams"], **result}
                    except Exception as e:
                        return {"repo": group["repo"], "teams": group["teams"], "issues": [], "error": repr(e), "status": "error"}
                with ThreadPoolExecutor(max_workers=max(1, min(8, len(groups)))) as pool:
                    results = list(pool.map(issues, groups.values()))
                self.send_json(200, {"repositories": results})
                return
            if path == "/api/analysis":
                name = query.get("team", [None])[0]
                if name is None:
                    return self.send_json(400, {"error": "명시적 팀이 필요합니다. ?team=<이름>을 지정하세요."})
                team = teams.get(name)
                if team is None:
                    return self.send_json(404, {"error": "등록된 팀을 찾을 수 없습니다."})

                def safe_read(fn, fallback):
                    try:
                        return fn()
                    except Exception:
                        return fallback

                if off("repo", team[0]):
                    repo_read = issues_read = lambda repo: {"items": [], "issues": [], "error": "이 프로젝트는 Git·이슈 모듈이 꺼져 있습니다"}
                else:
                    repo_read, issues_read = repo_reader, issue_status_reader
                with ThreadPoolExecutor(max_workers=2) as pool:
                    commits_future = pool.submit(safe_read, lambda: repo_read(team[0]),
                                                 {"items": [], "error": "git 저장소 조회를 사용할 수 없습니다"})
                    issues_future = pool.submit(safe_read, lambda: issues_read(team[0]),
                                                {"issues": [], "error": "GitHub 이슈 조회를 사용할 수 없습니다", "status": "error"})
                    sources = {"commits": commits_future.result(), "issues": issues_future.result()}
                try:
                    report = agent_team.report_snapshot(team, sources)
                    checked = validate_report(report_blocks(report), report["datasets"], report["mails"],
                                              report["agents"])
                except Exception as error:
                    return self.send_json(500, {"error": f"보고서 계산을 완료하지 못했습니다: {type(error).__name__}"})
                self.send_json(200, {"team": report["team"], "datasets": report["datasets"],
                                     "agents": report["agents"],
                                     "availability": report["availability"], "blocks": checked["blocks"],
                                     "verification": checked["verification"], "warnings": checked["warnings"],
                                     "rejected": checked["rejected"]})
                return
            if path == "/api/mail":
                name, message_id = query.get("team", [None])[0], query.get("id", [None])[0]
                if name is None or message_id is None:
                    return self.send_json(400, {"error": "team과 MSG id가 필요합니다."})
                if not REPORT_MAIL_ID.fullmatch(message_id):
                    return self.send_json(400, {"error": "MSG id 형식이 올바르지 않습니다."})
                team = teams.get(name)
                if team is None:
                    return self.send_json(404, {"error": "등록된 팀을 찾을 수 없습니다."})
                message = agent_team.mail_message(team, message_id)
                if message is None:
                    return self.send_json(404, {"error": "이 팀의 메일함에서 메시지를 찾을 수 없습니다."})
                self.send_json(200, {"team": name, "message": message})
                return
            if path == "/api/state":
                name = query.get("team", [None])[0]
                if name is None and len(teams) > 1:
                    return self.send_json(400, {"error": "팀이 여러 개입니다. ?team=<이름>을 지정하세요."})
                team = next(iter(teams.values()), None) if name is None else teams.get(name)
                if team is None:
                    return self.send_json(404, {"error": f"없는 팀입니다: {name}"})
                try:
                    data = {**snapshot(*team, thread_id=query.get("thread", [None])[0], with_activity=True,
                                        marks=registry.check_marks() if registry else ()),
                            "git": {"status": "off"} if off("repo", team[0]) else repo_module.cached_git_info(team[0]),
                            "can_message": access is not None and registry is not None}
                except Exception as e:
                    return self.send_json(500, {"error": repr(e)})
                self.send_json(200, data)
                return
            f = static_file(path)
            if f:
                self.send(200, f.read_bytes(), CTYPES[f.suffix])
            else:
                self.send(404, b"not found", "text/plain")

    return H


def main():
    ap = argparse.ArgumentParser(description="agent-team 웹 대시보드")
    ap.add_argument("--repo", action="append", default=[], help="팀이 도는 프로젝트 경로. 여러 번 쓸 수 있다 (기본: cwd에서 위로 탐색)")
    ap.add_argument("--scan", action="append", default=[], metavar="폴더",
                    help=f"이 폴더 아래 2단계 깊이까지 프로젝트를 찾고 {SCAN_SEC}초마다 다시 찾는다. 여러 번 쓸 수 있다")
    ap.add_argument("--team", help="팀 이름 (기본: 저장소 폴더명)")
    ap.add_argument("--port", type=int, default=int(os.environ.get("DASH_PORT", 7777)))
    ap.add_argument("--host", default="127.0.0.1", help="기본은 이 PC에서만 접속 가능")
    ap.add_argument("--listen", nargs="?", const="127.0.0.1", metavar="주소",
                    help="원격 모드로 연다. 토큰 로그인이 필요하다. 주소를 빼면 127.0.0.1 (tailscale serve용)")
    ap.add_argument("--token-file", help="접속 토큰 파일 (기본: ~/.config/control-center/access-token)")
    args = ap.parse_args()

    try:
        loopback = args.host == "localhost" or ipaddress.ip_address(args.host).is_loopback
    except ValueError:
        loopback = False
    if not loopback and not args.listen:
        sys.exit(f"--host {args.host}는 인증 없이 밖에 열립니다. 밖에서 쓰려면 --listen {args.host}를 쓰세요.")

    folders = [Path(f).expanduser().resolve() for f in args.scan]
    for f in folders:
        if not f.is_dir():
            sys.exit(f"--scan 폴더가 없습니다: {f}")
    if folders and args.team and not args.repo:
        sys.exit("--team 은 --repo 가 하나일 때만 쓸 수 있습니다.")
    found = load_teams(args.repo, args.team) if args.repo or not folders else {}
    # --scan과 같이 이 저장소의 usage.py를 쓴다. 팀 폴더의 옛 사본은 모르는 사용률을 0%로 채운다
    teams = {name: (*t, Usage(*t, HERE.parent / "scripts" / "agent-team")) for name, t in found.items()}
    registry = projects_module.Registry(scan_folders=folders)
    briefing = Briefing(registry.path.parent / "knowledge", registry, teams)
    access = None
    if args.listen:
        try:
            access = Access(args.token_file or registry.path.parent / "access-token")
        except (OSError, ValueError) as e:
            sys.exit(f"원격 모드를 켜지 못했습니다: {e}")
    # --repo로만 띄우면 팀 목록은 그대로다
    scan = (teams, folders, set(teams), set(), registry) if folders else None
    srv = ThreadingHTTPServer((args.listen or args.host, args.port),
                              make_handler(teams, registry=registry, briefing=briefing, access=access,
                                           rescan=scan and (lambda: refresh(*scan))))
    for _, team, maildir, _ in teams.values():
        print(f"팀 {team} ({maildir})")
    if folders:
        refresh(*scan)
        threading.Thread(target=keep_scanning, args=scan, daemon=True).start()
    print(f"대시보드: http://localhost:{args.port}   (Ctrl-C로 종료)")
    if access:
        print(f"원격 모드: 로그인 토큰은 {access.path} 파일에 있습니다.")
    try:
        srv.serve_forever()
    except KeyboardInterrupt:
        pass


if __name__ == "__main__":
    main()
