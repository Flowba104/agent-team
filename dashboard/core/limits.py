"""Shared API usage limits and Agent Team usage reader."""

import os
import re
import subprocess
import sys
import threading
import time
import urllib.error
from concurrent.futures import ThreadPoolExecutor
from datetime import datetime
from email.utils import parsedate_to_datetime

from .token_history import HISTORY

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

    @staticmethod
    def _result(s):
        retry = s["next"] if s["error"] else None
        if s["value"] is None:
            return {"error": s["error"], "retry_at": retry}
        info = dict(s["value"])
        plan = info.pop("_plan", None)
        return {"plan": plan, "at": s["at"], "stale": bool(s["error"]),
                "retry_at": retry, "error": s["error"],
                "windows": [{"label": k, "pct": v[0], "resets": v[1]} for k, v in info.items()]}

    def cached(self, key, fetch):
        with self.lock:
            now = time.time()
            s = self.state.setdefault(key, {"value": None, "at": None, "next": 0, "wait": 0, "error": None})
            if now >= s["next"]:
                try:
                    s.update(value=fetch(), at=now, next=now + LIMITS_TTL, wait=0, error=None)
                except Exception as e:  # 토큰 만료 같은 오류도 30초마다 묻지 않도록 똑같이 쉰다
                    s["wait"] = min(s["wait"] * 2 or BACKOFF[0], BACKOFF[1])
                    ra = retry_after(e)
                    s["next"] = now + (s["wait"] if ra is None else ra)
                    s["error"] = "조회 제한 중" if rate_limited(e) else f"조회 불가 ({type(e).__name__})"
            return self._result(s)

    def get(self, mod):
        return {cli: self.cached(cli, lambda: getattr(mod, f"{cli}_limits")()) for cli in ("claude", "codex")}

    def snapshot(self):
        """Return the current shared cache without triggering a provider request."""
        with self.lock:
            return {cli: self._result(s) for cli, s in self.state.items()}


LIMITS = Limits()
# agy는 최대 15초 걸려 Claude·Codex 조회를 막지 않게 따로 둔다. Google 구독의 한 묶음만 소진돼도
# 팀원 전체를 "한도 소진"으로 읽지 않도록 팀 화면의 limits에도 넣지 않는다
AGY_LIMITS = Limits()

AGY_ROW = re.compile(r"(\S.*?)\s+(Weekly|Five Hour) Limit Remaining\s+(\d+(?:\.\d+)?)%(?:\s+(\S.*))?")
AGY_WINDOWS = {"Five Hour": "5시간", "Weekly": "7일"}


def agy_reset(text):
    """초기화 시각 -> epoch. 터미널에서는 '2026-01-02 03:04 KST', 파이프로 받으면 '2026-01-01T18:04:00Z'로 나온다.
    없거나 모르는 시간대면 None."""
    try:
        at = datetime.fromisoformat(re.sub(r" KST$", "+09:00", (text or "").strip()))
    except ValueError:
        return None
    return at.timestamp() if at.tzinfo else None


def parse_agy_usage(text):
    """agy usage 출력 -> {(묶음, 기간): (사용 %, 초기화)}. agy는 남은 %를 주므로 다른 카드처럼 사용 %로 바꾼다."""
    rows = {}
    for line in text.splitlines():
        m = AGY_ROW.fullmatch(line.strip())
        if m and float(m[3]) <= 100:
            rows[m[1], AGY_WINDOWS[m[2]]] = (100 - float(m[3]), agy_reset(m[4]))
    if not rows:
        raise ValueError("agy usage 출력에 한도가 없습니다")   # 1.5.22 미만이거나 한도가 없는 요금제
    return rows


def agy_limits():
    done = subprocess.run(["agy", "usage"], stdin=subprocess.DEVNULL, capture_output=True, text=True, timeout=15)
    if done.returncode and "sign in" in done.stderr.lower():
        raise RuntimeError("agy에 로그인되어 있지 않습니다")   # _provider_status가 미연결로 읽는다
    if done.returncode:
        raise ValueError("agy usage 실패")
    return parse_agy_usage(done.stdout)


