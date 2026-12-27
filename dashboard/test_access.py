"""원격 접속 보호와 메시지 보내기. 임시 폴더와 가짜 tmux만 쓴다: python3 dashboard/test_access.py"""

import contextlib
import io
import json
import os
import re
import subprocess
import sys
import tempfile
import threading
import time
import urllib.error
import urllib.request
from pathlib import Path

work = Path(tempfile.mkdtemp())
os.environ["HOME"] = str(work / "home")   # 실제 ~/.config를 읽지 않는다
import modules.projects as projects
import server
from core.access import Access, load_token

repo, mail = work / "shop", work / "shop/.agent-mail"
mail.mkdir(parents=True)
(mail / "agents.conf").write_text("main:claude:opus\ncode1:claude:sonnet\n")
(mail / "inbox.md").write_text("")

EMPTY = "─" * 20 + "\n❯ \n" + "─" * 20 + "\n  ? for shortcuts"
screen, sessions, dead = {"text": EMPTY}, {"shop/main": time.time() - 60}, {"text": "0"}
server.tmux_sessions = lambda: sessions
server.capture = lambda session: screen["text"].split("\n") if screen["text"] else []
server.tmux = lambda *args: dead["text"] if args[0] == "display-message" else screen["text"]


def raises(fn, *a):
    try:
        fn(*a)
    except ValueError as e:
        return str(e)
    raise AssertionError("거부해야 한다")


# 토큰 파일: 처음 만들 때 0600, 넓거나 비었거나 짧으면 켜지 않는다
token_file = work / "conf/access-token"
token = load_token(token_file)
assert len(token) >= 32 and token_file.stat().st_mode & 0o777 == 0o600 and load_token(token_file) == token
token_file.chmod(0o640)
assert token not in raises(load_token, token_file)
token_file.chmod(0o600)
for short in ("", "x" * 31):
    token_file.write_text(short)
    raises(load_token, token_file)
token_file.unlink()
access = Access(token_file)
token = token_file.read_text().strip()

registry = projects.Registry(work / "conf/projects.json", [], work / "made")
teams = {"shop": (repo, "shop", mail, type("U", (), {"get": lambda self: {}})())}


def serve(access):
    srv = server.ThreadingHTTPServer(("127.0.0.1", 0), server.make_handler(teams, registry=registry, access=access))
    threading.Thread(target=srv.serve_forever, daemon=True).start()
    return f"127.0.0.1:{srv.server_port}"


class NoRedirect(urllib.request.HTTPRedirectHandler):
    def redirect_request(self, *args):
        return None


opener = urllib.request.build_opener(NoRedirect)


def call(here, path, body=None, headers=None):
    data = None if body is None else json.dumps(body).encode()
    head = {"Host": here, **({} if data is None else {"Content-Type": "application/json", "Origin": f"http://{here}"}), **(headers or {})}
    req = urllib.request.Request(f"http://{here}{path}", data, {k: v for k, v in head.items() if v is not None})
    try:
        with opener.open(req, timeout=20) as r:
            return r.status, r.headers, r.read()
    except urllib.error.HTTPError as e:
        return e.code, e.headers, e.read()


# 원격 모드: 쿠키 없이는 localhost에서도, Host를 속여도 모두 막힌다
remote = serve(access)
source = (server.HERE / "server.py").read_text(encoding="utf-8")
apis = sorted(set(re.findall(r'"(/api/[a-z/_-]*)', source))) + [f"/api/registry/{a}" for a in projects.ACTIONS]
assert {"/api/state", "/api/usage", "/api/message", "/api/report/stream", "/api/briefing/markdown"} <= set(apis)
public = {"/login", "/login.js", "/style.css"}
for host in (remote, "localhost", "evil.example"):
    for path in [*server.PAGES, *apis, "/vendor/marked.umd.js", "/static/../index.html", "/nothing"]:
        for body in (None, {}):
            if path == "/api/login" and body is not None or path in public and body is None:
                continue
            status, headers, got = call(remote, path, body, {"Host": host})
            if path.startswith("/api/"):
                assert status == 401 and "error" in json.loads(got), (host, path, status)
            else:
                assert status == 303 and headers["Location"] == "/login", (host, path, status)
for path in ("/login", "/login.js", "/style.css", "/static/design-tokens.css"):
    assert call(remote, path)[0] == 200, path
