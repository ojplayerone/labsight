"""Alert state (acknowledge / silence) and notifications (ntfy).

Each alert has a stable id (source + key), so an alert whose text changes ("12 h old" -> "13 h old")
is still the same alert. State lives in DATA_DIR/alerts.json:

- acks:   acknowledged until the alert changes. A different level or the alert going away clears it.
- mutes:  silenced for N hours, whatever happens to the alert in that time.
- active: what notifications have seen, so a restart does not send everything again.

Notifications (config.yaml `notify:`) are sent by a background loop:
- once an alert has lasted `delay_seconds` (default 120), so a single failed poll is not a message;
- again only if it gets worse (warning -> critical);
- a "resolved" message when an alert that was sent goes away;
- never for acknowledged or silenced alerts, nor below `min_level` (default warning);
- Protect alerts only with `include_security: true` (the message leaves your network);
- more than `max_per_cycle` (default 5) at once are sent as one summary message.
Messages carry the alert text only: no URLs of internal services unless you set `link`.
"""
from __future__ import annotations

import hashlib
import json
import logging
import time
from pathlib import Path
from typing import Any

import httpx

log = logging.getLogger("labsight")

RANK = {"info": 0, "warning": 1, "critical": 2}
SECURITY_SOURCES = {"protect"}
MAX_MUTE_HOURS = 720


def alert_id(source: str, key: str) -> str:
    return hashlib.sha256(f"{source}\x00{key}".encode()).hexdigest()[:12]


class AlertState:
    def __init__(self, path: Path) -> None:
        self.path = path
        self.acks: dict[str, dict] = {}
        self.mutes: dict[str, dict] = {}
        self.active: dict[str, dict] = {}
        self.fresh = True          # no saved state yet
        self.saved = True
        self._load()

    # ------------------------------------------------------------ persistence
    def _load(self) -> None:
        try:
            raw = json.loads(self.path.read_text(encoding="utf-8"))
        except (OSError, ValueError):
            return
        if isinstance(raw, dict):
            self.fresh = False
            for name in ("acks", "mutes", "active"):
                val = raw.get(name)
                if isinstance(val, dict):
                    setattr(self, name, {str(k): v for k, v in val.items() if isinstance(v, dict)})

    def save(self) -> None:
        try:
            self.path.parent.mkdir(parents=True, exist_ok=True)
            tmp = self.path.with_suffix(".tmp")
            tmp.write_text(json.dumps({"acks": self.acks, "mutes": self.mutes, "active": self.active}, indent=1),
                           encoding="utf-8")
            tmp.replace(self.path)
            self.saved = True
        except OSError:
            if self.saved:
                log.warning("alerts: cannot write %s, acknowledgements last until restart", self.path)
            self.saved = False

    # ------------------------------------------------------------ user actions
    def ack(self, aid: str, level: str) -> None:
        self.acks[aid] = {"level": level, "at": time.time()}
        self.save()

    def mute(self, aid: str, hours: float, text: str = "") -> float:
        until = time.time() + max(0.25, min(float(hours), MAX_MUTE_HOURS)) * 3600
        self.mutes[aid] = {"until": until, "text": text[:200]}
        self.save()
        return until

    def clear(self, aid: str) -> None:
        changed = self.acks.pop(aid, None) is not None
        changed = self.mutes.pop(aid, None) is not None or changed
        if changed:
            self.save()

    # ------------------------------------------------------------ queries
    def _expire_mutes(self, now: float) -> bool:
        gone = [k for k, m in self.mutes.items() if float(m.get("until", 0)) <= now]
        for k in gone:
            self.mutes.pop(k, None)
        return bool(gone)

    def split(self, alerts: list[dict], ready: bool) -> tuple[list[dict], list[dict]]:
        """Return (open, silenced). Acks for alerts that changed or went away are dropped
        (only when every source has answered, so a slow start does not wipe them)."""
        now = time.time()
        changed = self._expire_mutes(now)
        current = {a["id"]: a for a in alerts}
        if ready:
            for aid in [k for k, ack in self.acks.items()
                        if k not in current or ack.get("level") != current[k]["level"]]:
                self.acks.pop(aid, None)
                changed = True
        if changed:
            self.save()
        open_, silenced = [], []
        for a in alerts:
            ack = self.acks.get(a["id"])
            mute = self.mutes.get(a["id"])
            if mute:
                silenced.append({**a, "muted_until": mute["until"]})
            elif ack and ack.get("level") == a["level"]:
                silenced.append({**a, "acked_at": ack["at"]})
            else:
                open_.append(a)
        return open_, silenced

    def silenced(self, aid: str, level: str) -> bool:
        if aid in self.mutes and float(self.mutes[aid].get("until", 0)) > time.time():
            return True
        ack = self.acks.get(aid)
        return bool(ack and ack.get("level") == level)

    # ------------------------------------------------------------ notification events
    def evaluate(self, alerts: list[dict], *, min_level: str = "warning", delay: float = 120,
                 include_security: bool = False, resolved: bool = True) -> list[dict]:
        """Compare with the last run and return the messages to send:
        {"kind": "new" | "worse" | "resolved", "level", "source", "text"}."""
        now = time.time()
        floor = RANK.get(min_level, 1)
        events: list[dict] = []
        seen: set[str] = set()
        for a in alerts:
            if RANK.get(a["level"], 0) < floor or (a["source"] in SECURITY_SOURCES and not include_security):
                continue
            aid = a["id"]
            seen.add(aid)
            st = self.active.get(aid)
            if st is None:
                # First run ever: treat what is already wrong as new (sent as one summary).
                st = self.active[aid] = {"first": now - (delay if self.fresh else 0), "sent": None}
            st.update(level=a["level"], source=a["source"], text=a["text"])
            sent = st.get("sent")
            if sent and RANK[a["level"]] < RANK.get(sent, 0):
                st["sent"] = a["level"]           # got better but not gone: no message
                continue
            due = now - float(st.get("first", now)) >= delay
            worse = sent is None or RANK[a["level"]] > RANK.get(sent, 0)
            if due and worse and not self.silenced(aid, a["level"]):
                events.append({"kind": "new" if sent is None else "worse", "level": a["level"],
                               "source": a["source"], "text": a["text"]})
                st["sent"] = a["level"]
        for aid in [k for k in self.active if k not in seen]:
            st = self.active.pop(aid)
            muted = aid in self.mutes and float(self.mutes[aid].get("until", 0)) > now
            if resolved and st.get("sent") and not muted:
                events.append({"kind": "resolved", "level": st.get("level", "warning"),
                               "source": st.get("source", ""), "text": st.get("text", "")})
        self.fresh = False
        self.save()
        return events


