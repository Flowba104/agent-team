"""Read-only GitHub and git queries used by Control Center views and reports."""

import json
import os
import re
import subprocess
import threading
import time
from pathlib import Path
from urllib.parse import urlsplit


COMMIT_LIMIT = 1000


def _github_remote(repo, timeout, run):
    """Return whether gh has a configured remote to inspect."""
    argv = ["git", "remote", "-v"]
    try:
        reply = run(argv, cwd=str(Path(repo).resolve()), timeout=timeout, text=True, capture_output=True,
                    env={**os.environ, "LC_ALL": "C"})
    except (OSError, subprocess.TimeoutExpired):
        return "error"
    if reply.returncode:
        return "not_connected" if "not a git repository" in (reply.stderr or "").lower() else "error"
    return "connected" if (reply.stdout or "").strip() else "not_connected"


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
    argv = ["git", "log", f"-{COMMIT_LIMIT}", "--format=%H%x09%cI%x09%s"]
    try:
        reply = run(argv, cwd=str(Path(repo).resolve()), timeout=timeout, text=True, capture_output=True)
    except (OSError, subprocess.TimeoutExpired):
        return {"items": [], "error": "git 저장소 조회에 실패했거나 제한 시간을 넘었습니다"}
    if reply.returncode:
        return {"items": [], "error": "git log 조회에 실패했습니다"}
    items = []
    for line in (reply.stdout or "").splitlines()[:COMMIT_LIMIT]:
        parts = line.split("\t", 2)
        if len(parts) != 3 or not re.fullmatch(r"[0-9a-fA-F]{7,40}", parts[0]) or len(parts[1]) > 40:
            continue
        items.append({"hash": parts[0], "time": parts[1], "subject": parts[2][:240]})
    return {"items": items, "error": None, "truncated": len(items) >= COMMIT_LIMIT}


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
