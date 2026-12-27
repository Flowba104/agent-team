"""CLI가 남긴 세션 기록에서 에이전트가 한 일을 읽는다. 늘어난 부분만 읽고, AI를 부르지 않는다.

기록 형식은 공개된 규격이 아니다. 모르는 줄은 건너뛰고, 기록을 찾지 못하면 "확인 불가"로 둔다.
도구 출력, 파일 내용, 모델의 생각, 지시문은 내보내지 않는다. 명령은 첫 줄만, 비밀값을 가린 뒤 내보낸다.
"""

import json
import os
import re
import subprocess
import threading
import time
from collections import deque
from datetime import datetime
from pathlib import Path

FIRST_BYTES = 8 * 1024 * 1024   # 처음 볼 때, 그리고 많이 늘었을 때 읽는 끝부분. 이미지와 요청 사본이 섞여 512KB로는 몇 분치뿐이다
PAIR_SEC = 30              # 에이전트와 기록 파일을 다시 짝짓는 간격
STALL_SEC = 10 * 60        # 화면과 기록이 이만큼 멈춰 있으면 정체로 의심한다
KEEP = 200
SHOW = 20
COMMAND_CHARS = 300

SOURCES = {"claude": (".claude/projects", "*/*.jsonl"), "codex": (".codex/sessions", "*/*/*/rollout-*.jsonl")}
AGY_LOG = ".gemini/antigravity-cli/brain/{}/.system_generated/logs/transcript.jsonl"
AGY_LOCK_RE = re.compile(r"/antigravity-cli/presence/([\w-]+)\.lock$")

# ── 비밀값 가리기 ─────────────────────────────────────────────────────────────

VALUE = r"""("[^"]*"?|'[^']*'?|[^\s"'&;,|]+)"""
MASKS = (
    (re.compile(r"(?i)(authorization['\"]?\s*[:=]\s*['\"]?)[^'\"\n]+"), r"\1***"),
    (re.compile(r"(?i)(\bbearer\s+)[^\s'\"]+"), r"\1***"),
    (re.compile(r"\b(?:sk-|[sr]k_(?:live|test)_|gh[opusr]_|github_pat_|glpat-|xox[a-z]-|npm_|hf_|AKIA|AIza|ya29\.|eyJ)[\w.\-]{8,}"), "***"),
    (re.compile(r"(\b[a-z][\w+.-]*://)[^\s/@'\"]+@", re.I), r"\1***@"),
    (re.compile(r"(?i)([\w-]*(?:key|token|secret|passw(?:or)?d|credential)[\w-]*['\"]?\s*[=:]\s*)" + VALUE), r"\1***"),
    (re.compile(r"(?i)(--?[\w-]*(?:key|token|secret|passw(?:or)?d|credential)[\w-]*\s+)(?!-)" + VALUE), r"\1***"),
    (re.compile(r"((?:^|\s)(?:-u|--user|--proxy-user)[\s=]*['\"]?[^\s:'\"]+:)[^\s'\"]+"), r"\1***"),   # curl -u 이름:비밀번호
    (re.compile(r"(\bsshpass\s+-p\s*|\bmysql\w*\b[^|;&\n]*?\s-p)" + VALUE), r"\1***"),
)
ENV_RE = re.compile(r"((?:^|[;&|(]|\benv|\bexport)\s*(?:[A-Za-z_]\w*=\*\*\*\s+)*[A-Za-z_]\w*=)(?!\*\*\*)" + VALUE)   # 명령 앞의 환경변수


PROSE_MASKS = (
    (re.compile(r"(?i)(\bauthorization['\"]?\s*[:=]\s*['\"]?(?:(?:basic|bearer|token)\s+)?)[\w.~+/=\-]{8,}"), r"\1***"),
    (re.compile(r"(?i)(\bbearer\s+)(?=[\w.~+/=\-]*\d)[\w.~+/=\-]{12,}"), r"\1***"),
    MASKS[2], MASKS[3],
    (re.compile(r"(?i)([\w-]*(?:key|token|secret|passw(?:or)?d|credential)[\w-]*=)(?=[^\s\"'&;,|`]*\d)[^\s\"'&;,|`]{8,}"), r"\1***"),
    (re.compile(r"(?i)((?:passw(?:or)?d|secret|credential|token|api[ _-]?key|비밀번호)['\"]?\s*:\s*['\"`]?)(?=[^\s'\"`,]*[a-z])(?=[^\s'\"`,]*\d)[^\s'\"`,]{8,}"), r"\1***"),   # 글자와 숫자가 섞인 값만
    *MASKS[6:],
)


