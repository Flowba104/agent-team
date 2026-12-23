"""CLI가 남긴 세션 기록에서 에이전트가 한 일을 읽는다. 늘어난 부분만 읽고, AI를 부르지 않는다.

기록 형식은 공개된 규격이 아니다. 모르는 줄은 건너뛰고, 기록을 찾지 못하면 "확인 불가"로 둔다.
도구 출력, 파일 내용, 모델의 생각, 지시문은 내보내지 않는다. 명령은 첫 줄만, 비밀값을 가린 뒤 내보낸다.
"""

import json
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
EDIT_TOOLS = ("Edit", "Write", "NotebookEdit")


def is_test(command):
    return bool(TEST_RE.search(HEREDOC_RE.sub(r"\3", command)))


def event(at, kind, title, detail=None, basis="observed", **more):
    return {"at": at, "type": kind, "title": title, "detail": detail, "basis": basis, "count": 1, **more}


def finished(at, command, failed, output):
    """끝난 명령 하나가 남기는 이벤트들."""
    out, shown = [], command_text(command)
    if is_test(command):
        # 파이프나 여러 명령을 묶으면 마지막 결과만 남아 테스트의 결과를 알 수 없다. 테스트라는 분류는 추론이다
        known = not re.search(r"[|;&\n]", command.strip())
        out.append(event(at, "test", ("테스트 실패" if failed else "테스트 통과") if known else "테스트 실행, 결과 확인 불가", shown, "inferred"))
    elif failed:
        out.append(event(at, "error", "명령이 오류로 끝남", shown))
    if "git" in command and "commit" in command:
        out += [event(at, "commit", "커밋", sha) for sha in COMMIT_RE.findall(output)]   # git에 있는지는 내보내기 전에 확인한다
    return out


def when(text):
    try:
        return datetime.fromisoformat(text.replace("Z", "+00:00")).timestamp()
    except (ValueError, AttributeError):
        return None


class Log:
    """기록 파일 하나. 읽은 위치와 끝나지 않은 도구 호출을 기억한다."""

    def __init__(self, path, cli):
        self.path, self.cli = path, cli
        self.reset()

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
                at = when(row.get("timestamp"))
                if at:
                    getattr(self, self.cli)(row, at)
            except (ValueError, AttributeError, TypeError, KeyError, IndexError):
                continue   # 모르는 형식

    def add(self, *events):
        for e in events:
            last = self.events[-1] if self.events else None
            if last and e["type"] in ("edit", "error") and all(last[k] == e[k] for k in ("type", "title", "detail")):
                last.update(at=e["at"], count=last["count"] + 1)
            else:
                self.events.append(e)

    def claude(self, row, at):
        if row.get("isSidechain") or row.get("type") not in ("user", "assistant"):
            return
        self.last_at = at
        content = row["message"]["content"]
        if row["type"] == "user" and (isinstance(content, str) or any(x["type"] == "text" for x in content)):
            if not row.get("isMeta"):
                self.calls.clear()
                self.add(event(at, "start", "작업 시작", basis="inferred"))
        if isinstance(content, str):
            return
        for x in content:
            if x["type"] == "tool_use":
                self.calls[x["id"]] = (at, x["name"], x["input"])
            elif x["type"] == "tool_result" and x["tool_use_id"] in self.calls:
                _, name, given = self.calls.pop(x["tool_use_id"])
                failed = bool(x.get("is_error"))
                if name == "Bash":
                    said = x.get("content")
                    text = said if isinstance(said, str) else "\n".join(y.get("text", "") for y in said or [])
                    self.add(*finished(at, given["command"], failed, text))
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
            self.add(*finished(at, item["command"][-1], code is not None and code != 0, item.get("aggregated_output") or ""))
        elif kind == "item_completed" and p["item"]["type"] == "FileChange":
            if p["item"].get("status") == "completed":
                self.add(*(event(at, "edit", "파일 수정", path) for path in p["item"]["changes"]))
            else:
                self.add(event(at, "error", "파일 수정 실패"))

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


class SessionLogs:
    """여러 요청이 같이 쓴다. 화면을 보는 동안에만 불린다."""

    def __init__(self, home=None, clock=time.time):
        self.home, self.clock, self.lock = home, clock, threading.Lock()
        self.names, self.pairs, self.logs, self.known = {}, {}, {}, {}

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

    def _committed(self, repo, sha):
        if (repo, sha) not in self.known:
            try:
                done = subprocess.run(["git", "-C", str(repo), "cat-file", "-e", f"{sha}^{{commit}}"], capture_output=True, timeout=3)
            except (OSError, subprocess.TimeoutExpired):
                return False
            self.known[repo, sha] = done.returncode == 0
        return self.known[repo, sha]

    def get(self, repo, mod, agent, state, label, output_at):
        """{"now", "last_at", "last_source", "events"}. state, label은 화면에서 읽은 상태(agent_state)다."""
        now, log = self.clock(), None
        with self.lock:
            if mod is not None and agent["cli"] in SOURCES:
                log = self._pair(repo, mod).get(agent["name"])
                if log and log.cli != agent["cli"]:
                    log = None
            if log:
                try:
                    log.refresh()
                except OSError:
                    log = None
            events = [e for e in log.events if e["type"] != "commit" or self._committed(repo, e["detail"])] if log else []
            last_at, call = (log.last_at, log.doing()) if log else (None, None)
            events = [dict(e) for e in events[-SHOW:]][::-1]
        for e in events:   # 저장소 안의 파일은 짧게
            if e["type"] == "edit":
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
