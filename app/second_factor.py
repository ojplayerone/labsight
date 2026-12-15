"""Second factor for the owner login: authenticator app (TOTP) and one-time recovery codes.

Set up from the profile panel (or, as before, with DASH_TOTP_SECRET in .env, which then wins and
can only be changed in .env). Stored in DATA_DIR/auth.json (mode 600):

- totp:      the base32 secret (it has to be readable to check codes, like any TOTP server);
- recovery:  argon2 hashes of the unused recovery codes, never the codes themselves;
- last_step: the last accepted 30-second step, so a code can't be replayed.

Recovery codes are 10 random codes like "K7QM-3XPD-9TWE" (60 bits each), shown once. Each works
once in place of the authenticator code. Using one is logged and sent as a notification.
"""
from __future__ import annotations

import io
import json
import logging
import os
import re
import secrets
import time
from pathlib import Path

import pyotp
from argon2 import PasswordHasher
from argon2.exceptions import InvalidHashError, VerificationError

log = logging.getLogger("labsight")

RECOVERY_COUNT = 10
_ALPHABET = "23456789ABCDEFGHJKMNPQRSTUVWXYZ"   # no 0/O, 1/I/L
_RECOVERY_RE = re.compile(r"^[2-9A-Z]{4}-?[2-9A-Z]{4}-?[2-9A-Z]{4}$")
_ph = PasswordHasher(time_cost=2, memory_cost=19456, parallelism=1)


def _normalise(code: str) -> str:
    return re.sub(r"[\s-]", "", code or "").upper()


def looks_like_recovery(code: str) -> bool:
    c = (code or "").strip().upper().replace(" ", "")
    return bool(_RECOVERY_RE.match(c))


def new_recovery_codes(n: int = RECOVERY_COUNT) -> list[str]:
    out = []
    for _ in range(n):
        raw = "".join(secrets.choice(_ALPHABET) for _ in range(12))
        out.append(f"{raw[:4]}-{raw[4:8]}-{raw[8:]}")
    return out


def qr_svg(uri: str) -> str:
    """The otpauth:// URI as an SVG string (shown as a data: image, so no script or network)."""
    import qrcode
    import qrcode.image.svg

    img = qrcode.make(uri, image_factory=qrcode.image.svg.SvgPathFillImage, border=2, box_size=8)
    buf = io.BytesIO()
    img.save(buf)
    return buf.getvalue().decode()


class SecondFactor:
    def __init__(self, path: Path, env_secret: str = "") -> None:
        self.path = path
        self.env_secret = env_secret.strip()
        self.totp: str = ""
        self.recovery: list[str] = []
        self.last_step = 0
        self.saved = True
        self._load()

    # ------------------------------------------------------------ persistence
    def _load(self) -> None:
        try:
            raw = json.loads(self.path.read_text(encoding="utf-8"))
        except (OSError, ValueError):
            return
        if not isinstance(raw, dict):
            return
        if isinstance(raw.get("totp"), str):
            self.totp = raw["totp"]
        if isinstance(raw.get("recovery"), list):
            self.recovery = [h for h in raw["recovery"] if isinstance(h, str)]
        if isinstance(raw.get("last_step"), int):
            self.last_step = raw["last_step"]

    def save(self) -> bool:
        try:
            self.path.parent.mkdir(parents=True, exist_ok=True)
            tmp = self.path.with_suffix(".tmp")
            fd = os.open(tmp, os.O_WRONLY | os.O_CREAT | os.O_TRUNC, 0o600)
            with os.fdopen(fd, "w", encoding="utf-8") as fh:
                json.dump({"totp": self.totp, "recovery": self.recovery, "last_step": self.last_step}, fh)
            tmp.replace(self.path)
            self.saved = True
        except OSError as exc:
            log.warning("2fa: cannot write %s (%s); changes last until restart", self.path, exc)
            self.saved = False
        return self.saved

    # ------------------------------------------------------------ state
    @property
    def secret(self) -> str:
        return self.env_secret or self.totp

    @property
    def enabled(self) -> bool:
        return bool(self.secret)

    @property
    def source(self) -> str | None:
        if self.env_secret:
            return "env"
        return "app" if self.totp else None

    def status(self) -> dict:
        return {"enabled": self.enabled, "source": self.source, "recovery_left": len(self.recovery),
                "recovery_total": RECOVERY_COUNT, "saved": self.saved}

    # ------------------------------------------------------------ checks
    @staticmethod
    def matching_step(secret: str, code: str) -> int | None:
        """The 30-second step the code belongs to (now ±1), or None."""
        code = re.sub(r"\s", "", code or "")
        if not secret or not re.fullmatch(r"\d{6}", code):
            return None
        totp = pyotp.TOTP(secret)
        now_step = int(time.time() // 30)
        for step in (now_step, now_step - 1, now_step + 1):
            if secrets.compare_digest(totp.at(step * 30), code):
                return step
        return None

    def check_totp(self, code: str) -> bool:
        """Accept the current code (±30 s) once; a replayed code is refused."""
        step = self.matching_step(self.secret, code)
        if step is None or step <= self.last_step:
            return False
        self.last_step = step
        self.save()
        return True

    def use_recovery(self, code: str) -> bool:
        """Consume a recovery code. True if it matched an unused one."""
        if not looks_like_recovery(code):
            return False
        norm = _normalise(code)
        for h in list(self.recovery):
            try:
                if _ph.verify(h, norm):
                    self.recovery.remove(h)
                    self.save()
                    return True
            except (VerificationError, InvalidHashError):
                continue
        return False

    # ------------------------------------------------------------ changes (the caller checks password + code)
    def enable(self, secret: str, confirmed_step: int) -> list[str]:
        self.totp = secret
        self.last_step = confirmed_step   # the code just used to confirm can't be reused to sign in
        return self.regenerate()

    def regenerate(self) -> list[str]:
        codes = new_recovery_codes()
        self.recovery = [_ph.hash(_normalise(c)) for c in codes]
        self.save()
        return codes

    def disable(self) -> None:
        self.totp = ""
        self.recovery = []
        self.last_step = 0
        self.save()