def mask(text, prose=False):
    """비밀값으로 보이는 것을 ***로. 완벽하지 않으므로 내보내는 글 자체를 줄이는 것이 먼저다.

    prose는 메일 본문용이다. chart의 `"key": "합계"` 같은 글이 깨지지 않게 값의 모양이 뚜렷한 것만 가린다."""
    for pattern, new in PROSE_MASKS if prose else MASKS:
        text = pattern.sub(new, text)
    return text


def command_text(command):
    """화면에 보일 명령. heredoc 본문에는 파일 내용이 들어 있을 수 있어 첫 줄만 쓴다."""
    first, _, rest = command.strip().partition("\n")
    text = mask(first)
    while (more := ENV_RE.sub(r"\1***", text)) != text:
        text = more
    return text[:COMMAND_CHARS] + ("…" if rest or len(text) > COMMAND_CHARS else "")


# ── 분류 ─────────────────────────────────────────────────────────────────────

TEST_RE = re.compile(r"(?:^|[\s/;&|(])(?:pytest|jest|vitest|(?:npm|pnpm|yarn)\s+(?:run\s+)?test|(?:go|cargo)\s+test"
                     r"|(?:python3?|node)\s+(?:-\S+\s+)*(?:unittest|\S*test[\w-]*\.(?:py|[cm]?js|ts)))\b")
HEREDOC_RE = re.compile(r"<<-?[ \t]*(['\"]?)(\w+)\1(.*?)\n.*?(?:\n[ \t]*\2(?=\s|$)|\Z)", re.S)   # 본문에 적힌 파일 이름을 명령으로 읽지 않는다
COMMIT_RE = re.compile(r"^\[[^\]\n]*?\b([0-9a-f]{7,40})\] ", re.M)
COMMITTING_RE = re.compile(r"\bgit\b[^|;&\n]*\bcommit\b")
EDIT_TOOLS = ("Edit", "Write", "NotebookEdit")
NOTIFY_RE = re.compile(r"\[MAIL\][^\n]*?\((MSG-\d+)\)")   # watch.py가 터미널에 넣는 알림
# 메일함의 제목 줄과 바로 다음 From 줄. 줄 번호는 도구마다 `12\t`, `12:`, `12-`로 다르다. 제목만 찾은 grep 결과는 세지 않는다
HEADING_RE = re.compile(r"^[ \t]*(?:\d+(?:\t|→|[:-])[ \t]*)?## (MSG-\d+)[ \t\r]*\n[ \t]*(?:\d+(?:\t|→|[:-])[ \t]*)?From:", re.M)


def said_text(content):
    """문자열이거나 {text} 조각들의 목록. 다른 모양은 빈 글."""
    if isinstance(content, str):
        return content
    return "\n".join(y.get("text") or "" for y in content if isinstance(y, dict)) if isinstance(content, list) else ""


def is_test(command):
    return bool(TEST_RE.search(HEREDOC_RE.sub(r"\3", command)))


def event(at, kind, title, detail=None, basis="observed", **more):
    return {"at": at, "type": kind, "title": title, "detail": detail, "basis": basis, "count": 1, **more}


def finished(at, command, failed, output, since=None):
    """끝난 명령 하나가 남기는 이벤트들. since는 명령을 시작한 시각이다."""
    out, shown = [], command_text(command)
    if is_test(command):
        # 파이프나 여러 명령을 묶으면 마지막 결과만 남아 테스트의 결과를 알 수 없다. 테스트라는 분류는 추론이다
        known = not re.search(r"[|;&\n]", command.strip())
        out.append(event(at, "test", ("테스트 실패" if failed else "테스트 통과") if known else "테스트 실행, 결과 확인 불가", shown, "inferred"))
    elif failed:
        out.append(event(at, "error", "명령이 오류로 끝남", shown))
    if COMMITTING_RE.search(HEREDOC_RE.sub(r"\3", command)):
        shas = COMMIT_RE.findall(output)   # git에 있는지는 내보내기 전에 확인한다
        out += [event(at, "commit", "커밋", sha) for sha in shas]
        if not shas and since:   # git commit -q는 해시를 남기지 않는다. 내보내기 전에 reflog에서 찾는다
            out.append(event(at, "commit", "커밋", None, "inferred", since=since))
    return out


