"""Read-only GitHub and git queries used by Control Center views and reports."""

import functools
import json
import os
import re
import subprocess
import threading
import time
from pathlib import Path
from urllib.parse import urlsplit


COMMIT_LIMIT = 1000


# 메시지를 읽어 구분하므로 영어로 고정하고, 다른 git 작업의 잠금과 부딪히지 않게 한다
GIT_ENV = {"LC_ALL": "C", "GIT_OPTIONAL_LOCKS": "0"}


def _git(repo, argv, timeout, run):
    """(상태, 출력). 상태는 ok, no_repo(git 저장소가 아님), error."""
    try:
        reply = run(["git", *argv], cwd=str(Path(repo).resolve()), timeout=timeout, text=True, capture_output=True,
                    env={**os.environ, **GIT_ENV})
    except (OSError, subprocess.TimeoutExpired):
        return "error", ""
    if reply.returncode:
        err = (reply.stderr or "").lower()
        return ("no_repo" if "not a git repository" in err else "empty" if "does not have any commits yet" in err else "error"), ""
    return "ok", reply.stdout or ""


def _github_remote(repo, timeout, run):
    """connected, no_remote, no_repo, error. 원격이 GitHub인지는 gh가 정한다."""
    status, out = _git(repo, ["remote", "-v"], timeout, run)
    return status if status != "ok" else "connected" if out.strip() else "no_remote"


def git_info(repo, timeout=5, run=subprocess.run):
    """팀 상세의 Git 줄. 원격이 없을 때만 로컬 정보를 더 읽는다."""
    status = _github_remote(repo, timeout, run)
    if status != "no_remote":
        return {"status": status}
    state, out = _git(repo, ["status", "--porcelain=v2", "--branch"], timeout, run)
    logged, last = _git(repo, ["log", "-1", "--format=%h%x09%cI%x09%s"], timeout, run)
    if state != "ok" or logged not in ("ok", "empty"):
        return {"status": "error"}
    lines = out.splitlines()
    branch = next((x.removeprefix("# branch.head ") for x in lines if x.startswith("# branch.head ")), None)
    commit = last.strip().split("\t", 2)
    return {"status": status, "branch": None if branch == "(detached)" else branch,
            "changed": sum(not x.startswith("#") for x in lines),
            "last_commit": dict(zip(("hash", "time", "subject"), commit)) if len(commit) == 3 else None}


def repo_summary(repo, timeout=5, run=subprocess.run, count=5):
    """프로젝트 상세의 Git 구역. status: ok, no_repo, error. remote는 원격이 있는지."""
    remote = _github_remote(repo, timeout, run)
    if remote in ("no_repo", "error"):
        return {"status": remote}
    state, out = _git(repo, ["status", "--porcelain=v2", "--branch"], timeout, run)
    logged, last = _git(repo, ["log", f"-{count}", "--format=%h%x09%cI%x09%s"], timeout, run)
    if state != "ok" or logged not in ("ok", "empty"):
        return {"status": "error"}
    lines = out.splitlines()
    branch = next((x.removeprefix("# branch.head ") for x in lines if x.startswith("# branch.head ")), None)
    commits = [dict(zip(("hash", "time", "subject"), row)) for row in (x.split("\t", 2) for x in last.splitlines()) if len(row) == 3]
    return {"status": "ok", "remote": remote == "connected", "branch": None if branch == "(detached)" else branch,
            "changed": sum(not x.startswith("#") for x in lines), "commits": commits}


@functools.lru_cache(maxsize=64)
def _git_info_at(repo, _slot):
    return git_info(repo)


