#!/usr/bin/env python3
"""agent-team 웹 대시보드 (읽기 전용).

원본 scripts/agent-team 은 건드리지 않고, 팀이 남기는 파일과 tmux 상태만 읽어서
브라우저에 보여준다. 표준 라이브러리만 쓴다.

  python3 dashboard/server.py                 # cwd에서 위로 올라가며 .agent-mail 을 찾음
  python3 dashboard/server.py --repo ~/proj   # 대상 프로젝트 지정
  python3 dashboard/server.py --repo ~/a --repo ~/b   # 여러 팀을 한 화면에서
  python3 dashboard/server.py --scan ~/projects       # 폴더 아래 프로젝트를 자동으로 찾음
  python3 dashboard/server.py --team featureA # 같은 저장소의 다른 팀(.agent-mail-featureA)

그다음 브라우저에서 http://localhost:7777 (WSL이면 Windows 브라우저에서 그대로 열림).
"""

import argparse
import json
import os
import re
import subprocess
import sys
import threading
import time
import urllib.error
from concurrent.futures import ThreadPoolExecutor
from http.server import BaseHTTPRequestHandler, ThreadingHTTPServer
from pathlib import Path
from email.utils import parsedate_to_datetime
from urllib.parse import parse_qs, urlsplit

HERE = Path(__file__).resolve().parent

# 에이전트 CLI가 일하는 중일 때 화면 하단에 찍는 문구
BUSY_RE = re.compile(r"esc to interrupt|esc to cancel|working \(|thinking…|thinking\.\.\.", re.I)
ACTIVE_SEC = 8          # 마지막 출력이 이 안이면 "작업 중"으로 본다
TAIL_LINES = 40         # 카드에 실어 보낼 화면 줄 수
SCAN_SEC = 10           # --scan 폴더를 다시 찾는 간격
USAGE_TTL = 30          # usage.py 결과 캐시 (세션 로그를 통째로 읽어서 비쌈)
LIMITS_TTL = 5 * 60     # 한도 조회가 성공하면 이만큼 다시 묻지 않는다
BACKOFF = (10 * 60, 60 * 60)   # 조회가 실패하면 처음 쉬는 시간, 두 배씩 늘려 이 최대까지


# ── 경로 결정 (_resolve.sh 와 같은 규칙) ──────────────────────────────────────

def find_repo(start):
    p = Path(start).resolve()
    for d in [p, *p.parents]:
        if (d / ".agent-mail").is_dir() or any(x.is_dir() for x in d.glob(".agent-mail-*")):
            return d
    return None


def resolve(repo_arg, team_arg):
    repo = Path(repo_arg).expanduser().resolve() if repo_arg else find_repo(os.getcwd())
    if repo is None:
        sys.exit("`.agent-mail`을 찾지 못했습니다. --repo 로 프로젝트 경로를 지정하세요.")
    default_team = repo.name
    team = team_arg or os.environ.get("TEAM") or default_team
    maildir = repo / (".agent-mail" if team == default_team else f".agent-mail-{team}")
    if not maildir.is_dir():
        sys.exit(f"메일함이 없습니다: {maildir}")
    return repo, team, maildir


# ── 파일 파싱 ────────────────────────────────────────────────────────────────

MSG_RE = re.compile(r"^## (MSG-\d+)\s*$")
FIELD_RE = re.compile(r"^([A-Za-z-]+):\s*(.*)$")
RELAY_RE = re.compile(r"^\[([^\]]+)\] (MSG-\d+):? (.*)$")
ATTN_RE = re.compile(r"^(MSG-\d+):\s*(.*)$")


def read(path):
    try:
        return path.read_text(encoding="utf-8", errors="replace")
    except OSError:
        return ""


def parse_inbox(text):
    """lib.parse_inbox 와 같은 형식. lib를 import하지 않는 건 MAILDIR 전역에 묶여 있어서."""
    msgs, lines, i = [], text.splitlines(), 0
    while i < len(lines):
        m = MSG_RE.match(lines[i])
        if not m:
            i += 1
            continue
        mid, i, fields = m.group(1), i + 1, {}
        while i < len(lines) and FIELD_RE.match(lines[i]):
            k, v = FIELD_RE.match(lines[i]).groups()
            fields[k] = v
            i += 1
        body = []
        while i < len(lines) and lines[i].strip() != "---":
            body.append(lines[i])
            i += 1
        i += 1
        msgs.append({
            "id": mid,
            "from": fields.get("From", "").strip(),
            "to": [x.strip() for x in fields.get("To", "").split(",") if x.strip()],
            "reply_to": fields.get("Reply-To", "").strip() or None,
            "subject": fields.get("Subject", "").strip(),
            "time": fields.get("Time", "").strip(),
            "body": "\n".join(body).strip("\n"),
        })
    return msgs


