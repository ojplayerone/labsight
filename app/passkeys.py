"""Passkey sign-in (WebAuthn): Face ID, Touch ID, Windows Hello, 1Password, a security key.

A passkey signs in on its own: it is something you have (the device) and something you are or
know (the biometric or device PIN, required here as "user verification"), and it can't be
phished because the browser only offers it to the right site. Password + authenticator code
+ recovery codes stay as the fallback.

Passkeys are tied to a host name, never to an IP address, so they need DASH_NAME
(e.g. labsight.home.arpa, the same name Caddy serves). Without it they are off.

Stored in DATA_DIR/passkeys.json (mode 600): the public key, signature counter, name and dates
of each passkey. Public keys aren't secret; nothing in the file can sign in by itself.
"""
from __future__ import annotations

import base64
import json
import logging
import os
import secrets
import time
from pathlib import Path

from webauthn import (
    generate_authentication_options,
    generate_registration_options,
    options_to_json,
    verify_authentication_response,
    verify_registration_response,
)
from webauthn.helpers.exceptions import InvalidAuthenticationResponse, InvalidRegistrationResponse
from webauthn.helpers.structs import (
    AuthenticatorSelectionCriteria,
    AuthenticatorTransport,
    PublicKeyCredentialDescriptor,
    ResidentKeyRequirement,
    UserVerificationRequirement,
)

log = logging.getLogger("labsight")

MAX_KEYS = 20
CHALLENGE_SECONDS = 300
_NAME_MAX = 40


def b64u(data: bytes) -> str:
    return base64.urlsafe_b64encode(data).rstrip(b"=").decode()


def unb64u(text: str) -> bytes:
    return base64.urlsafe_b64decode(text + "=" * (-len(text) % 4))


def _transports(raw: object) -> list[AuthenticatorTransport]:
    out = []
    for t in raw if isinstance(raw, list) else []:
        try:
            out.append(AuthenticatorTransport(t))
        except ValueError:
            continue
    return out