def cached_git_info(repo):
    """화면은 3초마다 묻지만 git은 30초에 한 번만 부른다."""
    return _git_info_at(str(repo), int(time.monotonic() // 30))


def _remote_unavailable(reply):
    return "none of the git remotes configured for this repository point to a known GitHub host" in (reply.stderr or "")


class IssueCache:
    """Read open decision issues once per repository every 60 seconds."""

    def __init__(self, ttl=60, timeout=8, run=subprocess.run, clock=time.monotonic):
        self.ttl = ttl
        self.timeout = timeout
        self.run = run
        self.clock = clock
        self._cache = {}
        self._locks = {}
        self._guard = threading.Lock()

    def get(self, repo):
        key = str(Path(repo).resolve())
        with self._guard:
            cached = self._cache.get(key)
            if cached and cached[0] > self.clock():
                return cached[1]
            lock = self._locks.setdefault(key, threading.Lock())
        with lock:
            with self._guard:
                cached = self._cache.get(key)
                if cached and cached[0] > self.clock():
                    return cached[1]
            result = self._list(key)
            with self._guard:
                self._cache[key] = (self.clock() + self.ttl, result)
            return result

    def _list(self, repo):
        remote_status = _github_remote(repo, self.timeout, self.run)
        if remote_status != "connected":
            return {"issues": [], "error": "GitHub 저장소 확인에 실패했습니다" if remote_status == "error" else None,
                    "status": remote_status}
        argv = ["gh", "issue", "list", "--state", "open", "--label", "결정 필요",
                "--json", "number,title,url,labels,updatedAt", "--limit", "1000"]
        try:
            reply = self.run(argv, cwd=repo, timeout=self.timeout, text=True, capture_output=True)
        except (OSError, subprocess.TimeoutExpired):
            return {"issues": [], "error": "gh 조회에 실패했거나 제한 시간을 넘었습니다", "status": "error"}
        if reply.returncode:
            detail = (reply.stderr or "").strip()
            if _remote_unavailable(reply):
                return {"issues": [], "error": None, "status": "not_connected"}
            return {"issues": [], "error": detail[:240] or "gh issue list가 실패했습니다", "status": "error"}
        try:
            rows = json.loads(reply.stdout)
        except (TypeError, json.JSONDecodeError):
            return {"issues": [], "error": "gh가 올바르지 않은 JSON을 반환했습니다", "status": "error"}
        if not isinstance(rows, list):
            return {"issues": [], "error": "gh가 이슈 목록을 반환하지 않았습니다", "status": "error"}
        issues = []
        for row in rows:
            if not isinstance(row, dict):
                continue
            labels = row.get("labels") or []
            if not any(isinstance(label, dict) and label.get("name") == "결정 필요" for label in labels):
                continue
            url = row.get("url") or ""
            try:
                parsed = urlsplit(url)
                port = parsed.port
            except ValueError:
                continue
            if (parsed.scheme != "https" or parsed.hostname != "github.com" or port not in (None, 443)
                    or parsed.username or parsed.password):
                continue
            number = row.get("number")
            if not isinstance(number, int) or number < 1:
                continue
            issues.append({"number": number, "title": str(row.get("title") or "(제목 없음)"), "url": url, "updated_at": row.get("updatedAt")})
        return {"issues": issues, "error": None, "status": "connected"}


def commit_activity(repo, timeout=8, run=subprocess.run):
    """Read a bounded commit history from a registered repository with fixed argv."""
    status, out = _git(repo, ["log", f"-{COMMIT_LIMIT}", "--format=%H%x09%aI%x09%s"], timeout, run)
    if status == "error":
        return {"items": [], "error": "git 기록 조회에 실패했거나 제한 시간을 넘었습니다", "status": status}
    if status == "no_repo":
        return {"items": [], "error": None, "status": status}
    items = []
    for line in out.splitlines()[:COMMIT_LIMIT]:
        parts = line.split("\t", 2)
        if len(parts) != 3 or not re.fullmatch(r"[0-9a-fA-F]{7,40}", parts[0]) or len(parts[1]) > 40:
            continue
        items.append({"hash": parts[0], "time": parts[1], "subject": parts[2][:240]})
    return {"items": items, "error": None, "status": "ok", "truncated": len(items) >= COMMIT_LIMIT}


def issue_status(repo, timeout=8, run=subprocess.run):
    """Read open and closed issues from one registered repository, without changing C2's cache."""
    remote_status = _github_remote(repo, timeout, run)
    if remote_status != "connected":
        return {"issues": [], "error": "GitHub 저장소 확인에 실패했습니다" if remote_status == "error" else None,
                "status": remote_status}
    argv = ["gh", "issue", "list", "--state", "all", "--json",
            "number,title,url,state,createdAt,closedAt,body", "--limit", "1000"]
    try:
        reply = run(argv, cwd=str(Path(repo).resolve()), timeout=timeout, text=True, capture_output=True)
    except (OSError, subprocess.TimeoutExpired):
        return {"issues": [], "error": "GitHub 이슈 조회가 불가능하거나 제한 시간을 넘었습니다", "status": "error"}
    if reply.returncode:
        if _remote_unavailable(reply):
            return {"issues": [], "error": None, "status": "not_connected"}
        return {"issues": [], "error": "GitHub 이슈 조회 권한이 없거나 명령이 실패했습니다", "status": "error"}
    try:
        rows = json.loads(reply.stdout)
    except (TypeError, json.JSONDecodeError):
        return {"issues": [], "error": "GitHub 이슈 조회가 올바른 JSON을 반환하지 않았습니다", "status": "error"}
    if not isinstance(rows, list):
        return {"issues": [], "error": "GitHub 이슈 목록을 읽을 수 없습니다", "status": "error"}
    issues = []
    for row in rows:
        if not isinstance(row, dict):
            continue
        number, state, url = row.get("number"), str(row.get("state", "")).upper(), row.get("url", "")
        try:
            parsed = urlsplit(url)
            port = parsed.port
        except (TypeError, ValueError):
            continue
        if (not isinstance(number, int) or number < 1 or state not in {"OPEN", "CLOSED"}
                or parsed.scheme != "https" or parsed.hostname != "github.com" or port not in (None, 443)
                or parsed.username or parsed.password or not re.fullmatch(r"/[^/\s]+/[^/\s]+/issues/\d+", parsed.path)):
            continue
        issue = {"number": number, "title": str(row.get("title") or "(제목 없음)")[:300], "state": state}
        for field, key in (("createdAt", "created_at"), ("closedAt", "closed_at")):
            value = row.get(field)
            if isinstance(value, str) and len(value) <= 40:
                issue[key] = value
        body = row.get("body")
        if isinstance(body, str):
            issue["body"] = body[:4000]
        issues.append(issue)
    return {"issues": issues, "error": None, "status": "connected"}
