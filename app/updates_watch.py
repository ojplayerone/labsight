"""Update notifications: one ntfy message when new updates appear on the Updates page.

Each update gets a key (source + name + the version or package list it offers). Keys already
seen are kept in DATA_DIR/updates-seen.json, so a restart doesn't repeat them. On the very first
run everything that's already pending is recorded silently. A key that hasn't been seen for
7 days is forgotten, so an update that comes back later is announced again, but a source that
drops out for a few minutes (a node reboot, an API timeout) doesn't cause a repeat.

Turned on with `notify.updates: true` in config.yaml.
"""
from __future__ import annotations

import hashlib
import json
import logging
import os
import time
from pathlib import Path

log = logging.getLogger("labsight")

FORGET_SECONDS = 7 * 86400
MAX_LINES = 12
LABELS = {"proxmox": "Proxmox", "pbs": "PBS", "unifi": "UniFi", "portainer": "Portainer", "docker": "Docker",
          "homeassistant": "Home Assistant", "github": "GitHub"}


def update_key(u: dict) -> str:
    """What makes an update "the same": for package lists, the exact set of package versions."""
    items = u.get("items") or []
    if items:
        pk = sorted(f"{i.get('name')}={i.get('latest') or ''}" for i in items if isinstance(i, dict))
        detail = hashlib.sha256("\n".join(pk).encode()).hexdigest()[:12]
    else:
        detail = str(u.get("latest") or u.get("detail") or "")
    return f"{u.get('source')}|{u.get('name')}|{detail}"


def describe(u: dict) -> str:
    src = LABELS.get(str(u.get("source")), str(u.get("source")))
    name = " ".join(str(u.get("name") or "").split())[:60]
    bits = []
    if u.get("current") and u.get("latest"):
        bits.append(f"{u['current']} → {u['latest']}")
    elif u.get("latest"):
        bits.append(f"→ {u['latest']}")
    if u.get("detail"):
        bits.append(" ".join(str(u["detail"]).split())[:80])
    return f"• {src}: {name}" + (f" ({', '.join(bits)})" if bits else "")


class UpdateWatch:
    def __init__(self, path: Path) -> None:
        self.path = path
        self.seen: dict[str, float] = {}
        self.fresh = True          # no file yet: the first check only records
        self._load()

    def _load(self) -> None:
        try:
            raw = json.loads(self.path.read_text(encoding="utf-8"))
        except (OSError, ValueError):
            return
        if isinstance(raw, dict) and isinstance(raw.get("seen"), dict):
            self.seen = {str(k): float(v) for k, v in raw["seen"].items() if isinstance(v, (int, float))}
            self.fresh = False

    def save(self) -> None:
        try:
            self.path.parent.mkdir(parents=True, exist_ok=True)
            tmp = self.path.with_suffix(".tmp")
            fd = os.open(tmp, os.O_WRONLY | os.O_CREAT | os.O_TRUNC, 0o600)
            with os.fdopen(fd, "w", encoding="utf-8") as fh:
                json.dump({"seen": self.seen}, fh)
            tmp.replace(self.path)
        except OSError as exc:
            log.warning("updates: cannot write %s (%s)", self.path, exc)

    def check(self, updates: list[dict], now: float | None = None) -> list[dict]:
        """Updates not seen before (empty on the first run). Records everything as seen."""
        now = time.time() if now is None else now
        new = []
        for u in updates:
            k = update_key(u)
            if k not in self.seen and not self.fresh:
                new.append(u)
            self.seen[k] = now
        for k in [k for k, t in self.seen.items() if now - t > FORGET_SECONDS]:
            self.seen.pop(k, None)
        if new or self.fresh or updates:
            self.save()
        self.fresh = False
        return new


def build_message(new: list[dict], site: str, total: int) -> dict | None:
    if not new:
        return None
    lines = [describe(u) for u in new[:MAX_LINES]]
    if len(new) > MAX_LINES:
        lines.append(f"… and {len(new) - MAX_LINES} more")
    lines.append(f"\n{total} update{'s' if total != 1 else ''} pending in total (Labsight → Updates).")
    n = len(new)
    return {"title": f"{site}: {n} new update{'s' if n != 1 else ''}", "message": "\n".join(lines),
            "priority": 3, "tags": ["package"]}
