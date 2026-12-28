"""python3 dashboard/test_session_log.py  (임시 폴더와 가짜 기록만 쓴다)"""

import json
import os
import sqlite3
import subprocess
import tempfile
import types
from datetime import datetime, timezone
from pathlib import Path

import core.session_log as session_log
from core.session_log import SessionLogs, command_text, mask
from core.token_history import TokenHistory

NOW = 1_800_000_000


def stamp(ago):
    return datetime.fromtimestamp(NOW - ago, timezone.utc).isoformat().replace("+00:00", "Z")


def use(ago, i, name, **given):
    return {"type": "assistant", "timestamp": stamp(ago), "message": {"stop_reason": "tool_use", "content": [{"type": "tool_use", "id": f"c{i}", "name": name, "input": given}]}}


def result(ago, i, text="", error=False):
    return {"type": "user", "timestamp": stamp(ago), "message": {"content": [{"type": "tool_result", "tool_use_id": f"c{i}", "content": text, "is_error": error}]}}


def said(ago, text, stop="end_turn"):
    return {"type": "assistant", "timestamp": stamp(ago), "message": {"stop_reason": stop, "content": [{"type": "text", "text": text}]}}


def codex(ago, kind, outer="event_msg", **more):
    return {"type": outer, "timestamp": stamp(ago), "payload": {"type": kind, **more}}


def ran(ago, command, code=0, output=""):
    return codex(ago, "item_completed", item={"type": "CommandExecution", "command": ["/bin/bash", "-lc", command], "exit_code": code, "aggregated_output": output})


def write(path, *rows, how="a"):
    path.parent.mkdir(parents=True, exist_ok=True)
    with open(path, how) as f:
        f.write("".join(json.dumps(r, ensure_ascii=False) + "\n" for r in rows))


def check_mask():
    hidden = "zq9secretzq9"
    for text in (f"Authorization: Bearer {hidden}", f"curl -H 'Authorization: Basic {hidden}' x", f"Bearer {hidden}", f"sk-{hidden}", f"ghp_{hidden}",
                 f"API_KEY={hidden}", f'"access_token": "{hidden}"', f"password='{hidden} {hidden}'", f"--token {hidden}", f"--api-key={hidden}",
                 f"git clone https://me:{hidden}@example.com/r", f"https://{hidden}@example.com/r",
                 f"curl -u alice:{hidden} https://example.com", f"curl --user='alice:{hidden}' x", f"sshpass -p {hidden} ssh a", f"mysql -u root -p{hidden} db", f"curl 'https://a.example/x?token={hidden}&b=1'", f"X-Api-Key: {hidden}", f"sk_live_{hidden}", f"npm_{hidden}", f'export DB_PASSWORD="{hidden} {hidden}"'):
        assert "zq9" not in mask(text) and "***" in mask(text), (text, mask(text))
    for text in ("node dashboard/test_app.js", "git commit -m '토큰 표시 수정'", "ls -la /tmp", "https://example.com/a?b=c", "입력 토큰 100", "python3 -u a.py", "mkdir -p a/b", "mysql -u root -p"):
        assert mask(text) == text, mask(text)
    # 메일 본문은 값의 모양이 뚜렷할 때만 가린다. 글과 chart를 깨뜨리지 않는다
    for text in (f"Authorization: Bearer {hidden}", f'"Authorization": "Basic {hidden}"', f"bearer {hidden}", f"curl -u alice:{hidden} x", f"?token={hidden}&b=1", f"API_KEY={hidden}", f"sk-{hidden}",
                 f"password: {hidden}!", f"비밀번호: `{hidden}`", f'"api_key": "{hidden}"'):
        assert "zq9" not in mask(text, prose=True), text
    for text in ('{"key": "total", "tokens": 1234567}', "토큰: 합계 token: 383386", "Authorization 헤더, token=, API 키 형태", "bearer authentication", "token=값", "token: 입력 100개", "password: 8자 이상", "Authorization: 헤더를 가린다", "key=lambda e: e[0]"):
        assert mask(text, prose=True) == text, mask(text, prose=True)
    assert command_text(f"FOO={hidden} BAR='{hidden} x' run --fast") == "FOO=*** BAR=*** run --fast"
    assert command_text(f"cat > a.txt <<'E'\n{hidden}\nE") == "cat > a.txt <<'E'…"   # heredoc의 내용은 보내지 않는다
    assert len(command_text("x" * 999)) == 301