def parse_relay(text):
    """relay.log에서 메일별 알림 결과를 뽑는다. {MSG-id: [{to, state, time}]} (문구는 watch.py 기준)"""
    out = {}
    for line in text.splitlines():
        m = RELAY_RE.match(line)
        if not m:
            continue
        ts, mid, rest = m.groups()
        session = re.search(r"=[^/\s]+/([^:\s]+):", rest)
        to = session.group(1) if session else None
        if "알림 전송 (" in rest:
            state = "sent"
        elif "자동 배달 실패" in rest:
            state = "failed"
        elif "자동 배달 안 함" in rest:
            state = "held"
        elif "알 수 없는 수신자" in rest:
            name = re.search(r"'([^']*)'", rest)
            state, to = "unknown", name.group(1) if name else None
        else:
            continue
        out.setdefault(mid, []).append({"to": to, "state": state, "time": ts})
    return out


def parse_attn(lines):
    out = {}
    for line in lines:
        m = ATTN_RE.match(line)
        if m:
            out.setdefault(m.group(1), []).append(m.group(2))
    return out


def epoch(text):
    """메일의 Time(서버 현지 시각) -> epoch. 브라우저 시간대와 무관하게 대기 시간을 계산하려고 둔다."""
    try:
        return time.mktime(time.strptime(text, "%Y-%m-%d %H:%M"))
    except (ValueError, OverflowError):
        return None


def build_threads(msgs):
    by_id = {m["id"]: m for m in msgs}
    children = {}
    for m in msgs:
        if m["reply_to"]:
            children.setdefault(m["reply_to"], []).append(m)

    threads = []
    for root in (m for m in msgs if not m["reply_to"] or m["reply_to"] not in by_id):
        flat, stack = [], [(c, 1) for c in reversed(children.get(root["id"], []))]
        while stack:
            c, d = stack.pop()
            flat.append({**c, "depth": d})
            stack.extend((g, d + 1) for g in reversed(children.get(c["id"], [])))
        direct = {c["from"] for c in children.get(root["id"], [])}
        missing = [r for r in root["to"] if r not in direct]
        last = max([root["time"]] + [c["time"] for c in flat])
        threads.append({**root, "depth": 0, "replies": flat,
                        "status": "open" if missing else "done",
                        "missing": missing, "last": last})
    threads.sort(key=lambda t: t["last"], reverse=True)
    threads.sort(key=lambda t: t["status"] != "open")
    return threads


def parse_agents(text):
    agents = []
    for line in text.splitlines():
        line = line.strip()
        if not line or line.startswith("#"):
            continue
        parts = line.split(":")
        if len(parts) >= 3:
            agents.append({"name": parts[0].strip(), "cli": parts[1].strip(),
                           "model": ":".join(parts[2:]).strip()})
    return agents


def parse_context(text):
    sections, cur = {}, None
    for line in text.splitlines():
        m = re.match(r"^##\s+(\S+)", line)
        if m:
            cur = m.group(1)
            sections[cur] = []
        elif cur:
            sections[cur].append(line)
    return {k: "\n".join(v).strip() for k, v in sections.items()}


# ── tmux ─────────────────────────────────────────────────────────────────────

def tmux(*args):
    try:
        r = subprocess.run(["tmux", *args], capture_output=True, text=True, timeout=3)
        return r.stdout if r.returncode == 0 else None
    except (OSError, subprocess.TimeoutExpired):
        return None


def tmux_sessions():
    """{세션 이름: 마지막 출력 epoch}"""
    out = tmux("list-windows", "-a", "-F", "#{session_name}\t#{window_activity}")
    res = {}
    for line in (out or "").splitlines():
        name, _, act = line.partition("\t")
        try:
            res[name] = max(res.get(name, 0), int(act))
        except ValueError:
            pass
    return res


