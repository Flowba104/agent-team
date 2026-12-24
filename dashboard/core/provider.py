"""설명하기에 쓰는 구독 CLI. 한 번 부르고, 다시 시도하지 않고, 도구와 저장소를 주지 않는다."""

import json
import os
import re
import shutil
import signal
import subprocess
import tempfile
from pathlib import Path

if __package__ and "." in __package__:
    from .session_log import mask
else:
    from core.session_log import mask

TIMEOUT = 300
# 허용 목록만 넘긴다. ANTHROPIC_API_KEY, OPENAI_API_KEY, CLAUDE_CODE_USE_* 같은 것이 있으면 API 과금으로 바뀐다
ENV_KEYS = {"PATH", "HOME", "USER", "LOGNAME", "LANG", "TMPDIR", "CLAUDE_CONFIG_DIR", "CLAUDE_CODE_OAUTH_TOKEN",
            "CODEX_HOME", "HTTP_PROXY", "HTTPS_PROXY", "NO_PROXY", "http_proxy", "https_proxy", "no_proxy"}


COMMANDS = {"antigravity": "agy"}   # 나머지는 id가 곧 명령이다
# agy에는 도구를 빼는 옵션이 없다. 차단 규칙은 어떤 모드의 허용보다 먼저다. AI 크레딧은 구독 한도를 넘긴 뒤의 추가 과금이다
AGY_SETTINGS = {"permissions": {"deny": [f"{tool}(*)" for tool in ("read_file", "write_file", "command", "read_url", "execute_url", "download_url", "mcp", "unsandboxed")]},
                "agentMode": "", "useG1Credits": False}   # agentMode가 없으면 스스로 승인하는 auto로 돌 수 있다


class ProviderError(Exception):
    """화면에 그대로 보여도 되는 한국어 이유."""


def child_env(environ=None):
    env = {k: v for k, v in (os.environ if environ is None else environ).items()
           if k in ENV_KEYS or k.startswith(("LC_", "XDG_"))}
    return {**env, "CLAUDE_CODE_MAX_RETRIES": "0", "CLAUDE_CODE_DISABLE_NONESSENTIAL_TRAFFIC": "1"}


def reason(detail):
    for pattern, text in ((r"log ?in|logged|auth|credential|\b401\b", "로그인이 필요합니다"),
                          (r"limit|quota|\b429\b", "사용 한도를 넘었습니다")):
        if re.search(pattern, detail, re.I):
            break
    else:
        text = "호출에 실패했습니다"
    shown = mask(" ".join(detail.split()))[:200]
    return f"{text}: {shown}" if shown else text


class Provider:
    def __init__(self, id, label, timeout=TIMEOUT):
        self.id, self.label, self.timeout = id, label, timeout

    def available(self):
        return shutil.which(COMMANDS.get(self.id, self.id)) is not None

    def argv(self, system, out):
        if self.id == "claude":   # --bare는 API 키 과금으로 바뀌고 --json-schema는 안에서 다시 시도한다
            return ["claude", "-p", "--output-format", "json", "--restricted", "--safe-mode", "--strict-mcp-config",
                    "--tools", "", "--no-session-persistence", "--model", "sonnet", "--system-prompt", system]
        if self.id == "antigravity":
            return ["agy", "--input-format", "stream-json", "--output-format", "stream-json", "--sandbox", "--no-server",
                    "--disable-slash-commands", "--settings", json.dumps(AGY_SETTINGS)]
        return ["codex", "exec", "--skip-git-repo-check", "--ephemeral", "--ignore-user-config", "-s", "read-only",
                "--disable", "shell_tool", "--disable", "unified_exec", "--disable", "apps", "--disable", "plugins",
                "--disable", "hooks", "-c", 'web_search="disabled"', "-o", out, "-"]

    def run(self, system, prompt):
        """모델이 쓴 글. 실패하면 ProviderError."""
        with tempfile.TemporaryDirectory() as cwd, tempfile.TemporaryDirectory() as outdir:
            out = str(Path(outdir) / "out.txt")
            text = prompt if self.id == "claude" else f"{system}\n\n{prompt}"   # codex와 agy에는 지시문 옵션이 없다
            if self.id == "antigravity":   # 인자 하나는 128KB까지라 긴 입력은 stdin의 JSON 한 줄로만 넘길 수 있다
                text = json.dumps({"event": "user", "message": {"content": text}}) + "\n"
            try:
                proc = subprocess.Popen(self.argv(system, out), cwd=cwd, env=child_env(), start_new_session=True,
                                        stdin=subprocess.PIPE, stdout=subprocess.PIPE, stderr=subprocess.PIPE)
            except OSError as e:
                raise ProviderError(f"{self.label}를 실행하지 못했습니다: {type(e).__name__}")
            try:
                stdout, stderr = proc.communicate(text.encode("utf-8", "replace"), timeout=self.timeout)
            except subprocess.TimeoutExpired:
                raise ProviderError(f"시간 초과: {self.timeout}초 안에 끝나지 않았습니다")
            finally:
                if proc.poll() is None:
                    os.killpg(proc.pid, signal.SIGKILL)
                    proc.communicate()
            stdout, stderr = stdout.decode("utf-8", "replace"), stderr.decode("utf-8", "replace")
            return self.parse(proc.returncode, stdout, stderr, out)

    def parse(self, code, stdout, stderr, out):
        if self.id == "claude":
            try:
                data = json.loads(stdout)
                failed, result = data["is_error"], data.get("result")   # subtype은 오류여도 success다
            except (ValueError, KeyError, TypeError, AttributeError):
                raise ProviderError(reason(stderr or stdout) if code else "응답 형식 오류")
            if failed or code:
                raise ProviderError(reason(str(result or stderr)))
        elif self.id == "antigravity":
            try:
                events = [json.loads(line) for line in stdout.splitlines() if line.strip()]
                data = next(e["result"] for e in reversed(events) if e["event"] == "result")
                failed, result = data["status"] != "SUCCESS", data.get("response")
            except (ValueError, KeyError, TypeError, StopIteration):
                raise ProviderError(reason(stderr or stdout) if code else "응답 형식 오류")
            if failed or code:
                raise ProviderError(reason(str(data.get("error") or stderr)))
        else:
            if code:
                raise ProviderError(reason(stderr))
            try:
                result = Path(out).read_text(encoding="utf-8", errors="replace")
            except OSError:
                result = None
        if not isinstance(result, str) or not result.strip():
            raise ProviderError("응답 형식 오류")
        return result


def providers():
    return [Provider("claude", "Claude Code"), Provider("codex", "Codex"), Provider("antigravity", "Antigravity")]