def check_kind():
    for text, expected in (("node dashboard/test_app.js", True), ("cd x && python3 -B dashboard/test_server.py", True), ("npm run test", True), ("cat test_app.js", False),
                           ("cat > a <<'E'\nnode test_app.js\nE", False), ("cat > a <<'E'\nx\nE\nnode test_app.js", True), ("python3 - <<E && pytest\nx\nE", True)):
        assert session_log.is_test(text) == expected, text


def check_logs(tmp):
    repo, home = tmp / "repo", tmp / "home"
    repo.mkdir()
    git = lambda *a: subprocess.run(["git", "-C", str(repo), "-c", "user.name=t", "-c", "user.email=t@example.com", *a], capture_output=True, text=True, check=True).stdout.strip()
    git("init", "-q")
    git("commit", "-q", "--allow-empty", "-m", "처음")
    sha = git("rev-parse", "--short", "HEAD")
    main, other = home / ".claude/projects/p/a.jsonl", home / ".claude/projects/p/b.jsonl"
    work = home / ".codex/sessions/2026/01/02/rollout-1.jsonl"
    looked = []

    def identify(path):
        looked.append(path)
        return {main: ("main", str(repo)), other: ("main", str(tmp)), work: ("code1", str(repo))}[path]   # other는 다른 폴더의 같은 이름이다
    mod = types.SimpleNamespace(recent_files=lambda root, pattern: [p for p in root.glob(pattern)], identify=identify)
    clock = [NOW]
    logs = SessionLogs(home, lambda: clock[0])
    agents = {"main": {"name": "main", "cli": "claude"}, "code1": {"name": "code1", "cli": "codex"}, "ui": {"name": "ui", "cli": "antigravity"}}
    get = lambda name="main", state="busy", label="작업 중", output=NOW: logs.get(repo, mod, agents[name], state, label, output)
    now = lambda *a, **k: (lambda x: (x["text"], x["basis"]))(get(*a, **k)["now"])
    seen = lambda name="main": [(e["type"], e["title"], e["detail"], e["count"]) for e in reversed(get(name)["events"])]

    write(other, said(1, "다른 폴더"))
    write(main, {"type": "user", "timestamp": stamp(500), "message": {"content": "비밀 지시문"}}, {"type": "모르는 줄"}, ["목록"],
          use(400, 1, "Bash", command="node dashboard/test_app.js"), result(395, 1),
          use(390, 2, "Bash", command="python3 test_x.py | tail -3"), result(385, 2, "비밀 출력"),
          use(380, 3, "Edit", file_path=str(repo / "a.js"), new_string="비밀 내용"), result(379, 3), use(378, 4, "Edit", file_path=str(repo / "a.js")), result(377, 4),
          use(370, 5, "Bash", command="git commit -m x"), result(369, 5, f"[main {sha}] x"), use(368, 6, "Bash", command="git commit -m y"), result(367, 6, "[main 0123456789] y"),
          use(360, 7, "Bash", command="ls 없음"), result(359, 7, "Exit code 2", True), use(350, 8, "Read", file_path="/x"), result(349, 8))
    assert seen() == [("start", "작업 시작", None, 1), ("test", "테스트 통과", "node dashboard/test_app.js", 1),
                      ("test", "테스트 실행, 결과 확인 불가", "python3 test_x.py | tail -3", 1), ("edit", "파일 수정", "a.js", 2),
                      ("commit", "커밋", sha, 1), ("error", "명령이 오류로 끝남", "ls 없음", 1)]
    out = get()
    assert "비밀" not in json.dumps(out, ensure_ascii=False) and out["last_at"] == NOW - 349 and out["last_source"] == "세션 기록"
    assert {e["type"]: e["basis"] for e in out["events"]} == {"start": "inferred", "test": "inferred", "edit": "observed", "commit": "observed", "error": "observed"}

    # 지금 활동: 화면의 상태가 먼저고, 작업 중일 때만 기록을 본다
    assert now() == ("응답 작성 중", "inferred")
    assert now(output=NOW - 700) == ("응답 작성 중", "inferred")   # 기록이 349초 전에 움직였다
    clock[0] = NOW + 400
    assert now(output=NOW - 700) == ("정체 의심", "inferred") and now(output=clock[0]) == ("응답 작성 중", "inferred")
    clock[0] = NOW
    write(main, use(40, 9, "Bash", command="TOKEN=abc npm test"))
    x = get()["now"]
    assert (x["text"], x["basis"], x["since"], x["detail"]) == ("테스트 실행 중", "inferred", NOW - 40, "TOKEN=*** npm test")
    clock[0] = NOW + 4000
    assert now(output=NOW) == ("테스트 실행 중", "inferred")   # 도구가 도는 동안은 오래 걸려도 정체가 아니다
    clock[0] = NOW
    assert now(state="idle", label="쉬는 중")[0] == "쉬는 중" and now(state="waiting", label="직접 확인 필요")[0] == "승인 대기"
    assert now(state="limit", label="한도 소진")[0] == "한도 소진으로 멈춤" and now(state="off", label="꺼짐")[0] == "꺼짐"
    write(main, result(5, 9), use(4, 10, "Write", file_path="b"))
    assert now() == ("파일 수정 중", "observed")

    # 증분: 늘어난 부분만 읽고, 끝나지 않은 줄은 다음에 읽고, 파일이 줄면 다시 읽는다
    log = logs.logs[main]
    before, line = log.offset, json.dumps(result(3, 10)) + "\n"
    with open(main, "a") as f:
        f.write(line[:30])
    get()
    assert log.offset == before and now()[0] == "파일 수정 중"
    with open(main, "a") as f:
        f.write(line[30:])
    assert now()[0] == "응답 작성 중" and log.offset == before + len(line.encode()) and seen()[-1][:3] == ("edit", "파일 수정", "b")
    write(main, said(2, "끝"), how="w")
    assert seen() == [("end", "작업 마침", None, 1)]
    session_log.FIRST_BYTES, kept = 400, session_log.FIRST_BYTES
    write(main, *[said(1, "가" * 50, "tool_use") for _ in range(20)], said(1, "끝"))
    assert seen() == [("end", "작업 마침", None, 1)] and get()["last_at"] == NOW - 1   # 한 번에 많이 늘면 끝부분만
    session_log.FIRST_BYTES = kept

    # Codex: 시작·종료, 종료 코드, 바뀐 파일이 기록에 있다
    write(work, codex(90, "task_started"), ran(80, "pytest -q", 1), ran(79, "rg 없음 | head"),
          codex(70, "item_completed", item={"type": "FileChange", "status": "completed", "changes": {str(repo / "c.py"): {"type": "add", "content": "비밀"}}}),
          codex(60, "custom_tool_call", "response_item", call_id="k", name="exec", input='tools.exec_command({cmd:"TOKEN=비밀 sleep 5"})'))
    clock[0] = NOW + 4031   # 짝짓기는 30초마다
    assert seen("code1") == [("start", "작업 시작", None, 1), ("test", "테스트 실패", "pytest -q", 1), ("edit", "파일 수정", "c.py", 1)]
    x = get("code1")
    assert (x["now"]["text"], x["now"]["detail"]) == ("명령 실행 중", None) and "비밀" not in json.dumps(x, ensure_ascii=False)
    write(work, codex(50, "custom_tool_call_output", "response_item", call_id="k"), codex(49, "task_complete"))
    assert seen("code1")[-1] == ("end", "작업 마침", None, 1) and x["events"][-1]["basis"] == "observed"

    # 기록이 없는 CLI와 읽을 수 없는 팀은 지어내지 않는다
    x = get("ui")
    assert (x["now"]["basis"], x["events"], x["log"], x["last_source"]) == ("unknown", [], False, "화면 출력")
    x = logs.get(repo, None, agents["main"], "busy", "작업 중", None)
    assert (x["now"]["text"], x["last_at"], x["log"]) == ("작업 중, 내용 확인 불가", None, False)
    assert len(looked) == len(set(looked)), "이미 아는 파일의 앞부분을 다시 읽었다"


