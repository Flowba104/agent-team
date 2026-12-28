"""세션 기록에서 응답마다 적힌 토큰을 읽어 에이전트별로 오늘과 최근 7일을 더한다.

usage.py의 collect()는 세션 하나의 누적이라 기간으로 나눌 수 없고, Claude의 같은 응답이 여러 줄로 남는 것을 거듭 더한다.
여기서는 응답 번호로 한 번만 센다. 기록에 없는 값은 만들지 않는다.
"""

import json
import os
import re
import sqlite3
import threading
import time
from contextlib import closing
from datetime import datetime
from pathlib import Path
from urllib.parse import unquote, urlsplit

WEEK = 7 * 86400
FIELDS = ("input", "output", "cache_read", "cache_write")
AGY_ROOT = ".gemini/antigravity-cli"
# shortcut: Claude 서브에이전트의 기록(세션 폴더 안)은 이름이 없어 세지 않는다. 팀에서 서브에이전트를 쓰게 되면 더한다
SOURCES = {"claude": (".claude/projects", "*/*.jsonl"), "codex": (".codex/sessions", "*/*/*/rollout-*.jsonl"),
           "antigravity": (AGY_ROOT + "/brain", "*/.system_generated/logs/transcript.jsonl")}
AGY_ROLE_RE = re.compile(r"\s*(?:<USER_REQUEST>)?\s*#\s*([A-Za-z0-9_.-]+)")


def reply(cli, row):
    """기록 한 줄 -> (응답 번호, 시각, 입력, 출력, 캐시 읽기, 캐시 쓰기). 토큰이 적힌 응답이 아니면 None.
    입력은 세 도구 모두 캐시를 뺀 값으로 맞춘다. Codex만 입력에 캐시 읽기가 들어 있다."""
    if cli == "claude":
        message = row.get("message")
        used = message.get("usage") if isinstance(message, dict) else None
        key, at, names = isinstance(message, dict) and (message.get("id"), row.get("requestId")), row.get("timestamp"), (
            "input_tokens", "output_tokens", "cache_read_input_tokens", "cache_creation_input_tokens")
    elif cli == "codex":
        body = row.get("payload")
        used = body.get("usage") if isinstance(body, dict) and "thread_token_usage" in body else None
        key, at, names = used and body.get("response_id"), row.get("timestamp"), (
            "input_tokens", "output_tokens", "cached_input_tokens", None)
    else:
        used, key, at, names = row, row.get("step_index"), row.get("created_at"), (
            "input_tokens", "output_tokens", "cache_read_tokens", None)
    if not isinstance(used, dict) or not all(type(used.get(k)) is int for k in names[:2]):
        return None
    given, out, read, write = (used.get(k) or 0 if k else 0 for k in names)
    if cli == "codex":
        given -= read
    if not given + out + read + write:
        return None
    return key, datetime.fromisoformat(at.replace("Z", "+00:00")).timestamp(), given, out, read, write


class Tail:
    """뒤에 덧붙기만 하는 기록 파일. 두 번째부터는 늘어난 만큼만 읽는다."""

    def __init__(self, path, cli):
        self.path, self.cli, self.offset, self.replies = path, cli, 0, {}

    def refresh(self):
        size = self.path.stat().st_size
        if size < self.offset:
            self.offset, self.replies = 0, {}
        if size == self.offset:
            return
        with open(self.path, "rb") as f:
            f.seek(self.offset)
            for line in f:
                if not line.endswith(b"\n"):
                    break   # 쓰는 중인 줄은 다음에 읽는다
                self.offset += len(line)
                if b"_tokens" not in line:
                    continue
                try:
                    found = reply(self.cli, json.loads(line))
                except (ValueError, TypeError, AttributeError):
                    continue
                if found:
                    key, *used = found
                    if key in (None, (None, None)):   # 번호가 없으면 줄마다 다른 응답으로 본다
                        key = self.path, self.offset
                    elif self.cli == "antigravity":   # 이 번호는 대화 안에서만 다르다
                        key = self.path, "step", key
                    self.replies[key] = used