class Passkeys:
    def __init__(self, path: Path, host: str, username: str, ports: tuple[int, ...] = (443, 8443)) -> None:
        self.path = path
        self.rp_id = host.strip().lower().rstrip(".")
        self.username = username or "owner"
        self.origins = [f"https://{self.rp_id}"] + [f"https://{self.rp_id}:{p}" for p in ports if p != 443]
        self.user_id = b""
        self.keys: list[dict] = []
        self.saved = True
        self._reg: dict[str, tuple[bytes, float]] = {}    # session token -> challenge
        self._login: dict[str, tuple[bytes, float]] = {}  # request id -> challenge
        self._load()

    # ------------------------------------------------------------ persistence
    @property
    def available(self) -> bool:
        """A host name is set (passkeys can't use an IP address)."""
        return bool(self.rp_id) and not self.rp_id.replace(".", "").isdigit() and ":" not in self.rp_id

    @property
    def enabled(self) -> bool:
        return self.available and bool(self.keys)

    def _load(self) -> None:
        try:
            raw = json.loads(self.path.read_text(encoding="utf-8"))
        except (OSError, ValueError):
            raw = {}
        if not isinstance(raw, dict):
            raw = {}
        uid = raw.get("user_id")
        self.user_id = unb64u(uid) if isinstance(uid, str) and uid else secrets.token_bytes(32)
        self.keys = [k for k in raw.get("keys", []) if isinstance(k, dict) and isinstance(k.get("id"), str)
                     and isinstance(k.get("public_key"), str)]

    def save(self) -> bool:
        try:
            self.path.parent.mkdir(parents=True, exist_ok=True)
            tmp = self.path.with_suffix(".tmp")
            fd = os.open(tmp, os.O_WRONLY | os.O_CREAT | os.O_TRUNC, 0o600)
            with os.fdopen(fd, "w", encoding="utf-8") as fh:
                json.dump({"user_id": b64u(self.user_id), "keys": self.keys}, fh)
            tmp.replace(self.path)
            self.saved = True
        except OSError as exc:
            log.warning("passkeys: cannot write %s (%s); changes last until restart", self.path, exc)
            self.saved = False
        return self.saved

    def status(self) -> dict:
        return {
            "available": self.available, "rp_id": self.rp_id or None, "saved": self.saved,
            "keys": [{"id": k["id"], "name": k.get("name") or "Passkey", "created": k.get("created"),
                      "last_used": k.get("last_used"), "synced": bool(k.get("backed_up"))} for k in self.keys],
        }

    @staticmethod
    def _prune(pending: dict[str, tuple[bytes, float]]) -> None:
        now = time.time()
        for k in [k for k, (_, until) in pending.items() if until < now]:
            pending.pop(k, None)
        while len(pending) > 50:                          # bounded: oldest first
            pending.pop(next(iter(pending)))

    # ------------------------------------------------------------ registration (signed in + re-authenticated)
    def registration_options(self, session: str) -> dict:
        if not self.available:
            raise ValueError("Set DASH_NAME (e.g. labsight.home.arpa) to use passkeys.")
        if len(self.keys) >= MAX_KEYS:
            raise ValueError(f"You already have {MAX_KEYS} passkeys. Remove one first.")
        opts = generate_registration_options(
            rp_id=self.rp_id, rp_name="Labsight", user_name=self.username, user_id=self.user_id,
            user_display_name=self.username,
            authenticator_selection=AuthenticatorSelectionCriteria(
                resident_key=ResidentKeyRequirement.REQUIRED,
                user_verification=UserVerificationRequirement.REQUIRED),
            exclude_credentials=[
                PublicKeyCredentialDescriptor(id=unb64u(k["id"]), transports=_transports(k.get("transports")))
                for k in self.keys],
        )
        self._prune(self._reg)
        self._reg[session] = (opts.challenge, time.time() + CHALLENGE_SECONDS)
        return json.loads(options_to_json(opts))

    def register(self, session: str, credential: dict, name: str) -> dict:
        challenge, until = self._reg.pop(session, (b"", 0.0))
        if not challenge or until < time.time():
            raise ValueError("Setup timed out. Start again.")
        try:
            v = verify_registration_response(credential=credential, expected_challenge=challenge,
                                             expected_rp_id=self.rp_id, expected_origin=self.origins,
                                             require_user_verification=True)
        except (InvalidRegistrationResponse, ValueError, KeyError, TypeError) as exc:
            log.warning("passkey registration refused: %s", exc)
            raise ValueError("The passkey couldn't be verified. Try again.") from None
        cid = b64u(v.credential_id)
        if any(k["id"] == cid for k in self.keys):
            raise ValueError("That passkey is already registered.")
        transports = (credential.get("response") or {}).get("transports") or []
        key = {"id": cid, "public_key": b64u(v.credential_public_key), "sign_count": v.sign_count,
               "name": (" ".join(str(name).split())[:_NAME_MAX] or "Passkey"), "created": int(time.time()),
               "last_used": None, "backed_up": bool(v.credential_backed_up),
               "transports": [t for t in transports if isinstance(t, str)][:6]}
        self.keys.append(key)
        self.save()
        return key

    def remove(self, cid: str) -> bool:
        before = len(self.keys)
        self.keys = [k for k in self.keys if k["id"] != cid]
        if len(self.keys) != before:
            self.save()
            return True
        return False

    # ------------------------------------------------------------ sign-in (public)
    def login_options(self) -> tuple[str, dict]:
        if not self.enabled:
            raise ValueError("No passkeys are set up.")
        # No allow-list: discoverable credentials, so the device offers the right passkey itself.
        opts = generate_authentication_options(rp_id=self.rp_id, user_verification=UserVerificationRequirement.REQUIRED)
        self._prune(self._login)
        rid = secrets.token_urlsafe(16)
        self._login[rid] = (opts.challenge, time.time() + CHALLENGE_SECONDS)
        return rid, json.loads(options_to_json(opts))

    def login(self, rid: str, credential: dict) -> dict | None:
        """The passkey that signed in, or None. A challenge works once."""
        challenge, until = self._login.pop(rid, (b"", 0.0))
        if not challenge or until < time.time() or not isinstance(credential, dict):
            return None
        key = next((k for k in self.keys if k["id"] == credential.get("id")), None)
        if not key:
            return None
        handle = (credential.get("response") or {}).get("userHandle")
        if handle and handle != b64u(self.user_id):
            return None
        try:
            v = verify_authentication_response(credential=credential, expected_challenge=challenge,
                                               expected_rp_id=self.rp_id, expected_origin=self.origins,
                                               credential_public_key=unb64u(key["public_key"]),
                                               credential_current_sign_count=int(key.get("sign_count") or 0),
                                               require_user_verification=True)
        except (InvalidAuthenticationResponse, ValueError, KeyError, TypeError) as exc:
            log.warning("passkey sign-in refused: %s", exc)
            return None
        key["sign_count"] = v.new_sign_count
        key["last_used"] = int(time.time())
        key["backed_up"] = bool(v.credential_backed_up)
        self.save()
        return key