def check_quiet(tmp):
    """해시를 남기지 않은 커밋, 셸로 고친 파일, agy 기록"""
    repo, home = tmp / "repo2", tmp / "home2"
    repo.mkdir()
    env = lambda ago: {**os.environ, "GIT_COMMITTER_DATE": f"{NOW - ago} +0000", "GIT_CONFIG_GLOBAL": "/dev/null"}
    git = lambda ago, *a: subprocess.run(["git", "-C", str(repo), "-c", "user.name=t", "-c", "user.email=t@example.com", *a], capture_output=True, text=True, check=True, env=env(ago)).stdout.strip()
    git(900, "init", "-q")
    shas = []
    for ago in (800, 98, 97, 50):
        git(ago, "commit", "-q", "--allow-empty", "-m", str(ago))
        shas.append(git(0, "rev-parse", "--short", "HEAD"))
    path, talk = home / ".claude/projects/p/a.jsonl", home / session_log.AGY_LOG.format("abc")
    mod = types.SimpleNamespace(recent_files=lambda root, pattern: list(root.glob(pattern)), identify=lambda p: ("main", str(repo)))
    logs = SessionLogs(home, lambda: NOW)
    edit = lambda ago, i, *names: {**result(ago, i), "toolUseResult": {"stdout": "", "bashEditDiff": {"changedFiles": [str(repo / n) for n in names]}}}
    write(path, use(100, 1, "Bash", command="git commit -qm a && git commit -qm b"), result(95, 1),
          use(60, 2, "Bash", command="grep 'x' log.txt # commit"), result(40, 2),   # 커밋 명령이 아니다
          use(30, 3, "Bash", command="sed -i s/a/b/ a.js"), edit(29, 3, "a.js", "other.py"), use(20, 4, "Bash", command="make"), edit(19, 4, *"abcdef"))
    seen = lambda x: [(e["type"], e["title"], e["detail"], e["basis"]) for e in reversed(x["events"])]
    get = lambda: logs.get(repo, mod, {"name": "main", "cli": "claude"}, "busy", "작업 중", NOW)
    want = [("commit", "커밋", shas[1], "inferred"), ("commit", "커밋", shas[2], "inferred"), ("edit", "파일 수정", "a.js", "inferred"),
            ("edit", "파일 수정", "other.py", "inferred"), ("edit", "파일 6개 수정", None, "inferred")]
    assert seen(get()) == want == seen(get()), seen(get())

    step = lambda ago, i, kind, status="DONE", **more: {"step_index": i, "type": kind, "status": status, "created_at": stamp(ago), **more}
    call = lambda name, **args: {"name": name, "args": {k: json.dumps(v) for k, v in args.items()}}
    write(talk, step(90, 0, "USER_INPUT", content="비밀 지시"),
          step(89, 1, "PLANNER_RESPONSE", tool_calls=[call("run_command", CommandLine="TOKEN=abc pytest"), call("read_file", Path="/x"), call("edit_file", Path=str(repo / "b.css"), Target="비밀")]),
          step(88, 2, "GENERIC", exit_code=1, content="비밀 출력"), step(87, 3, "GENERIC", "ERROR", error="비밀"), step(86, 4, "GENERIC"),
          step(80, 5, "PLANNER_RESPONSE", tool_calls=[call("run_command", CommandLine="sleep 9")]), step(79, 6, "GENERIC", "RUNNING"),
          step(70, 7, "PLANNER_RESPONSE", tool_calls=[call("run_command", CommandLine="ls -la")]))
    real, session_log.agy_log = session_log.agy_log, lambda session, home: talk if session == "t/ui" else None
    try:
        ui = lambda session="t/ui", state="busy": logs.get(repo, mod, {"name": "ui", "cli": "antigravity"}, state, "작업 중", NOW, session)
        x = ui()
        assert seen(x) == [("start", "작업 시작", None, "inferred"), ("test", "테스트 실패", "TOKEN=*** pytest", "inferred"), ("error", "도구가 오류로 끝남", "read_file", "observed"), ("edit", "파일 수정", "b.css", "observed")], seen(x)
        assert (x["now"]["text"], x["now"]["detail"], x["now"]["since"], x["last_source"]) == ("명령 실행 중", "ls -la", NOW - 70, "세션 기록") and "비밀" not in json.dumps(x, ensure_ascii=False)
        write(talk, step(60, 8, "GENERIC", exit_code=0), step(59, 9, "PLANNER_RESPONSE", content="끝"))
        assert seen(ui())[-1][1] == "작업 마침" and not ui("t/other")["log"] and not ui(state="off")["log"]
    finally:
        session_log.agy_log = real