def agy_folders(home):
    """{대화 번호: 폴더}. agy의 대화 기록에는 폴더가 없고 목록 DB에만 있다."""
    db = home / AGY_ROOT / "conversation_summaries.db"
    if not db.exists():
        return {}
    with closing(sqlite3.connect(f"{db.as_uri()}?mode=ro", uri=True, timeout=1)) as c:
        rows = c.execute("SELECT conversation_id, workspace_uris FROM conversation_summaries").fetchall()
    out = {}
    for cid, uris in rows:
        try:
            uri, = json.loads(uris)   # 폴더가 여럿이면 어느 저장소의 일인지 알 수 없다
            out[cid] = os.path.realpath(unquote(urlsplit(uri).path))
        except (ValueError, TypeError):
            continue
    return out


def agy_role(path):
    with open(path, encoding="utf-8", errors="replace") as f:
        try:
            found = AGY_ROLE_RE.match(json.loads(f.readline())["content"])
        except (ValueError, KeyError, TypeError):
            return None
    return found and found[1]


class TokenHistory:
    def __init__(self):
        self.lock, self.names, self.tails = threading.Lock(), {}, {}

    def _owner(self, cli, path, identify, folders):
        if cli == "antigravity":
            cwd = folders.get(path.parents[2].name)
            if path not in self.names and (role := agy_role(path)):
                self.names[path] = role, None
            return self.names.get(path, (None,))[0], cwd
        if path not in self.names:
            name, cwd = identify(path)
            if not name or not cwd:
                return None, None   # 막 만들어진 파일이면 다음에 다시 본다
            self.names[path] = name, os.path.realpath(cwd)
        return self.names[path]

    def read(self, repos, identify, now=None, home=None):
        """repos: {실제 경로: {에이전트: cli}} -> {"unread": [cli], "agents": {경로: [행]}}.
        기간에 기록이 없으면 today나 week는 None이다. unread는 일부라도 읽지 못한 도구."""
        now, home = now or time.time(), home or Path.home()
        midnight = datetime.fromtimestamp(now).replace(hour=0, minute=0, second=0, microsecond=0).timestamp()
        unread, tails, mine = set(), {}, {}
        with self.lock:
            try:
                folders = agy_folders(home)
            except (OSError, sqlite3.Error):
                folders = {}
                unread.add("antigravity")
            for cli, (root, pattern) in SOURCES.items():
                for path in (home / root).glob(pattern):
                    try:
                        if now - path.stat().st_mtime >= WEEK:
                            continue
                        name, repo = self._owner(cli, path, identify, folders)
                        # agy는 첫 제목만 보고 이름을 정하므로, 그 팀의 agy 에이전트일 때만 믿는다
                        if repo not in repos or not name or cli == "antigravity" and repos[repo].get(name) != cli:
                            continue
                        tail = tails[path] = self.tails.get(path) or Tail(path, cli)
                        tail.refresh()
                    except OSError:
                        unread.add(cli)
                        continue
                    mine.setdefault((repo, name, cli), {}).update(tail.replies)
            self.tails = tails
            for repo, agents in repos.items():
                for name, cli in agents.items():
                    if cli in SOURCES:
                        mine.setdefault((repo, name, cli), {})
            out = {repo: [] for repo in repos}
            for (repo, name, cli), replies in mine.items():
                rows = [r for r in replies.values() if now - r[0] < WEEK]
                out[repo].append({"agent": name, "cli": cli, "today": total([r for r in rows if r[0] >= midnight]),
                                  "week": total(rows), "last_at": max((r[0] for r in rows), default=None)})
        return {"unread": sorted(unread), "agents": out}


def total(rows):
    if not rows:
        return None
    sums = dict(zip(FIELDS, (sum(column) for column in list(zip(*rows))[1:])))
    return {**sums, "total": sum(sums.values()), "replies": len(rows)}


HISTORY = TokenHistory()