def capture(session):
    # '=세션' 뒤 콜론을 꼭 붙인다 (tmux 3.4 대상 파싱 버그, watch.py 주석 참고)
    out = tmux("capture-pane", "-p", "-J", "-t", f"={session}:", "-S", f"-{TAIL_LINES * 3}")
    if out is None:
        return []
    lines = out.rstrip("\n").splitlines()
    while lines and not lines[-1].strip():
        lines.pop()
    return lines[-TAIL_LINES:]


# ── usage.py 재사용 ──────────────────────────────────────────────────────────

def retry_after(e):
    """Retry-After 헤더(초 또는 HTTP 날짜)를 초로. 없거나 못 읽으면 None."""
    v = getattr(e, "headers", None) and e.headers.get("Retry-After")
    if not v:
        return None
    try:
        return max(0.0, float(v))
    except ValueError:
        try:
            return max(0.0, parsedate_to_datetime(v).timestamp() - time.time())
        except (TypeError, ValueError):
            return None


def rate_limited(e):
    if isinstance(e, urllib.error.HTTPError):
        return e.code == 429
    return isinstance(e, (urllib.error.URLError, TimeoutError, ConnectionError))


class Limits:
    """한도(claude, codex)는 계정 단위다. 팀마다 조회하면 팀 수만큼 요청이 몰려 429가 나므로
    서버 전체에서 하나만 두고 모든 팀이 같은 결과를 쓴다."""

    def __init__(self):
        self.lock = threading.Lock()
        self.state = {}

    def get(self, mod):
        out = {}
        with self.lock:
            now = time.time()
            for cli in ("claude", "codex"):
                s = self.state.setdefault(cli, {"value": None, "at": None, "next": 0, "wait": 0, "error": None})
                if now >= s["next"]:
                    try:
                        s.update(value=getattr(mod, f"{cli}_limits")(), at=now, next=now + LIMITS_TTL, wait=0, error=None)
                    except Exception as e:  # 토큰 만료 같은 오류도 30초마다 묻지 않도록 똑같이 쉰다
                        s["wait"] = min(s["wait"] * 2 or BACKOFF[0], BACKOFF[1])
                        ra = retry_after(e)
                        s["next"] = now + (s["wait"] if ra is None else ra)
                        s["error"] = "조회 제한 중" if rate_limited(e) else f"조회 불가 ({type(e).__name__})"
                retry = s["next"] if s["error"] else None
                if s["value"] is None:
                    out[cli] = {"error": s["error"], "retry_at": retry}
                    continue
                info = dict(s["value"])
                plan = info.pop("_plan", None)
                out[cli] = {"plan": plan, "at": s["at"], "stale": bool(s["error"]), "retry_at": retry,
                            "windows": [{"label": k, "pct": v[0], "resets": v[1]} for k, v in info.items()]}
        return out


LIMITS = Limits()


class Usage:
    def __init__(self, repo, team, maildir, script_dir=None):
        self.mod = None
        self.err = None
        self.cache = (0, None)
        self.lock = threading.Lock()
        script_dir = script_dir or repo / "scripts" / "agent-team"
        if not (script_dir / "usage.py").exists():
            self.err = "scripts/agent-team/usage.py 없음"
            return
        os.environ.update(MAILDIR=str(maildir), TEAM=team, REPO_ROOT=str(repo))
        sys.path.insert(0, str(script_dir))
        # usage와 lib는 import할 때의 환경변수에 묶인다. 팀마다 새로 불러와야 다른 팀 메일함을 보지 않는다.
        for name in ("usage", "lib"):
            sys.modules.pop(name, None)
        try:
            import usage  # noqa: E402  (lib.MAILDIR가 위 환경변수를 읽음)
            self.mod = usage
        except Exception as e:
            self.err = f"usage.py import 실패: {e}"

    def get(self):
        if not self.mod:
            return {"error": self.err}
        with self.lock:
            at, data = self.cache
            if data is not None and time.time() - at < USAGE_TTL:
                return data
            data = {"tokens": {}, "limits": {}, "error": None}
            try:
                for name, (tot, _rl, mtime) in self.mod.collect().items():
                    data["tokens"][name] = {**tot, "mtime": mtime}
            except Exception as e:
                data["error"] = f"토큰 집계 실패: {type(e).__name__}"
            try:
                data["limits"] = LIMITS.get(self.mod)
                data["limits_at"] = min((v["at"] for v in data["limits"].values() if v.get("at")), default=None)
            except Exception as e:
                data["error"] = f"한도 조회 실패: {type(e).__name__}"
            self.cache = (time.time(), data)
            return data