def check_receipts(tmp):
    """알림 받음과 읽음의 근거. claude, codex, antigravity 형식마다."""
    note = "[MAIL] 사용자로부터 새 메일 도착 (MSG-0007). .agent-mail/inbox.md 확인하세요."
    asked = lambda ago, content: {"type": "user", "timestamp": stamp(ago), "message": {"content": content}}
    cases = {
        "claude": [asked(50, note), result(40, 1, "    12\t## MSG-0007\n    13\tFrom: 사용자"), result(30, 2, "12:## MSG-0008"),
                   {"type": "attachment", "timestamp": stamp(20), "attachment": {"type": "queued_command", "prompt": note.replace("0007", "0009")}}],
        "codex": [codex(50, "user_message", message=note), codex(40, "function_call_output", "response_item", call_id="a", output="4468:## MSG-0007\n4469-From: 사용자"),
                  ran(30, "grep MSG inbox.md", output="12:## MSG-0008"), codex(20, "message", "response_item", role="user", content=[{"type": "input_text", "text": note.replace("0007", "0009")}])],
        "antigravity": [{"step_index": 0, "type": "USER_INPUT", "status": "DONE", "created_at": stamp(50), "content": note},
                        {"step_index": 2, "type": "GENERIC", "status": "DONE", "created_at": stamp(40), "content": "Command output:\nMSG-0007\r\n## MSG-0007\r\nFrom: 사용자\r\n"},
                        {"step_index": 3, "type": "USER_INPUT", "status": "DONE", "created_at": stamp(20), "content": note.replace("0007", "0009")}],
    }
    for cli, rows in cases.items():
        path = tmp / f"receipts-{cli}.jsonl"
        write(path, *rows, how="w")
        log = session_log.Log(path, cli)
        log.refresh()
        got = [(log.first("notified", mid, NOW - 60), log.first("read", mid, NOW - 60)) for mid in ("MSG-0007", "MSG-0008", "MSG-0009")]
        assert got == [(NOW - 50, NOW - 40), (None, None), (NOW - 20, None)], (cli, got)
        # 메일 시각보다 앞선 기록은 번호를 다시 쓴 것이라 쓰지 않는다
        assert log.first("read", "MSG-0007", NOW - 39) is None


