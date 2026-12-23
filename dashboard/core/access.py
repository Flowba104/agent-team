"""원격 모드의 접속 토큰과 로그인 쿠키. 토큰 값은 어디에도 찍지 않는다."""

import hashlib
import hmac
import os
import secrets
import stat
from pathlib import Path

COOKIE = "cc_session"
MAX_AGE = 365 * 24 * 3600


def load_token(path):
    """토큰 파일을 읽는다. 없으면 0600으로 만든다. 믿을 수 없으면 ValueError."""
    path = Path(path)
    path.parent.mkdir(mode=0o700, parents=True, exist_ok=True)
    try:
        fd = os.open(path, os.O_WRONLY | os.O_CREAT | os.O_EXCL, 0o600)
    except FileExistsError:
        pass
    else:
        with os.fdopen(fd, "w") as f:
            f.write(secrets.token_urlsafe(32) + "\n")
    if stat.S_IMODE(path.stat().st_mode) & ~0o600:
        raise ValueError(f"접속 토큰 파일의 권한이 넓습니다. chmod 600 {path}")
    token = path.read_text(encoding="utf-8", errors="replace").strip()
    if len(token) < 32:
        raise ValueError(f"접속 토큰이 비었거나 짧습니다(32자 이상). 파일을 지우고 다시 켜세요: {path}")
    return token


class Access:
    def __init__(self, path):
        self.path = Path(path)
        self._token = load_token(path).encode()
        self._session = hmac.new(self._token, b"control-center-session", hashlib.sha256).hexdigest().encode()

    def check(self, token):
        return isinstance(token, str) and hmac.compare_digest(token.encode("utf-8", "replace"), self._token)

    def logged_in(self, cookie_header):
        found = False
        for part in (cookie_header or "").split(";"):
            name, _, value = part.strip().partition("=")
            if name == COOKIE:
                found |= hmac.compare_digest(value.encode("utf-8", "replace"), self._session)
        return found

    def cookie(self, secure):
        return (f"{COOKIE}={self._session.decode()}; HttpOnly; SameSite=Strict; Path=/; Max-Age={MAX_AGE}"
                + ("; Secure" if secure else ""))
