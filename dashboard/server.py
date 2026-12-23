#!/usr/bin/env python3
"""agent-team 웹 대시보드.

원본 scripts/agent-team 은 건드리지 않고, 팀이 남기는 파일과 tmux 상태만 읽어서
브라우저에 보여준다. 쓰기는 이 PC에서 온 프로젝트 등록 요청(/api/registry/*)뿐이다. 표준 라이브러리만 쓴다.

  python3 dashboard/server.py                 # cwd에서 위로 올라가며 .agent-mail 을 찾음
  python3 dashboard/server.py --repo ~/proj   # 대상 프로젝트 지정
  python3 dashboard/server.py --repo ~/a --repo ~/b   # 여러 팀을 한 화면에서
  python3 dashboard/server.py --scan ~/projects       # 폴더 아래 프로젝트를 자동으로 찾음
  python3 dashboard/server.py --team featureA # 같은 저장소의 다른 팀(.agent-mail-featureA)

그다음 브라우저에서 http://localhost:7777 (WSL이면 Windows 브라우저에서 그대로 열림).
"""

import argparse
import hmac
import ipaddress
import json
import os
import re
import sys
import threading
import time
from concurrent.futures import ThreadPoolExecutor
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
        refresh, resolve, scan_teams, snapshot, tmux, tmux_sessions,
    )
    from .reports.validation import validate_report
    from .reports.briefing import Briefing
else:
    from core import limits as limits_module
    from core.limits import BACKOFF, LIMITS, LIMITS_TTL, USAGE_TTL, Limits, Usage, rate_limited, retry_after
    from modules import agent_team, projects as projects_module, repo as repo_module
    from reports.engine import calculated_blocks as report_blocks
    from modules.agent_team import (
        ACTIVE_SEC, ATTN_RE, BUSY_RE, FIELD_RE, MSG_RE, RELAY_RE, SCAN_SEC, TAIL_LINES,
        agent_state, build_threads, capture, epoch, find_repo, keep_scanning, load_teams, overview,
        parse_agents, parse_attn, parse_context, parse_inbox, parse_relay, project, read,
        refresh, resolve, scan_teams, snapshot, tmux, tmux_sessions,
    )
    from reports.validation import validate_report
    from reports.briefing import Briefing

# ── HTTP ─────────────────────────────────────────────────────────────────────

PAGES = {"/": "index.html", "/index.html": "index.html", "/style.css": "style.css",
         "/app.js": "app.js", "/render.js": "render.js", "/report.js": "report.js",
         "/views/agent-team.js": "views/agent-team.js", "/views/overview.js": "views/overview.js",
         "/views/settings.js": "views/settings.js", "/views/projects.js": "views/projects.js",
         "/views/usage.js": "views/usage.js", "/views/briefing.js": "views/briefing.js"}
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


