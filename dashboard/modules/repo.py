"""Shared GitHub repository reads used by the Control Center Overview."""

import json
import subprocess
import threading
import time
from pathlib import Path
from urllib.parse import urlsplit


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
        argv = ["gh", "issue", "list", "--state", "open", "--label", "결정 필요",
                "--json", "number,title,url,labels", "--limit", "1000"]
        try:
            reply = self.run(argv, cwd=repo, timeout=self.timeout, text=True, capture_output=True)
        except (OSError, subprocess.TimeoutExpired):
            return {"issues": [], "error": "gh 조회에 실패했거나 제한 시간을 넘었습니다"}
        if reply.returncode:
            detail = (reply.stderr or "").strip()
            return {"issues": [], "error": detail[:240] or "gh issue list가 실패했습니다"}
        try:
            rows = json.loads(reply.stdout)
        except (TypeError, json.JSONDecodeError):
            return {"issues": [], "error": "gh가 올바르지 않은 JSON을 반환했습니다"}
        if not isinstance(rows, list):
            return {"issues": [], "error": "gh가 이슈 목록을 반환하지 않았습니다"}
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
            issues.append({"number": number, "title": str(row.get("title") or "(제목 없음)"), "url": url})
        return {"issues": issues, "error": None}