def shell_edits(at, paths):
    """셸 명령이 도는 동안 바뀐 파일들. 다른 에이전트가 같은 때 고친 파일도 섞이므로 모두 추론이다."""
    if len(paths) > 5:
        return [event(at, "edit", f"파일 {len(paths)}개 수정", None, "inferred")]
    return [event(at, "edit", "파일 수정", p, "inferred") for p in paths]


def when(text):
    try:
        return datetime.fromisoformat(text.replace("Z", "+00:00")).timestamp()
    except (ValueError, AttributeError):
        return None


class Log:
    """기록 파일 하나. 읽은 위치와 끝나지 않은 도구 호출을 기억한다."""

    def __init__(self, path, cli):
        self.path, self.cli = path, cli
        self.seen = {"notified": {}, "read": {}}   # {메일 id: 시각들}. 다시 읽어도 남긴다
        self.reset()

    def mark(self, kind, content, at):
        for mid in (NOTIFY_RE if kind == "notified" else HEADING_RE).findall(said_text(content)):
            times = self.seen[kind].setdefault(mid, [])
            if at not in times:
                times[:] = [*times[-19:], at]

    def first(self, kind, mid, since):
        """since 뒤의 첫 시각. 메일함을 비우면 번호가 다시 쓰이므로 앞선 기록은 쓰지 않는다."""
        return min((t for t in self.seen[kind].get(mid, []) if t >= since), default=None)

    def reset(self, offset=0):
        self.offset, self.inode = offset, None
        self.events, self.calls, self.last_at = deque(maxlen=KEEP), {}, None

    def refresh(self):
        stat = self.path.stat()
        if self.inode != stat.st_ino or stat.st_size < self.offset or stat.st_size - self.offset > FIRST_BYTES:
            self.reset(max(0, stat.st_size - FIRST_BYTES))
            self.inode = stat.st_ino
            cut = self.offset > 0
        else:
            cut = False
        if stat.st_size == self.offset:
            return
        with open(self.path, "rb") as f:
            f.seek(self.offset)
            data = f.read(stat.st_size - self.offset)
        end = data.rfind(b"\n") + 1   # 끝나지 않은 줄은 다음에 읽는다
        self.offset += end
        lines = data[:end].split(b"\n")
        for line in lines[1:] if cut else lines:
            try:
                row = json.loads(line)
                at = when(row.get("timestamp") or row.get("created_at"))
                if at:
                    getattr(self, self.cli)(row, at)
            except (ValueError, AttributeError, TypeError, KeyError, IndexError):
                continue   # 모르는 형식

    def add(self, *events):
        for e in events:
            last = self.events[-1] if self.events else None
            if last and e["type"] in ("edit", "error") and all(last[k] == e[k] for k in ("type", "title", "detail", "basis")):
                last.update(at=e["at"], count=last["count"] + 1)
            else:
                self.events.append(e)

    def claude(self, row, at):
        extra = row.get("attachment")   # 일하는 중에 들어온 입력은 첨부로 남는다
        if not row.get("isSidechain") and isinstance(extra, dict) and extra.get("type") == "queued_command":
            self.mark("notified", extra.get("prompt"), at)
        if row.get("isSidechain") or row.get("type") not in ("user", "assistant"):
            return
        self.last_at = at
        content = row["message"]["content"]
        if row["type"] == "user" and (isinstance(content, str) or any(x["type"] == "text" for x in content)):
            if not row.get("isMeta"):
                self.calls.clear()
                self.add(event(at, "start", "작업 시작", basis="inferred"))
        if row["type"] == "user":
            self.mark("notified", content if isinstance(content, str) else [x for x in content if x.get("type") == "text"], at)
        if isinstance(content, str):
            return
        for x in content:
            if x["type"] == "tool_result":
                self.mark("read", x.get("content"), at)
            if x["type"] == "tool_use":
                self.calls[x["id"]] = (at, x["name"], x["input"])
            elif x["type"] == "tool_result" and x["tool_use_id"] in self.calls:
                since, name, given = self.calls.pop(x["tool_use_id"])
                failed = bool(x.get("is_error"))
                if name == "Bash":
                    said = x.get("content")
                    text = said if isinstance(said, str) else "\n".join(y.get("text", "") for y in said or [])
                    self.add(*finished(at, given["command"], failed, text, since))
                    diff = row.get("toolUseResult")
                    diff = diff.get("bashEditDiff") if isinstance(diff, dict) else None
                    if diff:
                        self.add(*shell_edits(at, diff["changedFiles"]))
                elif failed:
                    self.add(event(at, "error", "도구가 오류로 끝남", name))
                elif name in EDIT_TOOLS:
                    self.add(event(at, "edit", "파일 수정", given.get("file_path") or given["notebook_path"]))
        if row["type"] == "assistant" and row["message"].get("stop_reason") == "end_turn" and any(x["type"] == "text" for x in content):
            self.add(event(at, "end", "작업 마침", basis="inferred"))

    def codex(self, row, at):
        p = row.get("payload") or {}
        kind = p.get("type")
        if row["type"] not in ("event_msg", "response_item") or kind in ("token_count", "thread_settings_applied"):
            return
        self.last_at = at
        if kind == "user_message":
            self.mark("notified", p.get("message"), at)
        elif kind == "message" and p.get("role") == "user":
            self.mark("notified", p.get("content"), at)
        elif kind in ("custom_tool_call_output", "function_call_output"):
            self.mark("read", p.get("output"), at)
        elif kind == "item_completed" and p["item"]["type"] == "CommandExecution":
            self.mark("read", p["item"].get("aggregated_output"), at)
        if kind in ("task_started", "task_complete", "turn_aborted"):
            self.calls.clear()
            self.add(event(at, *{"task_started": ("start", "작업 시작"), "task_complete": ("end", "작업 마침")}.get(kind, ("end", "작업 중단"))))
        elif kind in ("custom_tool_call", "function_call"):
            self.calls[p["call_id"]] = (at, p["name"], p.get("input") or p.get("arguments") or "")
        elif kind in ("custom_tool_call_output", "function_call_output"):
            self.calls.pop(p["call_id"], None)
        elif kind == "item_completed" and p["item"]["type"] == "CommandExecution":
            item = p["item"]
            code = item.get("exit_code")
            self.add(*finished(at, item["command"][-1], code is not None and code != 0, item.get("aggregated_output") or "",
                               p["started_at_ms"] / 1000 if p.get("started_at_ms") else None))
        elif kind == "item_completed" and p["item"]["type"] == "FileChange":
            if p["item"].get("status") == "completed":
                self.add(*(event(at, "edit", "파일 수정", path) for path in p["item"]["changes"]))
            else:
                self.add(event(at, "error", "파일 수정 실패"))

    def antigravity(self, row, at):
        """tool_calls의 i번째 결과는 step_index가 i+1만큼 뒤인 줄이다. 인자는 JSON으로 한 번 더 싸여 있다."""
        kind, step = row["type"], row["step_index"]
        self.last_at = at
        if kind == "USER_INPUT":
            self.mark("notified", row.get("content"), at)
        elif kind != "PLANNER_RESPONSE":
            self.mark("read", row.get("content"), at)
        if kind == "USER_INPUT":
            self.calls.clear()
            self.add(event(at, "start", "작업 시작", basis="inferred"))
        elif kind == "PLANNER_RESPONSE":
            self.calls.clear()
            for i, call in enumerate(row.get("tool_calls") or []):
                given = {}
                for k in ("CommandLine", "Path"):
                    if k in call["args"]:
                        try:
                            given[k] = str(json.loads(call["args"][k]))
                        except ValueError:
                            given[k] = call["args"][k]
                name = {"run_command": "Bash", "edit_file": "Edit", "write_file": "Write"}.get(call["name"], call["name"])
                self.calls[step + 1 + i] = at, name, {"command": given.get("CommandLine", ""), "file_path": given.get("Path")}
            if not self.calls and row["status"] == "DONE":
                self.add(event(at, "end", "작업 마침", basis="inferred"))
        elif step in self.calls:
            since, name, given = self.calls.pop(step)
            if name == "Bash" and row.get("exit_code") is not None:   # 뒤에서 도는 명령은 결과를 알 수 없다
                self.add(*finished(at, given["command"], row["exit_code"] != 0, row.get("content") or "", since))
            elif row["status"] == "ERROR":
                self.add(event(at, "error", "도구가 오류로 끝남", name))
            elif row["status"] == "DONE" and name in EDIT_TOOLS:
                self.add(event(at, "edit", "파일 수정", given["file_path"]))

    def doing(self):
        """끝나지 않은 도구 호출 가운데 마지막 것 -> (시작, 하는 일, 원본, 근거). 없으면 None."""
        if not self.calls:
            return None
        at, name, given = list(self.calls.values())[-1]
        if name in EDIT_TOOLS:
            return at, "파일 수정 중", given.get("file_path") or given.get("notebook_path"), "observed"
        # Codex의 exec 입력은 명령이 든 코드다. 원본은 끝난 뒤 CommandExecution에서 보인다
        command = given.get("command", "") if name == "Bash" else given if name == "exec" else None
        if command is None:
            return at, "도구 사용 중", name, "observed"
        shown = command_text(command) if name == "Bash" else None
        if name == "exec" and "apply_patch" in command:
            return at, "파일 수정 중", shown, "inferred"
        return (at, "테스트 실행 중", shown, "inferred") if is_test(command) else (at, "명령 실행 중", shown, "observed")