# ---------------------------------------------------------------- ntfy
PRIORITY = {"critical": 5, "warning": 4, "info": 3}
TAGS = {"critical": ["rotating_light"], "warning": ["warning"], "info": ["information_source"]}


def _clean(text: str, limit: int) -> str:
    return " ".join(str(text).split())[:limit]


def build_messages(events: list[dict], site: str, max_per_cycle: int = 5) -> list[dict]:
    """Turn events into ntfy message bodies (without topic)."""
    if not events:
        return []
    if len(events) > max_per_cycle:
        worst = max(events, key=lambda e: RANK.get(e["level"], 0) if e["kind"] != "resolved" else -1)
        new = [e for e in events if e["kind"] != "resolved"]
        gone = [e for e in events if e["kind"] == "resolved"]
        lines = [f"{'✅' if e['kind'] == 'resolved' else '•'} {_clean(e['text'], 120)}" for e in events[:15]]
        if len(events) > 15:
            lines.append(f"… and {len(events) - 15} more")
        title = f"{site}: {len(new)} new alert{'s' if len(new) != 1 else ''}"
        title += f", {len(gone)} resolved" if gone else ""
        level = worst["level"] if new else "info"
        return [{"title": title, "message": "\n".join(lines), "priority": PRIORITY[level] if new else 2,
                 "tags": TAGS.get(level, []) if new else ["white_check_mark"]}]
    out = []
    for e in events:
        src = _clean(e["source"], 30)
        if e["kind"] == "resolved":
            out.append({"title": f"{site}: resolved ({src})", "message": _clean(e["text"], 400),
                        "priority": 2, "tags": ["white_check_mark"]})
        else:
            label = "CRITICAL" if e["level"] == "critical" else "Warning"
            more = " (got worse)" if e["kind"] == "worse" else ""
            out.append({"title": f"{site}: {label}{more} ({src})", "message": _clean(e["text"], 400),
                        "priority": PRIORITY.get(e["level"], 3), "tags": TAGS.get(e["level"], [])})
    return out


