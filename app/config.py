"""Settings (from environment) and lab config (from config.yaml with ${ENV} expansion).

Secrets never live in config.yaml or in git: config.yaml refers to them as ${VAR_NAME}
and the values come from the .env file on the host (see .env.example).
"""
from __future__ import annotations

import os
import re
from dataclasses import dataclass, field
from pathlib import Path
from typing import Any

import yaml

_ENV_RE = re.compile(r"\$\{([A-Z0-9_]+)\}")


def _env_bool(name: str, default: bool) -> bool:
    val = os.environ.get(name)
    if val is None:
        return default
    return val.strip().lower() in {"1", "true", "yes", "on"}


@dataclass
class Settings:
    username: str = field(default_factory=lambda: os.environ.get("DASH_USERNAME", "").strip())
    password_hash: str = field(default_factory=lambda: os.environ.get("DASH_PASSWORD_HASH", "").strip())
    display_name: str = field(default_factory=lambda: os.environ.get("DASH_DISPLAY_NAME", "").strip().strip('"'))
    totp_secret: str = field(default_factory=lambda: os.environ.get("DASH_TOTP_SECRET", "").strip())
    session_hours: float = field(default_factory=lambda: float(os.environ.get("DASH_SESSION_HOURS", "12")))
    # Sign out after this many minutes without mouse/keyboard/touch activity (0 = off).
    idle_minutes: float = field(default_factory=lambda: max(0.0, float(os.environ.get("DASH_IDLE_MINUTES", "15"))))
    # Idle limit for Labsight installed as an app (home screen). Can only be shorter than DASH_IDLE_MINUTES.
    app_idle_minutes: float = field(
        default_factory=lambda: max(0.0, float(os.environ.get("DASH_APP_IDLE_MINUTES", "15"))))
    cookie_secure: bool = field(default_factory=lambda: _env_bool("DASH_COOKIE_SECURE", True))
    # Local host name (e.g. labsight.home.arpa). Needed for passkeys, which can't use an IP address.
    host_name: str = field(default_factory=lambda: os.environ.get("DASH_NAME", "").strip().lower())
    demo: bool = field(default_factory=lambda: _env_bool("DASH_DEMO", False))
    config_path: Path = field(default_factory=lambda: Path(os.environ.get("DASH_CONFIG", "/config/config.yaml")))
    notes_dir: Path = field(default_factory=lambda: Path(os.environ.get("DASH_NOTES_DIR", "/notes")))

    def validate(self) -> list[str]:
        problems = []
        if not self.username:
            problems.append("DASH_USERNAME is not set")
        if not self.password_hash.startswith("$argon2"):
            problems.append("DASH_PASSWORD_HASH is missing or not an argon2 hash (run: hash-password)")
        return problems


def _expand(value: Any) -> Any:
    if isinstance(value, str):
        return _ENV_RE.sub(lambda m: os.environ.get(m.group(1), ""), value)
    if isinstance(value, list):
        return [_expand(v) for v in value]
    if isinstance(value, dict):
        return {k: _expand(v) for k, v in value.items()}
    return value


def load_lab_config(path: Path) -> dict[str, Any]:
    if not path.exists():
        return {}
    with path.open("r", encoding="utf-8") as fh:
        raw = yaml.safe_load(fh) or {}
    if not isinstance(raw, dict):
        raise ValueError(f"{path} must contain a YAML mapping")
    return _expand(raw)


settings = Settings()