def make_handler(live, issue_cache=None, repo_reader=None, issue_status_reader=None, registry=None, briefing=None):
    """live: {팀 이름: (repo, team, maildir, usage)}. --scan이면 실행 중에 바뀐다.
    registry가 없으면 등록 API를 끈다. 실제 설정 파일을 쓰는 것은 main()뿐이다."""
    if issue_cache is None:
        issue_cache = ISSUES
    if repo_reader is None:
        repo_reader = repo_module.commit_activity
    if issue_status_reader is None:
        issue_status_reader = repo_module.issue_status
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

        def local_only(self):
            """등록 API는 이 PC의 브라우저만 쓴다. Host도 봐야 DNS rebinding으로 토큰을 읽어 가지 못한다."""
            try:
                host = urlsplit(f"//{self.headers.get('Host', '')}").hostname
            except ValueError:
                host = None
            if not ipaddress.ip_address(self.client_address[0]).is_loopback or host not in ("localhost", "127.0.0.1", "::1"):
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

        def post_body(self, raw):
            """쓰기 요청의 공통 검사. 통과하면 JSON 객체."""
            self.local_only()
            if self.headers.get("Origin") != f"http://{self.headers.get('Host')}":
                raise projects_module.RegistryError(403, "같은 주소의 화면에서 보낸 요청만 받습니다.")
            if not hmac.compare_digest(self.headers.get("X-Control-Token", "").encode(), registry.token.encode()):
                raise projects_module.RegistryError(403, "화면을 새로 고친 뒤 다시 시도하세요.")
            if self.headers.get_content_type() != "application/json" or raw is None:
                raise projects_module.RegistryError(400, "JSON 요청이 아니거나 너무 큽니다.")
            try:
                body = json.loads(raw)
            except ValueError:
                body = None
            if not isinstance(body, dict):
                raise projects_module.RegistryError(400, "JSON 객체가 필요합니다.")
            return body

        def registry_post(self, raw):
            action = projects_module.ACTIONS.get(urlsplit(self.path).path.removeprefix("/api/registry/"))
            body = self.post_body(raw)
            if action is None:
                raise projects_module.RegistryError(404, "없는 동작입니다.")
            return action(registry, body)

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
                return briefing.markdown(*args)
            raise projects_module.RegistryError(404, "없는 주소입니다.")

        def do_POST(self):
            length = self.headers.get("Content-Length", "")
            raw = self.rfile.read(int(length)) if re.fullmatch(r"[0-9]{1,6}", length) and int(length) <= MAX_BODY else None
            post = self.briefing_post if urlsplit(self.path).path == "/api/briefing" else self.registry_post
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
            teams = dict(live)   # 요청을 처리하는 동안 목록이 바뀌지 않게
            if path == "/api/report/stream":
                return self.sample_stream(query)
            if path == "/api/registry" or path.startswith("/api/registry/"):
                return self.registry_call(lambda: self.registry_get(path, query, teams))
            if path == "/api/briefing/markdown":
                try:
                    body = self.briefing_get(path, query).encode("utf-8", "replace")
                except projects_module.RegistryError as e:
                    return self.send_json(e.status, {"error": str(e)})
                except OSError as e:
                    return self.send_json(500, {"error": f"파일을 읽지 못했습니다: {type(e).__name__}"})
                return self.send(200, body, "text/markdown; charset=utf-8",
                                 {"Content-Disposition": f'attachment; filename="briefing-{query["type"][0]}.md"'})
            if path == "/api/briefing" or path.startswith("/api/briefing/"):
                return self.registry_call(lambda: self.briefing_get(path, query))
            if path == "/api/usage":
                try:
                    data = limits_module.control_center_usage(list(teams.values()))
                except Exception as e:
                    return self.send_json(500, {"providers": [], "error": f"사용량을 읽지 못했습니다: {type(e).__name__}"})
                return self.send_json(200, {**data, "briefing_calls": briefing and briefing.calls()})
            if path == "/api/projects":
                with ThreadPoolExecutor(8) as pool:   # 한도 조회가 느린 팀이 있어도 시간이 더해지지 않게
                    self.send_json(200, {"now": time.time(), "projects": list(pool.map(project, teams.values()))})
                return
            if path == "/api/settings":
                projects = [{"team": name, "repo": str(team[0]), "maildir": str(team[2])}
                            for name, team in teams.items()]
                self.send_json(200, {"projects": projects})
                return
            if path == "/api/overview":
                def local(team):
                    try:
                        return overview(team)
                    except Exception as e:
                        return {"team": team[1], "repo": str(team[0]), "error": repr(e),
                                "attention": [], "threads": [], "agents": []}
                with ThreadPoolExecutor(max_workers=max(1, min(8, len(teams)))) as pool:
                    cards = list(pool.map(local, teams.values()))
                data = {"now": time.time(), "teams": cards,
                        "scan_errors": projects_module.unreadable(registry.scan_folders) if registry else []}
                for key in ("attention", "threads", "agents"):
                    data[key] = [{**item, "team": card["team"], "repo": card["repo"]}
                                 for card in cards for item in card[key]]
                self.send_json(200, data)
                return
            if path == "/api/issues":
                groups = {}
                for name, team in teams.items():
                    repo = Path(team[0]).resolve()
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

                with ThreadPoolExecutor(max_workers=2) as pool:
                    commits_future = pool.submit(safe_read, lambda: repo_reader(team[0]),
                                                 {"items": [], "error": "git 저장소 조회를 사용할 수 없습니다"})
                    issues_future = pool.submit(safe_read, lambda: issue_status_reader(team[0]),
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
                    data = {**snapshot(*team, thread_id=query.get("thread", [None])[0], with_activity=True), "git": repo_module.cached_git_info(team[0])}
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
    args = ap.parse_args()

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
    srv = ThreadingHTTPServer((args.host, args.port), make_handler(teams, registry=registry, briefing=briefing))
    for _, team, maildir, _ in teams.values():
        print(f"팀 {team} ({maildir})")
    if folders:
        scan = (teams, folders, set(teams), set())
        refresh(*scan)
        threading.Thread(target=keep_scanning, args=scan, daemon=True).start()
    print(f"대시보드: http://localhost:{args.port}   (Ctrl-C로 종료)")
    try:
        srv.serve_forever()
    except KeyboardInterrupt:
        pass


if __name__ == "__main__":
    main()