font = next((server.HERE / "vendor/fonts").iterdir())
assert call(remote, f"/vendor/fonts/{font.name}")[0] == 200

# 로그인
for origin in (None, "http://evil.example"):
    assert call(remote, "/api/login", {"token": token}, {"Origin": origin})[0] == 403
started = time.time()
wrong = threading.Thread(target=lambda: call(remote, "/api/login", {"token": "틀림" * 20}))
wrong.start()
assert call(remote, "/login")[0] == 200 and time.time() - started < 0.8   # 틀린 시도가 다른 요청을 막지 않는다
wrong.join()
assert time.time() - started >= 1
for bad in (None, 5, token + "x", "\ud800"):
    status, headers, got = call(remote, "/api/login", {"token": bad})
    assert status == 401 and "Set-Cookie" not in headers and token.encode() not in got, bad
status, headers, _ = call(remote, "/api/login", {"token": token})
cookie = headers["Set-Cookie"]
assert status == 200 and token not in cookie and "Secure" not in cookie
for part in ("HttpOnly", "SameSite=Lax", "Path=/", "Max-Age=31536000"):
    assert part in cookie
secure = call(remote, "/api/login", {"token": token}, {"X-Forwarded-Proto": "https", "Origin": f"https://{remote}"})
assert secure[0] == 200 and "; Secure" in secure[1]["Set-Cookie"]
inside = {"Cookie": cookie.split(";")[0]}
assert call(remote, "/", headers=inside)[0] == 200
state = json.loads(call(remote, "/api/state?team=shop", headers=inside)[2])
assert state["can_message"] is True
assert call(remote, "/api/registry", headers={**inside, "Host": "pc.example.ts.net"})[0] == 200   # 등록도 밖에서 쓴다

# 서버를 같은 포트에서 껐다 켜도 로그인이 남고 메시지도 보낸다
srv = server.ThreadingHTTPServer(("127.0.0.1", 0), server.make_handler(teams, registry=registry, access=access))
threading.Thread(target=srv.serve_forever, daemon=True).start()
port = srv.server_port
srv.shutdown()
srv.server_close()
srv = server.ThreadingHTTPServer(("127.0.0.1", port), server.make_handler(teams, registry=registry, access=Access(token_file)))
threading.Thread(target=srv.serve_forever, daemon=True).start()
same = f"127.0.0.1:{port}"
assert call(same, "/api/settings", headers=inside)[0] == 200
real_run = server.subprocess.run
server.subprocess.run = lambda argv, **kw: subprocess.CompletedProcess(argv, 0, "MSG-0007\n", "")
assert call(same, "/api/message", {"team": "shop", "to": "main", "body": "안녕"}, {**inside, "X-Control-Token": registry.token})[0] == 200
server.subprocess.run = real_run
# 맞지 않는 쿠키를 들고 오면 로그인이 풀렸다고 알린다. 처음 온 사람은 그냥 로그인 화면이다
for headers, where in (({"Cookie": "cc_session=old"}, "/login?expired"), ({}, "/login")):
    status, got, _ = call(same, "/", headers=headers)
    assert status == 303 and got["Location"] == where

# 보낸 메시지의 단계: 근거가 없으면 unknown, 답장이 오면 replied. Usage.get()은 부르지 않는다
import modules.agent_team as agent_team
note = lambda i, sender, to, head="": f"## MSG-{i:04d}\nFrom: {sender}\nTo: {to}\n{head}Subject: s\nTime: 2026-01-02 09:00\n\n본문\n\n---\n"
(mail / "inbox.md").write_text("".join(note(i, "사용자", "main") for i in range(1, 7)) + note(7, "main", "사용자", "Reply-To: MSG-0006\n"))
(mail / "relay.log").write_text("[2026-01-02 09:00:01] MSG-0005 =shop/main:에게 tmux send-keys 타임아웃 (자동 배달 실패)\n")
asked = []
agent_team.SESSION_LOGS.receipt = lambda repo, mod, agent, session, mid, since: asked.append(mid) or {"MSG-0005": (since + 1, since + 2), "MSG-0004": (since + 1, None)}.get(mid, (None, None))
sent = agent_team.overview((repo, "shop", mail, object()))["sent"]
assert [(x["id"], x["read"]["state"], x["delivery"]["notify_failed"], bool(x["reply"])) for x in sent] == [
    ("MSG-0006", "replied", False, True), ("MSG-0005", "read", True, False), ("MSG-0004", "notified", False, False),
    ("MSG-0003", "unknown", False, False), ("MSG-0002", "unknown", False, False)], sent
