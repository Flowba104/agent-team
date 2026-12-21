"""Shared API usage limits and Agent Team usage reader."""

import os
import sys
import threading
import time
import urllib.error
from email.utils import parsedate_to_datetime

USAGE_TTL = 30          # usage.py 결과 캐시 (세션 로그를 통째로 읽어서 비쌈)
LIMITS_TTL = 5 * 60     # 한도 조회가 성공하면 이만큼 다시 묻지 않는다
BACKOFF = (10 * 60, 60 * 60)   # 조회가 실패하면 처음 쉬는 시간, 두 배씩 늘려 이 최대까지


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