def agy_log(session, home):
    """agy 기록에는 에이전트 이름과 폴더가 없다. 그 tmux 세션의 agy가 잡고 있는 잠금 파일의 이름이 대화 번호다. (Linux만)"""
    try:
        done = subprocess.run(["tmux", "list-panes", "-s", "-t", f"={session}", "-F", "#{pane_pid}"], capture_output=True, text=True, timeout=3)
    except (OSError, subprocess.TimeoutExpired):
        return None
    pids, found = done.stdout.split(), set()
    for pid in pids:   # 아래에서 늘어난다
        try:
            for task in Path(f"/proc/{pid}/task").iterdir():
                pids += (task / "children").read_text().split()
            for fd in Path(f"/proc/{pid}/fd").iterdir():
                if m := AGY_LOCK_RE.search(os.readlink(fd)):
                    found.add(m[1])
        except OSError:
            continue
    paths = [p for p in (home / AGY_LOG.format(i) for i in found) if p.exists()]
    return paths[0] if len(paths) == 1 else None   # 둘이면 어느 것인지 알 수 없다


class SessionLogs:
    """여러 요청이 같이 쓴다. 화면을 보는 동안에만 불린다."""

    def __init__(self, home=None, clock=time.time):
        self.home, self.clock, self.lock = home, clock, threading.Lock()
        self.names, self.pairs, self.logs, self.known, self.agy = {}, {}, {}, {}, {}

    def _pair(self, repo, mod):
        """{에이전트: Log}. 이름과 폴더 찾기는 usage.py의 identify()를 그대로 쓴다. 같은 이름이면 최근 파일이다."""
        now = self.clock()
        at, found = self.pairs.get(repo, (None, {}))
        if at is not None and now - at < PAIR_SEC:
            return found
        newest = {}
        for cli, (root, pattern) in SOURCES.items():
            for path in mod.recent_files((self.home or Path.home()) / root, pattern):
                try:
                    if path not in self.names:
                        name, cwd = mod.identify(path)
                        if not name or not cwd:
                            continue   # 막 만들어진 파일이면 다음에 다시 본다
                        self.names[path] = name, Path(cwd).resolve()
                    name, cwd = self.names[path]
                    mtime = path.stat().st_mtime
                except OSError:
                    continue
                if cwd == Path(repo).resolve() and mtime > newest.get(name, (0,))[0]:
                    newest[name] = mtime, path, cli
        found = {}
        for name, (_, path, cli) in newest.items():
            found[name] = self.logs.get(path) or Log(path, cli)
        self.pairs[repo] = now, found
        self.logs = {log.path: log for _, logs in self.pairs.values() for log in logs.values()}
        return found

    def _agy(self, session):
        now = self.clock()
        at, log = self.agy.get(session, (None, None))
        if at is None or now - at >= PAIR_SEC:
            path = agy_log(session, self.home or Path.home())
            if not log or log.path != path:
                log = Log(path, "antigravity") if path else None
            self.agy[session] = now, log
        return log

    def _quiet(self, repo, log):
        """해시를 남기지 않은 커밋을 reflog에서 찾아 채운다. 명령이 돌던 때의 커밋이라 다른 에이전트의 것일 수도 있어 추론이다."""
        if not any("since" in e for e in log.events):
            return
        try:
            done = subprocess.run(["git", "-C", str(repo), "log", "-g", "-n", "500", "--date=unix", "--format=%h %gd %gs", "HEAD"], capture_output=True, text=True, timeout=3)
        except (OSError, subprocess.TimeoutExpired):
            return   # 다음에 다시
        made = [(m[1], int(m[2])) for m in re.finditer(r"^(\w+) \S*@\{(\d+)\} commit\b", done.stdout, re.M)][::-1]
        events = []
        for e in log.events:
            since = e.pop("since", None)
            events += [e] if since is None else [{**e, "at": min(t, e["at"]), "detail": sha} for sha, t in made if int(since) <= t <= e["at"] + 1]
        log.events = deque(events, maxlen=KEEP)

    def _committed(self, repo, sha):
        if (repo, sha) not in self.known:
            try:
                done = subprocess.run(["git", "-C", str(repo), "cat-file", "-e", f"{sha}^{{commit}}"], capture_output=True, timeout=3)
            except (OSError, subprocess.TimeoutExpired):
                return False
            self.known[repo, sha] = done.returncode == 0
        return self.known[repo, sha]

    def _find(self, repo, mod, agent, session):
        """이 에이전트의 기록 파일. session은 살아 있는 tmux 세션(agy만 쓴다). 잠금을 잡고 부른다."""
        if mod is not None and agent["cli"] in SOURCES:
            log = self._pair(repo, mod).get(agent["name"])
            return log if log and log.cli == agent["cli"] else None
        return self._agy(session) if agent["cli"] == "antigravity" and session else None

    def receipt(self, repo, mod, agent, session, mid, since):
        """그 메일의 (알림 받은 시각, 읽은 시각). 근거가 없으면 None."""
        with self.lock:
            log = self._find(repo, mod, agent, session)
            if not log:
                return None, None
            try:
                log.refresh()
            except OSError:
                return None, None
            return log.first("notified", mid, since), log.first("read", mid, since)

    def get(self, repo, mod, agent, state, label, output_at, session=None):
        """{"now", "last_at", "last_source", "events"}. state, label은 화면에서 읽은 상태(agent_state)다."""
        now = self.clock()
        with self.lock:
            log = self._find(repo, mod, agent, session if state != "off" else None)
            if log:
                try:
                    log.refresh()
                    self._quiet(repo, log)
                except OSError:
                    log = None
            events = [e for e in log.events if e["type"] != "commit" or self._committed(repo, e["detail"])] if log else []
            last_at, call = (log.last_at, log.doing()) if log else (None, None)
            events = [dict(e) for e in events[-SHOW:]][::-1]
        for e in events:   # 저장소 안의 파일은 짧게
            if e["type"] == "edit" and e["detail"]:
                e["detail"] = e["detail"].removeprefix(f"{Path(repo).resolve()}/")
        return {"now": current(state, label, call, last_at, output_at, now, bool(log)),
                "last_at": last_at or output_at, "last_source": "세션 기록" if last_at else "화면 출력" if output_at else None,
                "events": events, "log": bool(log)}


def current(state, label, call, last_at, output_at, now, has_log):
    """지금 활동. basis: observed(관측) / inferred(추론) / unknown(확인 불가)"""
    def say(text, basis, source, since=None, detail=None):
        return {"text": text, "basis": basis, "source": source, "since": since, "detail": detail}
    if state == "off":
        return say("꺼짐", "observed", "tmux")
    if state == "limit":
        return say("한도 소진으로 멈춤", "observed", "한도 조회·화면")
    if label == "직접 확인 필요":
        return say("승인 대기", "observed", "화면")
    if state != "busy":
        return say("쉬는 중", "observed", "화면")
    if call:
        return say(call[1], call[3], "세션 기록", call[0], call[2])
    if not has_log:
        return say("작업 중, 내용 확인 불가", "unknown", "화면")
    moved = max(last_at or 0, output_at or 0)
    if moved and now - moved >= STALL_SEC:
        return say("정체 의심", "inferred", "화면·세션 기록", moved)
    return say("응답 작성 중", "inferred", "화면·세션 기록")