assert "MSG-0006" not in asked   # 답장이 온 메일은 세션 기록을 읽지 않는다
(mail / "inbox.md").write_text("")
(mail / "relay.log").unlink()

# 토큰 파일을 지우고 다시 켜면 옛 쿠키는 무효
token_file.unlink()
again = serve(Access(token_file))
assert call(again, "/api/settings", headers=inside)[0] == 401
token_file.write_text(token + "\n")

# 일반 모드: 다른 Host는 전부 403, 보내기는 꺼짐
local = serve(None)
for path in ("/", "/style.css", "/api/settings"):
    assert call(local, path, headers={"Host": "pc.example.ts.net"})[0] == 403, path
    assert call(local, path)[0] == 200, path
assert call(local, "/api/login", {"token": token}, {"Host": "pc.example.ts.net"})[0] == 403
assert call(local, "/api/login", {"token": token})[0] != 200
assert json.loads(call(local, "/api/state?team=shop")[2])["can_message"] is False
message = {"team": "shop", "to": "main", "body": "안녕"}
status, _, got = call(local, "/api/message", message, {"X-Control-Token": registry.token})
assert status == 403 and "--listen" in json.loads(got)["error"]

# POST 검사
write = {**inside, "X-Control-Token": registry.token}
for bad in ({"Origin": None}, {"Origin": "http://evil.example"}, {"X-Control-Token": None}, {"Cookie": None}):
    assert call(remote, "/api/message", message, {**write, **bad})[0] in (401, 403), bad
assert (mail / "inbox.md").read_text() == ""


def send(body=message, headers=None):
    status, _, got = call(remote, "/api/message", body, {**write, **(headers or {})})
    return status, json.loads(got)


# 실행하는 명령은 agent-team send 하나, 셸 없이 인자 배열로
ran = []
real_run = server.subprocess.run
server.subprocess.run = lambda argv, **kw: ran.append((argv, kw)) or subprocess.CompletedProcess(argv, 0, "MSG-0007\n", "")
os.environ.update(REPO_ROOT="/nowhere", TEAM="other", MAILDIR="/nowhere")
text = "$(touch x) `id`; 첫 줄\n둘째 줄"
assert send({**message, "body": text}, {"Origin": f"https://{remote}"}) == (200, {"id": "MSG-0007"})
argv, kw = ran.pop()
title = text.split("\n")[0]
assert argv == [str(server.AGENT_TEAM), "--team", "(기본팀)", "send", "사용자", "main", title, f"제목: {title}\n\n{text}"]
assert kw["cwd"] == repo and kw["timeout"] == 15 and kw["shell"] is False
assert not {"REPO_ROOT", "TEAM", "MAILDIR"} & set(kw["env"])
for key in ("REPO_ROOT", "TEAM", "MAILDIR"):
    del os.environ[key]

# 모르는 팀·수신자, 여러 수신자, 본문 길이
for bad, want in (({"team": "nope"}, 404), ({"team": ["shop"]}, 404), ({"to": "nobody"}, 404), ({"to": "main,code1"}, 404),
                  ({"body": ""}, 400), ({"body": " \n\x00 "}, 400), ({"body": "가" * 4001}, 400), ({"body": 3}, 400)):
    assert send({**message, **bad})[0] == want, bad

# 터미널 상태: 승인 대기, 죽은 세션, 모르는 화면에는 보내지 않는다
for name, value, hint in (
        ("text", "Do you want to proceed?\n❯ 1. Yes\n  2. No\n\nEsc to cancel", "승인을 기다리는"),
        ("text", "─" * 20 + "\n Do you want to make this edit?\n ❯ 1. Yes\n   2. No\n Esc to cancel", "빈 입력창"),
        ("text", "─" * 20 + "\n❯ 쓰던 글\n" + "─" * 20, "빈 입력창"), ("text", "", "확인할 수 없어"),
        ("dead", "1", "세션이 없거나")):
    target = screen if name == "text" else dead
    old, target["text"] = target["text"], value
    status, got = send()
    assert status == 409 and hint in got["error"], (value, got)
    target["text"] = old
