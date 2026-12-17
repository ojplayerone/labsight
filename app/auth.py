"""Single-owner authentication: argon2 password, optional second factor (authenticator app or a
one-time recovery code, see second_factor.py), server-side sessions,
login rate limiting. Sessions live in memory, so a container restart logs you out.

Sessions end at the absolute limit (DASH_SESSION_HOURS) or after DASH_IDLE_MINUTES without
user activity. Only POST /api/activity (sent by the page on mouse/keyboard/touch input) and
login count as activity; the page's background polling never keeps a session alive."""
from __future__ import annotations

import hmac
import secrets
import time
from collections import defaultdict, deque
from dataclasses import dataclass
from pathlib import Path

from argon2 import PasswordHasher
from argon2.exceptions import InvalidHashError, VerificationError

from .config import settings
from .second_factor import SecondFactor

COOKIE_NAME = "hd_session"
_ph = PasswordHasher()
# Used when the username is wrong, so both paths cost the same time.
_DUMMY_HASH = _ph.hash(secrets.token_urlsafe(16))

MAX_FAILURES = 5
WINDOW_SECONDS = 15 * 60
LOCK_SECONDS = 15 * 60


@dataclass
class Session:
    user: str
    expires: float
    last_active: float
    app: bool = False      # signed in from the installed app (home screen)


_sessions: dict[str, Session] = {}
factor: SecondFactor = SecondFactor(Path("/nonexistent/auth.json"), settings.totp_secret)  # replaced by init()


def init(data_dir: Path) -> None:
    global factor
    factor = SecondFactor(data_dir / "auth.json", settings.totp_secret)
_failures: dict[str, deque[float]] = defaultdict(deque)
_locked_until: dict[str, float] = {}


def _prune(now: float) -> None:
    for token in [t for t, s in _sessions.items() if _ended(s, now)]:
        _sessions.pop(token, None)


def idle_seconds(sess: Session | None = None) -> int:
    """The idle limit for this session (0 = off). The installed app's limit only ever shortens it, so a
    client that claims to be the app can't stay signed in longer than a browser."""
    web = int(settings.idle_minutes * 60)
    if sess is None or not sess.app:
        return web
    app = int(settings.app_idle_minutes * 60)
    if not app:
        return web
    return min(web, app) if web else app


def _ended(sess: Session, now: float) -> bool:
    idle = idle_seconds(sess)
    return sess.expires < now or (idle > 0 and now - sess.last_active > idle)


def is_locked(ip: str) -> int:
    """Seconds remaining on a lockout for this IP (0 = not locked)."""
    until = _locked_until.get(ip, 0)
    remaining = int(until - time.time())
    return remaining if remaining > 0 else 0


def _record_failure(ip: str) -> None:
    now = time.time()
    q = _failures[ip]
    q.append(now)
    while q and q[0] < now - WINDOW_SECONDS:
        q.popleft()
    if len(q) >= MAX_FAILURES:
        _locked_until[ip] = now + LOCK_SECONDS
        q.clear()


def check_password(username: str, password: str) -> bool:
    user_ok = hmac.compare_digest(username.encode(), settings.username.encode()) and bool(settings.username)
    target_hash = settings.password_hash if user_ok else _DUMMY_HASH
    try:
        pw_ok = _ph.verify(target_hash, password)
    except (VerificationError, InvalidHashError):
        pw_ok = False
    return user_ok and pw_ok


def check_credentials(username: str, password: str, otp: str, ip: str) -> tuple[bool, bool]:
    """(ok, recovery_code_used). The second factor is only checked after a correct password, so
    a wrong password can't burn a recovery code or a TOTP step."""
    ok = check_password(username, password)
    used_recovery = False
    if ok and factor.enabled:
        if factor.check_totp(otp):
            pass
        elif factor.use_recovery(otp):
            used_recovery = True
        else:
            ok = False
    if ok:
        _failures.pop(ip, None)
    else:
        _record_failure(ip)
    return ok, used_recovery


def create_session(user: str, app: bool = False) -> str:
    now = time.time()
    _prune(now)
    token = secrets.token_urlsafe(32)
    _sessions[token] = Session(user=user, expires=now + settings.session_hours * 3600, last_active=now, app=app)
    return token


def get_session(token: str | None) -> Session | None:
    if not token:
        return None
    sess = _sessions.get(token)
    if not sess:
        return None
    if _ended(sess, time.time()):
        _sessions.pop(token, None)
        return None
    return sess


def touch(token: str | None) -> Session | None:
    """Record user activity on a live session."""
    sess = get_session(token)
    if sess:
        sess.last_active = time.time()
    return sess


def session_info(sess: Session) -> dict:
    now = time.time()
    idle = idle_seconds(sess)
    return {
        "idle_seconds": idle,
        "idle_remaining": max(0, int(idle - (now - sess.last_active))) if idle else None,
        "expires_in": max(0, int(sess.expires - now)),
    }


def destroy_session(token: str | None) -> None:
    if token:
        _sessions.pop(token, None)


def hash_password(password: str) -> str:
    return _ph.hash(password)