def check_history(tmp):
    """오늘과 최근 7일의 토큰. 같은 응답은 한 번만 세고, 기록이 없으면 0이 아니라 None이다."""
    noon = datetime(2026, 12, 28, 12).timestamp()   # 이 PC의 시간대로 정오
    home, repo, other = tmp / "h", str(tmp / "repo"), str(tmp / "other")
    iso = lambda ago: datetime.fromtimestamp(noon - ago, timezone.utc).isoformat().replace("+00:00", "Z")

    def write(name, *rows, ago=0, mode="w"):
        path = home / name
        path.parent.mkdir(parents=True, exist_ok=True)
        with path.open(mode) as f:
            f.write("".join(json.dumps(r, ensure_ascii=False) + "\n" for r in rows))
        os.utime(path, (noon - ago, noon - ago))
        return path

    role = lambda name, cwd: {"cwd": cwd, "text": f"# {name} 역할 정의"}
    claude = lambda ago, i, *n: {"timestamp": iso(ago), "requestId": f"r{i}", "message": {"id": f"m{i}", "usage": dict(zip(
        ("input_tokens", "output_tokens", "cache_read_input_tokens", "cache_creation_input_tokens"), n))}}
    codex = lambda ago, i, *n: {"timestamp": iso(ago), "payload": {"response_id": f"x{i}", "thread_token_usage": {"input_tokens": 9_999}, "usage": dict(zip(
        ("input_tokens", "output_tokens", "cached_input_tokens"), n))}}
    agy = lambda ago, i, *n: {"step_index": i, "type": "PLANNER_RESPONSE", "created_at": iso(ago), **dict(zip(("input_tokens", "output_tokens", "cache_read_tokens"), n))}
    first = {"step_index": 0, "type": "USER_INPUT", "created_at": iso(60), "content": "<USER_REQUEST>\n# r1 (읽기 전용)\n"}
    day = 86400
    # 같은 응답이 두 줄이고, 어제 것과 8일 전 것이 섞여 있다. 이어 쓴 새 파일에도 같은 응답이 다시 들어 있다
    a = write(".claude/projects/p/a.jsonl", role("m", repo), claude(8 * day, 0, 7, 7, 7, 7), claude(day, 1, 1, 2, 30, 4),
              claude(60, 2, 10, 20, 300, 40), claude(60, 2, 10, 20, 300, 40), {"message": {"usage": None}}, {"message": "input_tokens"})
    write(".claude/projects/p/b.jsonl", role("m", repo), claude(60, 2, 10, 20, 300, 40))
    write(".claude/projects/p/c.jsonl", role("m", other), claude(60, 9, 5000, 5000, 5000, 5000))
    write(".codex/sessions/2026/12/28/rollout-a.jsonl", role("c", repo), codex(60, 1, 100, 10, 30))
    brain = ".gemini/antigravity-cli/brain/{}/.system_generated/logs/transcript.jsonl"
    # 두 대화의 번호가 겹쳐도 다른 응답이다. 다른 폴더의 대화와 팀에 없는 이름은 세지 않는다
    for cid in ("one", "two", "far"):
        write(brain.format(cid), first, agy(60, 1, 5, 6, 70))
    write(brain.format("else"), {**first, "content": "# 요약해 줘"}, agy(60, 1, 5, 6, 70))
    with sqlite3.connect(home / ".gemini/antigravity-cli/conversation_summaries.db") as db:
        db.execute("CREATE TABLE conversation_summaries (conversation_id text, workspace_uris text)")
        db.executemany("INSERT INTO conversation_summaries VALUES (?, ?)", [
            (cid, json.dumps([Path(folder).as_uri()])) for cid, folder in (("one", repo), ("two", repo), ("far", other), ("else", repo))])
    db.close()

    def identify(path):   # usage.py의 것을 흉내 낸다. 진짜와 이어지는지는 test_server.py가 본다
        head = json.loads(path.read_text().splitlines()[0])
        return head["text"].split()[1], head["cwd"]

    history, agents = TokenHistory(), {repo: {"m": "claude", "c": "codex", "r1": "antigravity", "idle": "claude"}}

    def read():
        found = history.read(agents, identify, now=noon, home=home)
        return found["unread"], {r["agent"]: r for r in found["agents"][repo]}

    unread, rows = read()
    pick = lambda name, period: rows[name][period] and tuple(rows[name][period][k] for k in ("input", "output", "cache_read", "cache_write", "total", "replies"))
    assert unread == [] and set(rows) == {"m", "c", "r1", "idle"}, (unread, rows)
    assert pick("m", "today") == (10, 20, 300, 40, 370, 1), rows["m"]
    assert pick("m", "week") == (11, 22, 330, 44, 407, 2), rows["m"]
    assert pick("c", "today") == (70, 10, 30, 0, 110, 1), rows["c"]   # Codex의 입력에는 캐시가 들어 있다
    assert pick("r1", "today") == (10, 12, 140, 0, 162, 2), rows["r1"]
    assert rows["idle"]["today"] is rows["idle"]["week"] is rows["idle"]["last_at"] is None
    # 쓰는 중인 줄은 다 쓴 뒤에 한 번만 센다
    line = json.dumps(claude(30, 3, 1, 1, 1, 1))
    with a.open("a") as f:
        f.write(line[:40])
    os.utime(a, (noon, noon))
    _, rows = read()
    assert pick("m", "today")[-1] == 1
    with a.open("a") as f:
        f.write(line[40:] + "\n")
    os.utime(a, (noon, noon))
    for _ in range(2):
        _, rows = read()
        assert pick("m", "today") == (11, 21, 301, 41, 374, 2), rows["m"]
    # 목록 DB를 읽지 못하면 agy가 0이 아니라 "일부를 읽지 못함"이다
    (home / ".gemini/antigravity-cli/conversation_summaries.db").write_text("깨짐" * 100)
    unread, rows = read()
    assert unread == ["antigravity"] and rows["r1"]["week"] is None


def check():
    check_mask()
    check_kind()
    with tempfile.TemporaryDirectory() as tmp:
        check_logs(Path(tmp).resolve())
        check_quiet(Path(tmp).resolve())
        check_receipts(Path(tmp).resolve())
    with tempfile.TemporaryDirectory() as tmp:
        check_history(Path(tmp).resolve())


if __name__ == "__main__":
    check()
    print("ok")