class Ntfy:
    def __init__(self, cfg: dict) -> None:
        self.url = str(cfg.get("url") or "https://ntfy.sh").rstrip("/")
        self.topic = str(cfg.get("topic") or "").strip()
        self.token = str(cfg.get("token") or "").strip()
        self.verify: bool | str = cfg.get("verify_tls", True)
        self.click = str(cfg.get("link") or "").strip()

    def problems(self) -> list[str]:
        p = []
        if not self.topic or "/" in self.topic or len(self.topic) > 64:
            p.append("notify.ntfy.topic is missing or invalid")
        if not self.url.startswith(("https://", "http://")):
            p.append("notify.ntfy.url must start with https://")
        return p

    async def send(self, messages: list[dict]) -> None:
        headers = {"Authorization": f"Bearer {self.token}"} if self.token else {}
        async with httpx.AsyncClient(timeout=httpx.Timeout(10.0, connect=5.0), verify=self.verify,
                                     follow_redirects=False, headers=headers) as c:
            for m in messages:
                body: dict[str, Any] = {"topic": self.topic, **m}
                if self.click:
                    body["click"] = self.click
                try:
                    r = await c.post(self.url, json=body)
                except httpx.HTTPError as exc:
                    raise RuntimeError(f"ntfy unreachable ({type(exc).__name__})") from None
                if r.status_code in (401, 403):
                    raise RuntimeError(f"ntfy refused the message (HTTP {r.status_code}): "
                                       "check the token and topic access")
                if r.status_code >= 300:
                    raise RuntimeError(f"ntfy answered HTTP {r.status_code}")


class Notifier:
    """Settings from config.yaml `notify:` plus the channel. None of it is shown in the UI except
    the channel name, the topic's first characters, and the last result."""

    def __init__(self, cfg: dict, site: str) -> None:
        self.site = site
        self.min_level = cfg.get("min_level", "warning") if cfg.get("min_level") in RANK else "warning"
        self.delay = max(0.0, float(cfg.get("delay_seconds", 120)))
        self.include_security = bool(cfg.get("include_security", False))
        self.resolved = bool(cfg.get("resolved", True))
        self.max_per_cycle = max(1, int(cfg.get("max_per_cycle", 5)))
        self.updates = bool(cfg.get("updates", False))
        self.channel = Ntfy(cfg["ntfy"]) if isinstance(cfg.get("ntfy"), dict) else None
        self.last_ok: float | None = None
        self.last_error: str | None = None
        self.sent = 0

    def problems(self) -> list[str]:
        if not self.channel:
            return ["notify: has no channel (add notify.ntfy)"]
        return self.channel.problems()

    def info(self) -> dict:
        t = self.channel.topic if self.channel else ""
        return {"enabled": True, "channel": "ntfy", "topic": (t[:4] + "…") if t else "",
                "min_level": self.min_level, "delay_seconds": self.delay, "include_security": self.include_security,
                "updates": self.updates,
                "last_ok": self.last_ok, "last_error": self.last_error, "sent": self.sent}

    async def deliver(self, events: list[dict]) -> None:
        messages = build_messages(events, self.site, self.max_per_cycle)
        if not messages or not self.channel:
            return
        try:
            await self.channel.send(messages)
        except RuntimeError as exc:
            self.last_error = str(exc)
            log.warning("notify: %s", exc)
            return
        self.last_ok, self.last_error = time.time(), None
        self.sent += len(messages)

    async def send_raw(self, message: dict) -> None:
        """One ready-made message (update notices). Failures are recorded, never raised."""
        if not self.channel:
            return
        try:
            await self.channel.send([message])
        except RuntimeError as exc:
            self.last_error = str(exc)
            log.warning("notify: %s", exc)
            return
        self.last_ok, self.last_error = time.time(), None
        self.sent += 1

    async def test(self) -> None:
        if not self.channel:
            raise RuntimeError("no channel configured")
        await self.channel.send([{"title": f"{self.site}: test notification",
                                  "message": "Labsight can reach you. Alerts will arrive here.",
                                  "priority": 3, "tags": ["white_check_mark"]}])
        self.last_ok, self.last_error = time.time(), None