class Usage:
    def __init__(self, repo, team, maildir, script_dir=None):
        self.mod = None
        self.err = None
        self.cache = (0, None)
        self.tokens_cache = (0, None, None)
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

    def _local_tokens(self):
        at, tokens, error = self.tokens_cache
        now = time.time()
        if tokens is not None and now - at < USAGE_TTL:
            return tokens, error
        tokens, error = {}, None
        try:
            for name, (tot, _rl, mtime) in self.mod.collect().items():
                tokens[name] = {**tot, "mtime": mtime}
        except Exception as e:
            error = f"토큰 집계 실패: {type(e).__name__}"
        self.tokens_cache = (time.time(), tokens, error)
        return tokens, error

    def get_local(self):
        """Return cached local token logs without reading or refreshing account limits."""
        if not self.mod:
            return {"tokens": {}, "tokens_error": self.err or "토큰 로그를 읽을 수 없습니다"}
        with self.lock:
            tokens, error = self._local_tokens()
            out = {"tokens": dict(tokens)}
            if error:
                out["tokens_error"] = error
            return out

    def get(self):
        if not self.mod:
            return {"error": self.err}
        with self.lock:
            at, data = self.cache
            if data is not None and time.time() - at < USAGE_TTL:
                return data
            tokens, tokens_error = self._local_tokens()
            data = {"tokens": dict(tokens), "limits": {}, "error": None}
            if tokens_error:
                data["tokens_error"] = tokens_error
                data["error"] = tokens_error
            try:
                data["limits"] = LIMITS.get(self.mod)
                data["limits_at"] = min((v["at"] for v in data["limits"].values() if v.get("at")), default=None)
            except Exception as e:
                data["limits_error"] = f"한도 조회 실패: {type(e).__name__}"
                data["error"] = data["limits_error"]
            self.cache = (time.time(), data)
            return data


PROVIDER_LABELS = {"claude": "Claude Code", "codex": "Codex"}
UNVERIFIED_PROVIDERS = (("gemini", "Gemini CLI"),)   # Antigravity CLI로 대체됐다. 화면에는 없고 응답만 유지한다
TOKEN_FIELDS = (("input_tokens", "inp"), ("output_tokens", "out"),
                ("cache_read_tokens", "cache_r"), ("cache_write_tokens", "cache_w"))
TOKEN_SCOPE = "최근 36시간 내 수정된 세션의 누적값"


def _number(value):
    if isinstance(value, bool) or not isinstance(value, (int, float)):
        return None
    return value if value == value and abs(value) != float("inf") else None


def _provider_status(info):
    if not isinstance(info, dict):
        return "pending"
    if info.get("stale"):
        return "stale"
    error = info.get("error")
    if error == "조회 제한 중":
        return "backoff"
    if error:
        if isinstance(error, str) and ("FileNotFoundError" in error or "RuntimeError" in error):
            return "not_connected"
        return "unavailable"
    if info.get("at") is not None or info.get("windows"):
        return "connected"
    return "pending"


def _public_error(info, status):
    if status == "stale":   # 이전 값을 보여 주는 이유
        return "조회 제한 중" if info.get("error") == "조회 제한 중" else "조회에 실패했습니다"
    if status == "not_connected":
        return "계정이 연결되어 있지 않습니다"
    if status == "backoff":
        return "잠시 뒤 다시 확인합니다"
    if status == "unavailable":
        return "한도를 조회할 수 없습니다"
    return None


def _windows(info):
    out = []
    rows = info.get("windows", []) if isinstance(info, dict) else []
    if not isinstance(rows, (list, tuple)):
        return out
    for row in rows:
        if not isinstance(row, dict):
            continue
        label = row.get("label")
        pct = _number(row.get("pct"))
        if not isinstance(label, str) or not label or pct is None:
            continue
        resets = _number(row.get("resets"))
        out.append({"label": label, "pct": pct, "resets": resets})
    return out


def _agent_cli(usage):
    mod = getattr(usage, "mod", None)
    load_agents = getattr(getattr(mod, "lib", None), "load_agents", None)
    if not callable(load_agents):
        return {}
    try:
        agents = load_agents()
        return agents if isinstance(agents, dict) else {}
    except Exception:
        return {}


def _repo_token_entry(provider, repo_name, team_names, records):
    totals = {}
    for output_key, input_key in TOKEN_FIELDS:
        values = [_number(row.get(input_key)) for row in records]
        if values and all(value is not None for value in values):
            totals[output_key] = sum(values)
    if provider == "codex" and all(key in totals for key in ("input_tokens", "output_tokens")):
        totals["total_tokens"] = totals["input_tokens"] + totals["output_tokens"]
    elif provider == "claude" and all(key in totals for key, _ in TOKEN_FIELDS):
        totals["total_tokens"] = sum(totals[key] for key, _ in TOKEN_FIELDS)
    mtimes = [_number(row.get("mtime")) for row in records]
    entry = {"repo_name": repo_name, "teams": team_names, **totals}
    if mtimes and all(value is not None for value in mtimes):
        entry["updated_at"] = max(mtimes)
    return entry


def _history(repos):
    """에이전트별 오늘·최근 7일 토큰. 읽지 못하면 None이다. 빈 목록은 읽었지만 팀이 없다는 뜻이다."""
    identify = next((usage.mod.identify for group in repos.values() for usage in group["usages"]
                     if hasattr(getattr(usage, "mod", None), "identify")), None)
    if repos and identify is None:
        return None
    agents = {path: {name: config[0] for usage in group["usages"] for name, config in _agent_cli(usage).items()
                     if isinstance(config, (tuple, list)) and config} for path, group in repos.items()}
    try:
        found = HISTORY.read(agents, identify)
    except Exception:   # 막대만 못 그린다. 한도와 누적은 그대로 보여야 한다
        return None
    return {"unread": found["unread"], "agents": [{"repo_name": repos[path]["repo_name"], "teams": repos[path]["teams"], **row}
                                                  for path, rows in found["agents"].items() for row in rows]}