# ── 상태 조립 ────────────────────────────────────────────────────────────────

def agent_state(a, sess_act, lines, pending, limits, now):
    if sess_act is None:
        return "off", "꺼짐"
    lim = limits.get({"antigravity": "agy"}.get(a["cli"], a["cli"])) or {}
    if any(w.get("pct", 0) >= 100 for w in lim.get("windows", [])):
        return "limit", "한도 소진"
    tail_txt = "\n".join(lines[-6:])
    if BUSY_RE.search(tail_txt) or now - sess_act < ACTIVE_SEC:
        return "busy", "작업 중"
    if pending:
        return "waiting", "처리할 메일 있음"
    return "idle", "쉬는 중"


def snapshot(repo, team, maildir, usage):
    now = time.time()
    agents = parse_agents(read(maildir / "agents.conf"))
    msgs = parse_inbox(read(maildir / "inbox.md"))
    needs_attn = [l for l in read(maildir / "NEEDS_ATTN").splitlines() if l.strip()]
    relay_text = read(maildir / "relay.log")
    attn, delivery = parse_attn(needs_attn), parse_relay(relay_text)
    for m in msgs:
        m.update(ts=epoch(m["time"]), attn=attn.get(m["id"], []), delivery=delivery.get(m["id"], []))
    threads = build_threads(msgs)
    # 오래된 스레드는 자르되, 직접 확인이 필요한 것은 잘리지 않게 남긴다
    shown = threads[:60] + [t for t in threads[60:] if any(m["attn"] for m in [t, *t["replies"]])]
    sessions = tmux_sessions()
    u = usage.get()
    limits = u.get("limits", {}) if isinstance(u, dict) else {}

    handoff = read(maildir / "handoff").split()
    out_agents = []
    for a in agents:
        sess = f"{team}/{a['name']}"
        act = sessions.get(sess)
        lines = capture(sess) if act is not None else []
        pending = [{"id": t["id"], "subject": t["subject"], "from": t["from"]}
                   for t in threads if a["name"] in t["missing"]]
        working_on = [{"id": t["id"], "subject": t["subject"], "to": t["missing"]}
                      for t in threads if t["from"] == a["name"] and t["status"] == "open"]
        state, label = agent_state(a, act, lines, pending, limits, now)
        out_agents.append({
            **a, "session": sess, "state": state, "label": label,
            "last_output": act, "tail": lines, "pending": pending,
            "delegated": working_on,
            "tokens": (u.get("tokens") or {}).get(a["name"]) if isinstance(u, dict) else None,
        })

    return {
        "now": now, "team": team, "repo": str(repo), "maildir": str(maildir),
        "tmux_ok": tmux("-V") is not None,
        "agents": out_agents,
        "threads": shown,
        "thread_counts": {"open": sum(t["status"] == "open" for t in threads), "total": len(threads)},
        "context": parse_context(read(maildir / "context.md")),
        "relay": relay_text.splitlines()[-60:],
        "needs_attn": needs_attn,
        "handoff": handoff[:2] if len(handoff) >= 2 else None,
        "usage": u,
    }


def project(team):
    """홈 카드 한 장. 한 팀을 읽지 못해도 나머지 팀은 보이게 오류를 카드에 담는다."""
    out = {"team": team[1], "repo": str(team[0])}
    try:
        s = snapshot(*team)
    except Exception as e:
        return {**out, "error": repr(e)}
    states = [a["state"] for a in s["agents"]]
    return {**out, "agents": len(states), "busy": states.count("busy"), "limited": states.count("limit"),
            "open": s["thread_counts"]["open"], "needs_attn": len(s["needs_attn"])}


def load_teams(repos, team):
    """{팀 이름: (repo, team, maildir)}. repo가 여럿이면 팀 이름은 폴더명이다 (환경변수 TEAM도 쓰지 않는다)."""
    if len(repos) < 2:
        found = [resolve(repos[0] if repos else None, team)]
    elif team:
        sys.exit("--team 은 --repo 가 하나일 때만 쓸 수 있습니다.")
    else:
        found = [resolve(r, Path(r).expanduser().resolve().name) for r in repos]
    teams = {}
    for t in found:
        if t[1] in teams:   # tmux 세션 이름(<팀>/<에이전트>)도 겹쳐서 구분할 수 없다
            sys.exit(f"팀 이름이 겹칩니다: {t[1]} ({teams[t[1]][0]}, {t[0]})")
        teams[t[1]] = t
    return teams