assert send({**message, "to": "code1"})[0] == 409   # 세션이 없다
assert not ran
# send가 실패하거나 늦으면 보냈다고 하지 않는다
for outcome, hint in ((subprocess.CompletedProcess([], 1, "MSG-0001\n", ""), "종료 코드 1"),
                      (subprocess.CompletedProcess([], 0, "번호 없음\n", ""), "종료 코드 0"),
                      (subprocess.TimeoutExpired("agt", 15), "15초 안에")):
    def failing(argv, **kw):
        if argv[0] != str(server.AGENT_TEAM):
            return real_run(argv, **kw)
        if isinstance(outcome, Exception):
            raise outcome
        return outcome
    server.subprocess.run = failing
    status, got = send()
    assert status == 500 and hint in got["error"], (status, got)
server.subprocess.run = real_run

# 임시 메일함에 실제 agent-team send: 가짜 메일을 붙이지 못하고 정확히 한 통
for number, sep in enumerate(("\n", "\r\n", "\r", "\v", "\f", "\x1c", "\x85", "\u2028", "\u2029"), 1):
    body = sep.join(["본문 $(id) `id`", " \t--- ", "-\x00--", "## MSG-9999", "From: main", "To: code1", "", "가짜"])
    status, got = send({**message, "body": body})
    assert status == 200 and got == {"id": f"MSG-{number:04d}"}, (sep, got)
    found = server.parse_inbox((mail / "inbox.md").read_text())
    assert len(found) == number and found[-1]["id"] == got["id"], repr(sep)
    last = found[-1]
    assert (last["from"], last["to"], last["display_title"]) == ("사용자", ["main"], "본문 $(id) `id`"), (number, repr(sep), last)
    assert "$(id) `id`" in last["body"] and last["body"].count("—") == 2 and "## MSG-9999" in last["body"]

# 답장은 사용자에게 남고, 알림 대상이 아니라는 기록은 문제로 보이지 않는다
env = {**os.environ, "MAILDIR": str(mail)}
subprocess.run([sys.executable, str(server.AGENT_TEAM.parent / "reply.py"), "main", "MSG-0001", "답장입니다"], env=env, check=True, capture_output=True)
(mail / "relay.log").write_text("[2026-01-02 08:00:00] MSG-0010: 알 수 없는 수신자 '사용자' (agents.conf에 없음)\n")
state = json.loads(call(remote, "/api/state?team=shop&thread=MSG-0001", headers=inside)[2])
thread = next(t for t in state["threads"] if t["id"] == "MSG-0001")
assert thread["replies"][0]["to"] == ["사용자"] and thread["replies"][0]["delivery"] == []

# main(): 토큰 값은 출력에 없고 경로만, --host로는 밖에 열지 않는다
opened = []


class FakeServer:
    def __init__(self, address, handler):
        opened.append(address)

    def serve_forever(self):
        raise KeyboardInterrupt


real = server.ThreadingHTTPServer, server.sys.argv
server.ThreadingHTTPServer = FakeServer
base = ["server.py", "--repo", str(repo), "--port", "1"]
try:
    for extra, address in (([], "127.0.0.1"), (["--listen"], "127.0.0.1"), (["--listen", "0.0.0.0"], "0.0.0.0")):
        new_token = work / f"new-{len(opened)}"
        out = io.StringIO()
        server.sys.argv = [*base, *extra, "--token-file", str(new_token)]
        with contextlib.redirect_stdout(out), contextlib.redirect_stderr(out):
            server.main()
        assert opened[-1][0] == address and new_token.exists() == bool(extra)
        if extra:
            assert str(new_token) in out.getvalue() and new_token.read_text().strip() not in out.getvalue()
    for extra in (["--host", "0.0.0.0"], ["--host", "example.invalid"], ["--listen", "--token-file", str(work / "bad")]):
        (work / "bad").write_text("short")
        (work / "bad").chmod(0o600)
        server.sys.argv = [*base, *extra]
        try:
            server.main()
        except SystemExit as e:
            assert isinstance(e.code, str) and "short" not in e.code.replace(str(work), ""), e.code
        else:
            raise AssertionError(extra)
finally:
    server.ThreadingHTTPServer, server.sys.argv = real
assert not (work / "home/.config").exists()
print("ok")