def control_center_usage(teams):
    """Return shared account limits and non-duplicated local token logs for the Control Center."""
    repos = {}
    for team_info in teams or []:
        if not isinstance(team_info, (tuple, list)) or len(team_info) < 4:
            continue
        repo, team, _maildir, usage = team_info[:4]
        try:
            repo_path = os.path.realpath(os.fspath(repo))
        except (TypeError, ValueError):
            continue
        group = repos.setdefault(repo_path, {"repo_name": os.path.basename(repo_path), "teams": [], "usages": []})
        if team not in group["teams"]:
            group["teams"].append(team)
        group["usages"].append(usage)

    pool = ThreadPoolExecutor(1)
    agy = pool.submit(AGY_LIMITS.cached, "antigravity", agy_limits)
    pool.shutdown(wait=False)
    limit_mod = next((getattr(usage, "mod", None)
                      for group in repos.values() for usage in group["usages"]
                      if getattr(usage, "mod", None)), None)
    try:
        account_limits = LIMITS.get(limit_mod) if limit_mod is not None else LIMITS.snapshot()
    except Exception:
        account_limits = LIMITS.snapshot()
    token_entries = {provider: [] for provider in PROVIDER_LABELS}
    token_errors = {provider: False for provider in PROVIDER_LABELS}
    for group in repos.values():
        usable = next((usage for usage in group["usages"] if getattr(usage, "mod", None)), None)
        usage_data = {}
        if usable is not None:
            try:
                get_local = getattr(usable, "get_local", None)
                usage_data = (get_local() if callable(get_local) else usable.get()) or {}
            except Exception:
                usage_data = {"tokens_error": "token log lookup failed"}
        else:
            usage_data = {"tokens_error": "token log reader unavailable"}

        agent_cli, ambiguous = {}, set()
        for usage in group["usages"]:
            for name, config in _agent_cli(usage).items():
                cli = config[0] if isinstance(config, (tuple, list)) and config else None
                if name in agent_cli and agent_cli[name] != cli:
                    ambiguous.add(name)
                else:
                    agent_cli[name] = cli
        for name in ambiguous:
            agent_cli.pop(name, None)

        token_error = bool(usage_data.get("tokens_error")) or not getattr(usable, "mod", None)
        raw_tokens = usage_data.get("tokens") if isinstance(usage_data, dict) else None
        if token_error or not isinstance(raw_tokens, dict):
            for provider in PROVIDER_LABELS:
                token_errors[provider] = True
            continue
        records = {provider: [] for provider in PROVIDER_LABELS}
        for name, totals in raw_tokens.items():
            provider = agent_cli.get(name)
            if provider not in records or not isinstance(totals, dict):
                continue
            if not any(totals.get(key) for _, key in TOKEN_FIELDS):   # usage.py는 기록이 없는 로그도 0으로 채운다
                continue
            records[provider].append(totals)
        for provider, rows in records.items():
            if rows:
                token_entries[provider].append(_repo_token_entry(
                    provider, group["repo_name"], list(group["teams"]), rows))

    providers = []
    for provider, label in PROVIDER_LABELS.items():
        info = account_limits.get(provider, {}) if isinstance(account_limits, dict) else {}
        status = _provider_status(info)
        entries = token_entries[provider]
        token_status = "unavailable" if token_errors[provider] and not entries else (
            "partial" if token_errors[provider] else "available" if entries else "no_data")
        plan = info.get("plan") if isinstance(info, dict) and isinstance(info.get("plan"), str) else None
        if plan is not None and not plan.strip(" ?"):
            plan = None
        providers.append({
            "id": provider, "label": label, "status": status,
            "observed_at": _number(info.get("at")) if isinstance(info, dict) else None,
            "retry_at": _number(info.get("retry_at")) if isinstance(info, dict) else None,
            "error": _public_error(info, status),
            "plan": plan,
            "windows": _windows(info),
            "token_usage": {"source": "로컬 세션 로그", "scope": TOKEN_SCOPE,
                            "status": token_status, "entries": entries},
        })
    info = agy.result()
    status = _provider_status(info)
    windows = [{"group": w["label"][0], "label": w["label"][1], "pct": w["pct"], "resets": w["resets"]} for w in info.get("windows", [])]
    providers.append({
        "id": "antigravity", "label": "Antigravity", "status": status, "observed_at": info.get("at"),
        "retry_at": info.get("retry_at"), "error": _public_error(info, status), "plan": None,
        "windows": sorted(windows, key=lambda w: w["label"]),
        "token_usage": {"status": "unverified", "entries": []}})
    for provider, label in UNVERIFIED_PROVIDERS:
        providers.append({"id": provider, "label": label, "status": "unverified",
                          "windows": [], "token_usage": {"status": "unverified", "entries": []}})
    return {"providers": providers, "history": _history(repos)}