def scan_teams(folders):
    """폴더 아래 1~2단계 깊이의 프로젝트에 있는 메일함 -> [(repo, team, maildir)]"""
    found = {}
    for folder in folders:
        for pattern in ("*/.agent-mail", "*/.agent-mail-?*", "*/*/.agent-mail", "*/*/.agent-mail-?*"):
            for d in sorted(folder.glob(pattern)):
                if os.path.isdir(d):
                    repo = d.parent.resolve()   # 링크로 들어와도 같은 팀으로 본다 (_resolve.sh 와 같은 규칙)
                    found[repo / d.name] = (repo, d.name.removeprefix(".agent-mail-") if d.name != ".agent-mail" else repo.name, repo / d.name)
    return list(found.values())


def refresh(teams, folders, fixed, clashes):
    """teams를 찾은 결과에 맞춘다. 그대로 있는 팀의 항목은 건드리지 않고, fixed(--repo로 준 팀)는 빼지 않는다."""
    found = scan_teams(folders)
    maildirs = {t[2] for t in found}
    for name in [n for n, t in teams.items() if n not in fixed and t[2] not in maildirs]:
        print(f"팀 빠짐: {name} ({teams.pop(name)[2]})", flush=True)
    for t in found:
        if t[1] not in teams:
            # 찾았다는 이유만으로 남의 폴더에 있는 코드를 실행하지 않는다. usage.py는 이 저장소 것을 쓴다
            teams[t[1]] = (*t, Usage(*t, HERE.parent / "scripts" / "agent-team"))
            print(f"팀 {t[1]} ({t[2]})", flush=True)
        elif teams[t[1]][2] != t[2] and t[2] not in clashes:   # tmux 세션 이름도 겹쳐서 구분할 수 없다
            clashes.add(t[2])
            print(f"팀 이름이 겹쳐서 뺍니다: {t[1]} ({t[2]}, 이미 있는 팀: {teams[t[1]][2]})", file=sys.stderr, flush=True)


def keep_scanning(*args):
    while True:
        time.sleep(SCAN_SEC)
        try:
            refresh(*args)
        except Exception as e:   # 한 번 실패해도 다음 차례에 다시 찾는다
            print(f"프로젝트 찾기 실패: {e!r}", file=sys.stderr, flush=True)


# ── HTTP ─────────────────────────────────────────────────────────────────────

PAGES = {"/": "index.html", "/index.html": "index.html", "/style.css": "style.css",
         "/app.js": "app.js", "/render.js": "render.js", "/report.js": "report.js"}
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


def make_handler(live):
    """live: {팀 이름: (repo, team, maildir, usage)}. --scan이면 실행 중에 바뀐다."""
    class H(BaseHTTPRequestHandler):
        def log_message(self, *a):
            pass

        def send(self, code, body, ctype):
            self.send_response(code)
            self.send_header("Content-Type", ctype)
            self.send_header("Cache-Control", "no-store")
            self.send_header("Content-Security-Policy", CSP)
            self.send_header("X-Content-Type-Options", "nosniff")
            self.send_header("Content-Length", str(len(body)))
            self.end_headers()
            self.wfile.write(body)

        def send_json(self, code, data):
            self.send(code, json.dumps(data, ensure_ascii=False).encode(), "application/json")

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
            if path == "/api/projects":
                with ThreadPoolExecutor(8) as pool:   # 한도 조회가 느린 팀이 있어도 시간이 더해지지 않게
                    self.send_json(200, {"now": time.time(), "projects": list(pool.map(project, teams.values()))})
                return
            if path == "/api/state":
                name = query.get("team", [None])[0]
                if name is None and len(teams) > 1:
                    return self.send_json(400, {"error": "팀이 여러 개입니다. ?team=<이름>을 지정하세요."})
                team = next(iter(teams.values()), None) if name is None else teams.get(name)
                if team is None:
                    return self.send_json(404, {"error": f"없는 팀입니다: {name}"})
                try:
                    data = snapshot(*team)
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
    ap = argparse.ArgumentParser(description="agent-team 웹 대시보드 (읽기 전용)")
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
    teams = {name: (*t, Usage(*t)) for name, t in found.items()}
    srv = ThreadingHTTPServer((args.host, args.port), make_handler(teams))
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
