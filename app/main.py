from __future__ import annotations

import asyncio
import contextlib
import datetime as dt
import hmac
import ipaddress
import json
import logging
import os
import re
import sys
import time
from collections.abc import Awaitable, Callable
from pathlib import Path
from typing import Any, Literal

from fastapi import FastAPI, HTTPException, Request, Response
from fastapi.responses import FileResponse, JSONResponse, RedirectResponse
from fastapi.staticfiles import StaticFiles
from markdown_it import MarkdownIt
from pydantic import BaseModel

from . import (
    alerting,
    auth,
    demo,
    history,
    reminders,
    summary,
    topology,
    topology_api,
    topology_layers,
    topology_power,
    updates_watch,
)
from .config import load_lab_config, settings
from .connectors import (
    github,
    homeassistant,
    mcp,
    nut,
    pbs,
    portainer,
    protect,
    proxmox,
    services,
    unas,
    unifi,
    websites,
)
from .connectors.base import ConnectorError
from .passkeys import Passkeys
from .redact import redact
from .second_factor import SecondFactor, qr_svg

log = logging.getLogger("labsight")
logging.basicConfig(level=logging.INFO, format="%(asctime)s %(levelname)s %(message)s")

STATIC = Path(__file__).parent / "static"
VERSION = "2.1.2"

problems = settings.validate()
if problems:
    for p in problems:
        log.error("config: %s", p)
    sys.exit("Refusing to start without a configured login. See README > Install.")

lab = load_lab_config(settings.config_path)
REFRESH = max(10, int(lab.get("refresh_seconds", 30)))

@contextlib.asynccontextmanager
async def _lifespan(_app: FastAPI):
    tasks = [asyncio.create_task(_notify_loop())] if notifier else []
    if history_store:
        tasks.append(asyncio.create_task(_history_loop()))
    yield
    for task in tasks:
        task.cancel()
    for task in tasks:   # let them finish, so nothing (like the refresh lock) is left held
        with contextlib.suppress(BaseException):
            await task


app = FastAPI(title="Labsight", docs_url=None, redoc_url=None, openapi_url=None, lifespan=_lifespan)


# ---------------------------------------------------------------- security headers
PUSH_PATH = "/api/push/homeassistant"
API_PATH = "/api/v1/summary"   # read-only machine API, own bearer token (see app/summary.py)
API_PATHS = (API_PATH, "/api/v1/task-log", "/api/v1/network-events", "/api/v1/topology",
             "/api/v1/history", "/api/v1/history/metrics", "/api/v1/events")   # all GET-only, same token

CSP = ("default-src 'self'; script-src 'self'; style-src 'self'; img-src 'self' data:; "
       "connect-src 'self'; font-src 'self'; object-src 'none'; base-uri 'none'; "
       "form-action 'self'; frame-ancestors 'none'")


@app.middleware("http")
async def headers_and_auth(request: Request, call_next: Callable[[Request], Awaitable[Response]]) -> Response:
    path = request.url.path
    push = path == PUSH_PATH or path in API_PATHS  # authenticated by their own bearer secrets, not by a session
    public = push or path in ("/login", "/api/login", "/api/login-info", "/healthz", "/manifest.webmanifest",
                              "/api/passkey/login/start", "/api/passkey/login/finish") or path.startswith("/static/")
    if not public and not auth.get_session(request.cookies.get(auth.COOKIE_NAME)):
        if path.startswith("/api/"):
            resp: Response = JSONResponse({"detail": "not authenticated"}, status_code=401)
        else:
            resp = RedirectResponse("/login", status_code=303)
    elif (not push and request.method in ("POST", "PUT", "DELETE")
          and request.headers.get("x-requested-with") != "homelab-dashboard"):
        # Custom header = cross-site requests need a CORS preflight, which we never allow.
        resp = JSONResponse({"detail": "missing request header"}, status_code=403)
    else:
        resp = await call_next(request)
    resp.headers["Content-Security-Policy"] = CSP
    resp.headers["X-Content-Type-Options"] = "nosniff"
    resp.headers["Referrer-Policy"] = "no-referrer"
    resp.headers["X-Frame-Options"] = "DENY"
    resp.headers["Permissions-Policy"] = "camera=(), microphone=(), geolocation=(), interest-cohort=()"
    resp.headers["Cross-Origin-Opener-Policy"] = "same-origin"
    if (path.startswith("/api/") or path in ("/", "/login")) and "cache-control" not in resp.headers:
        resp.headers["Cache-Control"] = "no-store"
    return resp


# ---------------------------------------------------------------- auth endpoints
class LoginBody(BaseModel):
    username: str
    password: str
    otp: str = ""
    app: bool = False      # the page runs as an installed app (shorter idle limit)


def _client_ip(request: Request) -> str:
    return request.client.host if request.client else "unknown"


@app.post("/api/login")
async def login(body: LoginBody, request: Request) -> Response:
    ip = _client_ip(request)
    wait = auth.is_locked(ip)
    if wait:
        return JSONResponse({"detail": f"Too many attempts. Try again in {wait // 60 + 1} min."}, status_code=429)
    ok, used_recovery = await asyncio.to_thread(
        auth.check_credentials, body.username[:128], body.password[:1024], body.otp[:32], ip)
    if not ok:
        log.warning("failed login from %s", ip)
        await asyncio.sleep(0.6)
        return JSONResponse({"detail": "Invalid credentials."}, status_code=401)
    log.info("login from %s%s", ip, " (app)" if body.app else "")
    resp = _signed_in(body.app)
    if used_recovery:
        left = len(auth.factor.recovery)
        log.warning("login from %s used a recovery code (%d left)", ip, left)
        asyncio.create_task(_security_notice(
            "Recovery code used to sign in",
            f"Someone signed in to Labsight with a recovery code from {ip}. {left} recovery codes left. "
            "If this wasn't you, change the password and make new codes now."))
    return resp


def _signed_in(app: bool = False) -> JSONResponse:
    token = auth.create_session(settings.username, app=app)
    resp = JSONResponse({"ok": True})
    resp.set_cookie(auth.COOKIE_NAME, token, max_age=int(settings.session_hours * 3600), httponly=True,
                    secure=settings.cookie_secure, samesite="strict", path="/")
    return resp


@app.post("/api/logout")
async def logout(request: Request) -> Response:
    auth.destroy_session(request.cookies.get(auth.COOKIE_NAME))
    resp = JSONResponse({"ok": True})
    resp.delete_cookie(auth.COOKIE_NAME, path="/")
    return resp


@app.get("/api/session")
async def session_status(request: Request) -> dict:
    """Idle/expiry status. Reading it does not count as activity."""
    sess = auth.get_session(request.cookies.get(auth.COOKIE_NAME))
    return auth.session_info(sess) if sess else {}


@app.post("/api/activity")
async def session_activity(request: Request) -> dict:
    """Called by the page (throttled) when the user moves, clicks, types or scrolls."""
    sess = auth.touch(request.cookies.get(auth.COOKIE_NAME))
    return auth.session_info(sess) if sess else {}


@app.get("/api/login-info")
async def login_info() -> dict:
    return {"otp": auth.factor.enabled, "site": lab.get("site_name") or "Home Lab", "demo": settings.demo,
            "logo": _profile.get("logo") or DEFAULT_LOGO, "version": VERSION,
            "passkey": passkeys.rp_id if passkeys.enabled else None}


# ---------------------------------------------------------------- data hub
SourceFn = Callable[[], Awaitable[dict]]


def _snap_max_days() -> float | None:
    """proxmox.snapshot_max_age_days: alert on older snapshots (default 14); false turns the snapshot list off."""
    raw = (lab.get("proxmox") or {}).get("snapshot_max_age_days", 14)
    return None if raw is False else float(raw or 0)


# Resource thresholds: alert only when a limit is exceeded for at least `for_minutes` (spikes from backups,
# reboots or a transcode don't page you). VM memory is off by default: VMs count page cache as "used",
# so Immich or PBS sit at 90%+ all day. Containers (LXC) report real usage.
THRESHOLD_DEFAULTS = {
    "node": {"cpu": 90, "memory": 90, "for_minutes": 10},
    "vm": {"cpu": 95, "memory": None, "for_minutes": 15},
    "ct": {"cpu": 95, "memory": 95, "for_minutes": 15},
    "storage": 85,
}


def _limits(kind: str, *names: object) -> dict:
    """Defaults for node/vm/ct, then thresholds.<kind>, then thresholds.overrides.<node name | guest name | VMID>."""
    cfg = lab.get("thresholds") or {}
    out = {**THRESHOLD_DEFAULTS[kind], **(cfg.get(kind) or {})}
    for n in names:
        o = (cfg.get("overrides") or {}).get(str(n))
        if isinstance(o, dict):
            out.update(o)
    return out


_breach_since: dict[str, float] = {}   # alert key -> when the limit was first exceeded


def _sustained(key: str, over: bool, minutes: float, now: float) -> float | None:
    """Minutes the limit has been exceeded once it has lasted `minutes`; None otherwise (and resets the clock)."""
    if not over:
        _breach_since.pop(key, None)
        return None
    since = _breach_since.setdefault(key, now)
    lasted = (now - since) / 60
    return lasted if lasted >= minutes else None


def _smart_cfg() -> dict:
    """proxmox.smart in config.yaml: false to turn disk health off, or a dict of thresholds."""
    raw = (lab.get("proxmox") or {}).get("smart", True)
    if raw is False:
        return {"enabled": False}
    return raw if isinstance(raw, dict) else {}


def _sources() -> dict[str, SourceFn]:
    s: dict[str, SourceFn] = {}
    if lab.get("proxmox"):
        s["proxmox"] = lambda: proxmox.fetch(lab["proxmox"])
        s["pve_updates"] = lambda: proxmox.fetch_updates(lab["proxmox"])
        if _snap_max_days() is not None:
            s["snapshots"] = lambda: proxmox.fetch_snapshots(lab["proxmox"])
        if _smart_cfg().get("enabled", True):
            s["disks"] = lambda: proxmox.fetch_disks(lab["proxmox"])
    if lab.get("pbs"):
        s["pbs"] = lambda: pbs.fetch(lab["pbs"])
    if lab.get("portainer"):
        s["portainer"] = lambda: portainer.fetch(lab["portainer"])
        s["portainer_updates"] = lambda: portainer.fetch_updates(lab["portainer"])
    if lab.get("homeassistant"):
        hcfg = lab["homeassistant"]
        if hcfg.get("push_token"):
            s["homeassistant"] = lambda: homeassistant.from_push(hcfg)
        else:
            s["homeassistant"] = lambda: homeassistant.fetch(hcfg)
    if lab.get("unifi"):
        s["unifi"] = lambda: unifi.fetch(lab["unifi"])
    if "protect" in lab and lab["protect"] is not False:
        # Protect uses the UniFi console + API key unless its own url/api_key are given.
        own = lab["protect"] if isinstance(lab["protect"], dict) else {}
        pcfg = {**(lab.get("unifi") or {}), **own}
        s["protect"] = lambda: protect.fetch(pcfg)
    if lab.get("github"):
        s["github"] = lambda: github.fetch(lab["github"])
    if lab.get("services"):
        s["services"] = lambda: services.fetch(lab["services"])
    if lab.get("websites"):
        s["websites"] = lambda: websites.fetch(lab["websites"], lab.get("github"))
    if lab.get("mcp"):
        s["mcp"] = lambda: mcp.fetch(lab["mcp"])
    if lab.get("unas"):
        s["unas"] = lambda: unas.fetch(lab["unas"])
    if lab.get("nut"):
        s["nut"] = lambda: nut.fetch(lab["nut"])
    return s


SOURCES: dict[str, SourceFn] = (
    {k: (lambda f=f: asyncio.to_thread(f)) for k, f in demo.SOURCES.items()} if settings.demo else _sources()
)
_cache: dict[str, dict[str, Any]] = {}
# Some sources change slowly or have rate limits, so they refresh less often.
TTL = {
    "pve_updates": 1800,        # Proxmox refreshes its package list once a day anyway
    "disks": max(300, int(_smart_cfg().get("refresh_seconds", 1800))),  # S.M.A.R.T. changes slowly
    "snapshots": 900,
    "unas": max(120, int((lab.get("unas") or {}).get("refresh_seconds", 600))),
    "portainer_updates": 3600,  # each check asks the image registries
    "github": max(60, int((lab.get("github") or {}).get("refresh_seconds", 300))),
    "websites": max(60, int((lab.get("websites") or {}).get("refresh_seconds", 300))),
    "unifi": max(REFRESH, int((lab.get("unifi") or {}).get("refresh_seconds", 60))),
    "protect": max(REFRESH, int((lab.get("protect") or {}).get("refresh_seconds", 60)
                                if isinstance(lab.get("protect"), dict) else 60)),
}
_locks: dict[int, asyncio.Lock] = {}


def _refresh_lock() -> asyncio.Lock:
    """One refresh at a time. A lock per event loop: tests start several; the app runs one."""
    loop = id(asyncio.get_running_loop())
    if loop not in _locks:
        _locks.clear()
        _locks[loop] = asyncio.Lock()
    return _locks[loop]


async def _run(name: str, fn: SourceFn) -> dict[str, Any]:
    started = time.time()
    try:
        data = await asyncio.wait_for(fn(), timeout=20)
        return {"ok": True, "error": None, "data": data, "fetched": started}
    except ConnectorError as exc:
        err = str(exc)
    except TimeoutError:
        err = "timed out"
    except Exception as exc:  # never leak details such as headers
        log.exception("source %s failed", name)
        err = f"unexpected {type(exc).__name__}"
    prev = _cache.get(name, {})
    return {"ok": False, "error": err, "data": prev.get("data"), "fetched": prev.get("fetched")}


async def _refresh(force: bool = False) -> None:
    async with _refresh_lock():
        now = time.time()
        off = _off_sources()
        for n in off:
            _cache.pop(n, None)  # turned off in the sidebar: no data, alerts or updates
        stale = {n: f for n, f in SOURCES.items()
                 if n not in off and (force or now - _cache.get(n, {}).get("checked", 0) > TTL.get(n, REFRESH) - 2)}
        if not stale:
            return
        results = await asyncio.gather(*(_run(n, f) for n, f in stale.items()))
        for n, r in zip(stale, results, strict=True):
            r["checked"] = now
            _cache[n] = r


def _resource_alerts(add: Callable[..., None], kind: str, label: str, key: str, x: dict, now: float,
                     *names: object) -> None:
    """CPU / memory over the configured limit for at least for_minutes (see THRESHOLD_DEFAULTS)."""
    lim = _limits(kind, *names)
    mins = float(lim.get("for_minutes") or 0)
    checks = (("cpu", "CPU", (x.get("cpu") or 0) * 100),
              ("memory", "memory", (x.get("mem") or 0) / x["maxmem"] * 100 if x.get("maxmem") else 0))
    for k, what, val in checks:
        limit = lim.get(k)
        over = limit is not None and limit is not False and val > float(limit)
        lasted = _sustained(f"{key}:{k}", over, mins, now)
        if lasted is not None:
            add("warning", "proxmox", f"{label} {what} above {float(limit):g}% for {int(lasted)} min (now {val:.0f}%)",
                f"{key}:{k}")


def _snapshot_alerts(add: Callable[..., None], now: float) -> None:
    max_days = _snap_max_days()
    data = (_cache.get("snapshots") or {}).get("data") or {}
    for sn in data.get("snapshots", []):
        if sn.get("error"):
            add("warning", "snapshots", f"Can't list snapshots of {sn.get('guest')}: {sn['error']}",
                f"err:{sn.get('vmid')}")
        elif max_days and sn.get("time") and now - sn["time"] > max_days * 86400:
            days = int((now - sn["time"]) / 86400)
            add("warning", "snapshots",
                f"Snapshot '{sn['name']}' of {sn.get('guest')} ({sn.get('vmid')}) is {days} days old",
                f"old:{sn.get('vmid')}:{sn['name']}")


# NUT status words that need a person. OB (on battery) and LB (low) are handled with the runtime below.
UPS_FLAGS = (("RB", "warning", "says its battery needs replacing"),
             ("OVER", "warning", "is overloaded: unplug something"),
             ("BYPASS", "warning", "is in bypass: what is plugged into it has no battery protection"),
             ("OFF", "critical", "has its output switched off"),
             ("FSD", "critical", "is being shut down (forced shutdown)"))


def _ups_alerts(add: Callable[..., None], u: dict, now: float) -> None:
    """A UPS (UniFi or NUT): on battery (critical when it is nearly empty), battery faults, overload, self-test."""
    name = u.get("name") or "UPS"
    flags = u.get("flags") or []                 # NUT's status words, e.g. ["OB", "LB"]
    if u.get("error"):
        add("warning", "ups", f"{name} can't be read: {u['error']}", f"error:{name}")
        return
    for flag, level, text in UPS_FLAGS:
        if flag in flags:
            add(level, "ups", f"{name} {text}", f"{flag}:{name}")
    left = u.get("runtime_s")
    mins = round(left / 60) if isinstance(left, (int, float)) else None
    pct = u.get("battery_pct")
    if u.get("on_battery"):
        floor = max(15, (u.get("shutdown_minutes") or 10) + 5)
        low = "LB" in flags or (mins is not None and mins <= floor) or (isinstance(pct, (int, float)) and pct <= 25)
        parts = [f"{pct:g}%" if isinstance(pct, (int, float)) else None,
                 f"about {mins} min left" if mins is not None else None]
        add("critical" if low else "warning", "ups",
            f"{name} is on battery (power cut?): {', '.join(p for p in parts if p) or 'runtime unknown'}",
            f"battery:{name}")
    if u.get("anomaly"):
        add("warning", "ups", f"{name} reports a battery fault (code {u['anomaly']}): check it in UniFi",
            f"anomaly:{name}")
    ready, total = u.get("batteries_ready"), u.get("batteries")
    if isinstance(ready, int) and isinstance(total, int) and ready < total:
        add("warning", "ups", f"{name}: {total - ready} of {total} battery packs not ready", f"ready:{name}")
    if isinstance(u.get("load_pct"), (int, float)) and u["load_pct"] >= 80:
        of = f"its {u['budget_w']:g} W budget" if u.get("budget_w") else "its capacity"
        add("warning", "ups", f"{name} load at {u['load_pct']:.0f}% of {of}",
            f"load:{name}")
    last, every = u.get("last_self_test"), u.get("self_test_interval_s")
    if last and every and now - last > every + 3 * 86400:
        add("info", "ups", f"{name}: last battery self-test was {int((now - last) / 86400)} days ago",
            f"selftest:{name}")


_unsafe_seen: dict[str, dict] = {}  # serial -> unsafe-shutdown counts at the last two disk checks


def _disk_alerts(add: Callable[..., None]) -> None:
    """S.M.A.R.T.: failing health, wear, spare, temperature, media/sector errors, new unsafe shutdowns."""
    cfg = _smart_cfg()
    wear_warn = int(cfg.get("wear_warn_pct", 80))
    temp_warn, temp_crit = int(cfg.get("temp_warn_c", 70)), int(cfg.get("temp_crit_c", 80))
    entry = _cache.get("disks") or {}
    for d in (entry.get("data") or {}).get("disks", []):
        if d.get("error"):
            add("warning", "disks", f"{d['node']}: can't read disks ({d['error']})", f"error:{d['node']}")
            continue
        # model + role, not /dev/nvmeXn1: NVMe device names can swap between reboots
        name = f"{d['node']} {d.get('model') or d.get('type')}" + (f" ({d['used_for']})" if d.get("used_for") else "")
        key = d.get("serial") or f"{d['node']}:{d['dev']}"
        if d.get("health") not in ("PASSED", "OK", "UNKNOWN"):
            add("critical", "disks", f"{name}: S.M.A.R.T. health {d['health']}", f"health:{key}")
        if d.get("critical_warning"):
            add("critical", "disks", f"{name}: NVMe critical warning 0x{d['critical_warning']:02x}", f"critwarn:{key}")
        if d.get("media_errors"):
            add("critical", "disks", f"{name}: {d['media_errors']} media/data integrity error(s)", f"media:{key}")
        for k, what in (("reallocated", "reallocated"), ("pending", "pending"), ("uncorrectable", "uncorrectable")):
            if d.get(k):
                add("warning", "disks", f"{name}: {d[k]} {what} sector(s)", f"{k}:{key}")
        used = d.get("used_pct")
        if used is None and isinstance(d.get("life_left_pct"), int):
            used = 100 - d["life_left_pct"]
        if isinstance(used, int) and used >= wear_warn:
            add("critical" if used >= 100 else "warning", "disks", f"{name}: {used}% of rated life used", f"wear:{key}")
        spare, thr = d.get("spare_pct"), d.get("spare_threshold_pct")
        if isinstance(spare, int) and isinstance(thr, int) and spare <= thr:
            add("critical", "disks", f"{name}: spare blocks at {spare}% (threshold {thr}%)", f"spare:{key}")
        t = d.get("temp_c")
        if isinstance(t, int) and t >= temp_warn:
            add("critical" if t >= temp_crit else "warning", "disks", f"{name}: {t} °C", f"temp:{key}")
        n = d.get("unsafe_shutdowns")
        if isinstance(n, int):
            st = _unsafe_seen.setdefault(key, {"checked": entry.get("checked"), "prev": n, "now": n})
            if entry.get("checked") != st["checked"]:      # a new disk check: roll the baseline once
                st.update(checked=entry.get("checked"), prev=st["now"], now=n)
            if st["now"] > st["prev"]:
                add("info", "disks", f"{name}: unsafe shutdowns {st['prev']} → {st['now']} (power loss or hard reset)",
                    f"unsafe:{key}")


def _unas_alerts(add: Callable[..., None]) -> None:
    """UniFi Drive: pool not fully operational, RAID protection below expected, failed scrub, drive problems."""
    cfg = lab.get("unas") or {}
    # HDDs are rated to ~60 °C, NVMe cache SSDs to ~70 °C+, so they get their own limits.
    hdd = int(cfg.get("hdd_temp_warn_c", 50)), int(cfg.get("hdd_temp_crit_c", 58))
    ssd = int(cfg.get("ssd_temp_warn_c", 70)), int(cfg.get("ssd_temp_crit_c", 80))
    data = (_cache.get("unas") or {}).get("data") or {}
    for p in data.get("pools", []):
        pool = f"UNAS pool {p.get('number') or ''}".strip()
        if p.get("status") != "fullyOperational" or p.get("data_status") not in ("fullyOperational", None):
            add("critical", "unas", f"{pool}: {p.get('status')} (data {p.get('data_status')})",
                f"pool:{p.get('number')}")
        for g in p.get("raid", []):
            lose, want = g.get("can_lose"), g.get("expected_can_lose")
            if isinstance(lose, int) and isinstance(want, int) and lose < want:
                add("critical" if lose == 0 else "warning", "unas",
                    f"{pool}: {g.get('level')} can lose {lose} drive(s), expected {want} "
                    "(degraded or rebuilding)", f"redundancy:{p.get('number')}")
        if (p.get("cache") or {}).get("status") not in (None, "fullyOperational"):
            add("warning", "unas", f"{pool}: SSD cache {p['cache']['status']}", f"cache:{p.get('number')}")
        last = (p.get("scrub") or {}).get("last")
        if last and last not in ("optimal", "success", "completed"):
            add("warning", "unas", f"{pool}: last data scrub {last}", f"scrub:{p.get('number')}")
    for d in data.get("disks", []):
        name = f"UNAS {'cache slot' if d.get('cache') else 'bay'} {d['slot']} ({d.get('model') or d.get('type')})"
        key = f"{'c' if d.get('cache') else 'b'}{d['slot']}"
        if d.get("state") not in ("optimal", "normal", "healthy") and not d.get("hot_spare"):
            add("critical", "unas", f"{name}: {d.get('state')}", f"state:{key}")
        if d.get("risks"):
            add("critical", "unas", f"{name}: at risk ({', '.join(d['risks'][:3])})", f"risk:{key}")
        for k, what in (("bad_sectors", "bad"), ("uncorrectable", "uncorrectable")):
            if d.get(k):
                add("critical" if k == "uncorrectable" else "warning", "unas", f"{name}: {d[k]} {what} sector(s)",
                    f"{k}:{key}")
        if isinstance(d.get("life_left_pct"), int) and d["life_left_pct"] <= 30:
            add("critical" if d["life_left_pct"] <= 10 else "warning", "unas",
                f"{name}: {d['life_left_pct']}% of rated life left", f"life:{key}")
        warn, crit = hdd if d.get("type") == "HDD" else ssd
        t = d.get("temp_c")
        if isinstance(t, int) and t >= warn:
            add("critical" if t >= crit else "warning", "unas", f"{name}: {t} °C", f"temp:{key}")


def _reminders() -> list[dict]:
    raw = demo.reminders() if settings.demo else lab.get("reminders")
    return reminders.load(raw, dt.date.today())


def _never_backed_up(px: dict, pb: dict) -> list[dict]:
    """Guests without a single backup in PBS. Silent when PBS couldn't be read completely, so it never cries wolf."""
    if not pb.get("backups") or pb.get("unread"):
        return []
    have = {str(b.get("id")) for b in pb["backups"]}
    skip = {str(x) for x in (lab.get("pbs") or {}).get("skip_guests") or []}
    # A backup server can't back itself up.
    host = demo.PBS_HOST if settings.demo else topology.host_of((lab.get("pbs") or {}).get("url"))
    sta = (((_cache.get("unifi") or {}).get("data") or {}).get("_topology") or {}).get("clients")
    own = topology_layers.Finder(px.get("guests") or [], px.get("_guests") or {}, sta).guest(host)
    return [g for g in px.get("guests") or [] if g is not own and str(g.get("vmid")) not in have | skip
            and str(g.get("name")) not in skip]


def _alerts() -> list[dict]:
    out: list[dict] = []
    now = time.time()

    def add(level: str, source: str, text: str, key: str | None = None) -> None:
        # key: a stable name for alerts whose text changes (ages, counts, percentages).
        out.append({"id": alerting.alert_id(source, key or text), "level": level, "source": source, "text": text})

    if history_store and history_store.status.get("trimmed"):
        add("info", "history", f"History is at its size limit ({history_cfg['max_mb']} MB): the oldest detail is "
            "being trimmed. Raise history.max_mb or shorten raw_days in config.yaml.", "size-cap")
    if history_store and history_store.status.get("error"):
        add("warning", "history", f"History can't be written: {history_store.status['error']}", "write")
    for name, entry in _cache.items():
        if not entry.get("ok"):
            level = "warning" if name.endswith("_updates") else "critical"
            if name in ("mcp", "disks", "unas", "snapshots", "nut"):
                level = "warning"  # the AI helper or a disk-health check being down is not an outage
            if entry.get("error") == homeassistant.WAITING:
                level = "info"  # just restarted: HA pushes within stale_after
            what = "the UPS (NUT)" if name == "nut" else name.replace("_", " ")
            add(level, name, f"Cannot reach {what}: {entry.get('error')}", "unreachable")
    px = (_cache.get("proxmox") or {}).get("data") or {}
    if px:
        if not px.get("cluster", {}).get("quorate", True):
            add("critical", "proxmox", "Cluster is NOT quorate")
        for n in px.get("nodes", []):
            if n["status"] != "online":
                add("critical", "proxmox", f"Node {n['name']} is {n['status']}", f"node-status:{n['name']}")
                continue
            _resource_alerts(add, "node", f"Node {n['name']}", f"node:{n['name']}", n, now, n["name"])
        for g in px.get("guests", []):
            if g.get("status") == "running":
                kind = "vm" if g.get("type") == "VM" else "ct"
                _resource_alerts(add, kind, f"{g.get('type')} {g.get('name')} ({g.get('vmid')})",
                                 f"{kind}:{g.get('vmid')}", g, now, g.get("name"), g.get("vmid"))
        for h in px.get("ha", []):
            if h.get("state") not in ("started", "ignored", "stopped"):
                add("warning", "proxmox", f"HA {h['sid']} is {h.get('state')}", f"ha:{h['sid']}")
        for r in px.get("replication", []):
            if r.get("fail_count"):
                add("warning", "proxmox", f"Replication {r['id']} failing ({r['fail_count']}x)", f"repl:{r['id']}")
        store_limit = float((lab.get("thresholds") or {}).get("storage", THRESHOLD_DEFAULTS["storage"]))
        for s in px.get("storage", []):
            if s["maxdisk"] and s["disk"] / s["maxdisk"] * 100 > store_limit:
                add("warning", "proxmox", f"Storage {s['storage']} on {s['node']} above {store_limit:g}%",
                    f"storage:{s['storage']}:{s['node']}")
        for t in px.get("failed_tasks", [])[:5]:
            why = f" — {t['cause']}" if t.get("cause") else ""
            add("warning", "proxmox", f"Task {t['type']} {t.get('id') or ''} on {t['node']} failed: {t['status']}{why}",
                f"task:{t['type']}:{t.get('id')}:{t['node']}:{t.get('time')}")
    _disk_alerts(add)
    _unas_alerts(add)
    _snapshot_alerts(add, now)
    pb = (_cache.get("pbs") or {}).get("data") or {}
    max_age = float(lab.get("pbs", {}).get("max_backup_age_hours", 26)) * 3600
    # Why recent backup jobs failed (from the Proxmox task log), so an overdue backup names its cause.
    backup_causes = sorted({t["cause"] for t in px.get("failed_tasks", [])
                            if t.get("type") == "vzdump" and t.get("cause")})
    why = f" — last backup job failed: {'; '.join(backup_causes)}" if backup_causes else ""
    for b in pb.get("backups", []):
        if b.get("last") and now - b["last"] > max_age:
            hours = int((now - b["last"]) / 3600)
            add("warning", "pbs", f"Last backup of {b['type']}/{b['id']} is {hours} h old{why}",
                f"age:{b['type']}/{b['id']}")
    for g in _never_backed_up(px, pb):
        add("warning", "pbs", f"{g['type']} {g.get('name') or '?'} ({g['vmid']}) has never been backed up to PBS",
            f"never:{g['vmid']}")
    for text, key in reminders.alerts(_reminders()):
        add("warning", "reminders", text, key)
    for d in pb.get("datastores", []):
        if d.get("total") and d["used"] / d["total"] > 0.85:
            add("warning", "pbs", f"Datastore {d['store']} above 85%")
    for inst in ((_cache.get("portainer") or {}).get("data") or {}).get("instances", []):
        if inst.get("error"):
            add("warning", "portainer", f"{inst['name']}: {inst['error']}", f"error:{inst['name']}")
        for h in inst.get("hosts", []):
            for c in h.get("containers", []):
                if c["state"] in ("restarting", "dead") or "unhealthy" in (c.get("status") or ""):
                    add("warning", "docker", f"{inst['name']}: {c['name']} is {c['status']}",
                        f"{inst['name']}:{c['name']}")
    for d in ((_cache.get("unifi") or {}).get("data") or {}).get("devices", []):
        if d.get("state") not in ("ONLINE", None):
            add("warning", "unifi", f"{d['name']} is {str(d['state']).lower()}", f"state:{d['name']}")
    for u in nut.all_ups(_cache):
        _ups_alerts(add, u, now)
    for s in ((_cache.get("services") or {}).get("data") or {}).get("services", []):
        if s.get("state") == "down":
            add("critical", "services", f"{s['name']} is down")
    pr = (_cache.get("protect") or {}).get("data") or {}
    if (pr.get("nvr") or {}).get("breach"):
        add("critical", "protect", "Protect alarm breach detected")
    for d in pr.get("devices", []):
        if d.get("state") != "online":
            add("warning", "protect", f"{d['kind']} {d['name']} is {d['state']}", f"state:{d['name']}")
            continue
        if d.get("active"):
            add("critical", "protect", f"Siren {d['name']} is sounding")
        if d.get("leak"):
            add("critical", "protect", f"Water leak detected by {d['name']}")
        if d.get("alarm"):
            add("critical", "protect", f"Alarm triggered by {d['name']}")
        if d.get("tamper"):
            add("warning", "protect", f"Tampering detected on {d['name']}")
        if d.get("battery_low") or (isinstance(d.get("battery"), (int, float)) and d["battery"] < 20):
            add("warning", "protect", f"{d['kind']} {d['name']} battery at {d.get('battery', '?')}%",
                f"battery:{d['name']}")
    for r in ((_cache.get("github") or {}).get("data") or {}).get("repos", []):
        if r.get("error"):
            add("warning", "github", f"{r['full_name']}: {r['error']}", f"error:{r['full_name']}")
            continue
        ci = r.get("ci") or {}
        if ci.get("conclusion") == "failure":
            add("warning", "github", f"{r['name']}: CI failing on the default branch")
        if r.get("dependabot_alerts"):
            add("warning", "github", f"{r['name']}: {r['dependabot_alerts']} open Dependabot alert(s)",
                f"dependabot:{r['name']}")
    for w in ((_cache.get("websites") or {}).get("data") or {}).get("sites", []):
        name = w.get("name", "site")
        if w.get("error"):
            add("warning", "websites", f"{name}: {w['error']}", f"error:{name}")
            continue
        http = w.get("http") or {}
        if http.get("state") != "up":
            add("critical", "websites", f"{name} is down ({http.get('code') or http.get('error') or 'no answer'})",
                f"down:{name}")
        days = (w.get("cert") or {}).get("days")
        if isinstance(days, int) and days < 14:
            add("critical" if days < 7 else "warning", "websites", f"{name}: TLS certificate expires in {days} day(s)",
                f"cert:{name}")
        missing = [k for k, ok in (http.get("headers") or {}).items() if not ok]
        if missing and http.get("state") == "up":
            add("info", "websites", f"{name}: missing security header(s) {', '.join(missing)}", f"headers:{name}")
        for r in w.get("redirects") or []:
            if r.get("code") not in (301, 308):
                add("warning", "websites", f"{name}: {r.get('url')} does not redirect (HTTP {r.get('code')})")
        ci = ((w.get("github") or {}).get("ci") or {})
        if ci.get("conclusion") == "failure":
            add("warning", "websites", f"{name}: CI failing on the default branch")
        cf = w.get("cloudflare") or {}
        dom = cf.get("domain") or {}
        if dom.get("expires"):
            try:
                left = (dt.datetime.fromisoformat(dom["expires"].replace("Z", "+00:00")) - dt.datetime.now(dt.UTC)).days
            except ValueError:
                left = None
            if left is not None and left < 30 and not dom.get("auto_renew"):
                add("warning", "websites", f"{name}: domain expires in {left} day(s) and auto-renew is off",
                    f"domain:{name}")
        for e in cf.get("errors") or []:
            add("info", "websites", f"{name}: Cloudflare {e}")
    mc = (_cache.get("mcp") or {}).get("data") or {}
    if mc and (_cache.get("mcp") or {}).get("ok"):
        fails = (mc.get("auth_failures") or {}).get("last_hour", 0)
        limit = int((lab.get("mcp") or {}).get("auth_alert", 5))
        if fails >= limit:
            add("warning", "mcp", f"labsight-mcp: {fails} failed token attempt(s) in the last hour", "auth")
    order = {"critical": 0, "warning": 1, "info": 2}
    out.sort(key=lambda a: order.get(a["level"], 3))
    return out


UPDATE_HELP = {
    "proxmox": "Run rolling-update on a node (Proxmox runbook, section 10)",
    "pbs": "PBS web UI → Administration → Updates, then reboot if a new kernel is listed",
    "unifi": "UniFi → Devices → select device → Update (or enable auto-update)",
    "portainer": "Update Runbook, section 2 (Portainer)",
    "docker": "Portainer → Stacks → stack → Update the stack → Re-pull image",
    "homeassistant": "Home Assistant → Settings → Updates",
    "github": "Review and merge the pull request",
}


def _updates() -> list[dict]:
    out: list[dict] = []

    def add(source: str, name: str, current=None, latest=None, detail: str = "", items=None, url=None, view=None):
        out.append({"source": source, "name": name, "current": current, "latest": latest, "detail": detail,
                    "items": items or [], "url": url, "view": view, "help": UPDATE_HELP.get(source, "")})

    for n in ((_cache.get("pve_updates") or {}).get("data") or {}).get("nodes", []):
        pk = n.get("packages") or []
        if pk:
            key = [p["name"] for p in pk if str(p["name"]).startswith(("pve-manager", "proxmox-kernel", "proxmox-ve"))]
            add("proxmox", f"Node {n['node']}", detail=f"{len(pk)} package{'s' if len(pk) != 1 else ''}"
                + (f" incl. {', '.join(key[:3])}" if key else ""), items=pk[:60], view="compute")
    pb = (_cache.get("pbs") or {}).get("data") or {}
    if pb.get("packages"):
        add("pbs", "Proxmox Backup Server", detail=f"{len(pb['packages'])} packages", items=pb["packages"][:60],
            view="backups")
    for d in ((_cache.get("unifi") or {}).get("data") or {}).get("devices", []):
        if d.get("update"):
            add("unifi", d.get("name") or d.get("model"), current=d.get("firmware"), detail=d.get("model") or "",
                view="network")
    for inst in ((_cache.get("portainer_updates") or {}).get("data") or {}).get("instances", []):
        if inst.get("update"):
            add("portainer", f"Portainer on {inst['name']}", current=inst.get("server"), latest=inst.get("latest"),
                url=inst.get("url"), view="containers")
        for img in inst.get("images", []):
            if img.get("outdated"):
                add("docker", img["container"], detail=f"{img['image']} on {inst['name']}"
                    + (f" · stack {img['stack']}" if img.get("stack") else ""), url=inst.get("url"), view="containers")
    for u in ((_cache.get("homeassistant") or {}).get("data") or {}).get("updates", []):
        add("homeassistant", u["title"], current=u.get("installed"), latest=u.get("latest"),
            detail="installing…" if u.get("in_progress") else "", view="home")
    for r in ((_cache.get("github") or {}).get("data") or {}).get("repos", []):
        for pr in r.get("dependency_prs") or []:
            add("github", r["name"], detail=f"#{pr['number']} {pr['title']}", url=pr.get("url"), view="github")
    return out


def _public(entry: dict) -> dict:
    """A cached source as the page gets it: without our bookkeeping and the internal "_" keys."""
    out = {k: v for k, v in entry.items() if k != "checked"}
    if isinstance(out.get("data"), dict):
        out["data"] = {k: v for k, v in out["data"].items() if not k.startswith("_")}
    return out


@app.get("/api/data")
async def data(force: bool = False) -> dict:
    await _refresh(force)
    return {
        "site": lab.get("site_name") or ("Demo Lab" if settings.demo else "Home Lab"),
        "version": VERSION, "demo": settings.demo, "refresh": REFRESH, "generated": time.time(),
        "user": _profile.get("name") or settings.display_name,
        "logo": _profile.get("logo") or DEFAULT_LOGO,
        "sources": {k: _public(v) for k, v in _cache.items()},
        "limits": {k: _limits(k) for k in ("node", "vm", "ct")} | {
            "storage": float((lab.get("thresholds") or {}).get("storage", THRESHOLD_DEFAULTS["storage"])),
            "snapshot_days": _snap_max_days(),
            "backup_hours": float((lab.get("pbs") or {}).get("max_backup_age_hours", 26))},
        "configured": sorted(SOURCES),          # set up in config.yaml (whether shown or not)
        "sidebar": _sidebar,
        **_alert_view(),
        "reminders": _reminders(),
        "updates": _updates(),
        "history": {"enabled": bool(history_store), **(history_store.status if history_store else {}),
                    "sample_seconds": history_cfg["sample_seconds"] if history_cfg else None},
    }


LAYERS = {"network": "unifi", "compute": "proxmox", "storage": "proxmox",
          "power": "unifi"}   # layer -> the source it can't do without


def _network_map() -> dict:
    """The Network layer from the cache (see topology.py)."""
    uf = (_cache.get("unifi") or {}).get("data") or {}
    px = (_cache.get("proxmox") or {}).get("data") or {}
    ips = px.get("_node_ips") or {}
    cfg, conf = (lab.get("unifi") or {}).get("topology"), px.get("_guests") or {}
    return topology.build(
        uf, uf.get("_topology") or {},
        pve=[{"name": n.get("name"), "status": n.get("status"), "ip": ips.get(n.get("name"))}
             for n in px.get("nodes", [])],
        hosts={topology.NAS: topology.host_of((lab.get("unas") or {}).get("url")),
               topology.BACKUP: topology.host_of((lab.get("pbs") or {}).get("url"))},
        endpoints=topology.endpoint_config(cfg.get("endpoints") if isinstance(cfg, dict) else None),
        guests=[{"name": g.get("name"), "node": g.get("node"), "macs": (conf.get(g.get("vmid")) or {}).get("macs")}
                for g in px.get("guests") or [] if g.get("status") == "running"],
        alerts=_alerts())


@app.get("/api/topology")
async def topology_map(layer: Literal["network", "compute", "storage", "power"] = "network") -> dict:
    """The map (read-only, signed-in only), built from the data Labsight already polls."""
    await _refresh()
    entry = _cache.get(LAYERS[layer]) or {}
    off = _off_sources()
    base = {"layer": layer, "layers": [x for x, need in LAYERS.items() if need in SOURCES and need not in off],
            "ok": bool(entry.get("ok")), "error": entry.get("error"), "fetched": entry.get("fetched"),
            "source": {"unifi": "UniFi", "proxmox": "Proxmox"}[LAYERS[layer]]}
    if not entry.get("data"):
        return {**base, "nodes": [], "edges": [], "groups": [], "legend": {}, "problems": [], "notes": [],
                "summary": ""}

    def data(name: str) -> dict:
        return (_cache.get(name) or {}).get("data") or {}

    uf, px = data("unifi"), data("proxmox")
    raw = uf.get("_topology") or {}
    nas_host = topology.host_of((lab.get("unas") or {}).get("url"))
    pbs_host = topology.host_of((lab.get("pbs") or {}).get("url"))
    if layer == "network":
        return {**base, **topology.hide_known(_network_map(), _hidden)}
    if layer == "power":
        cfg = lab.get("topology")
        return {**base, **topology_power.build(
            _network_map(), nut.all_ups(_cache), demo.POWER if settings.demo else topology_power.power_config(
                cfg.get("power") if isinstance(cfg, dict) else None), _alerts())}
    if layer == "compute":
        conf = [{"name": p.get("name"), "host": topology.host_of(p.get("url")), "guest": p.get("guest"),
                 "expected_hidden": p.get("expected_hidden")}
                for p in lab.get("portainer") or [] if isinstance(p, dict)]
        return {**base, **topology_layers.compute(
            px, docker=data("portainer").get("instances"), docker_hosts=conf, sta=raw.get("clients"),
            backups=data("pbs").get("backups"), alerts=_alerts())}
    cfg = lab.get("topology")
    mounts = demo.NAS_MOUNTS if settings.demo else topology_layers.mounts_config(
        cfg.get("nas_mounts") if isinstance(cfg, dict) else None)
    if settings.demo:
        nas_host, pbs_host = demo.NAS_HOST, demo.PBS_HOST
    return {**base, **topology_layers.storage(
        px, nas=data("unas") or None, nas_host=nas_host, pbs=data("pbs") or None, pbs_host=pbs_host, mounts=mounts,
        sta=raw.get("clients"), alerts=_alerts())}


# ---------------------------------------------------------------- card layout (saved on the server)
DATA_DIR = Path(os.environ.get("DASH_DATA_DIR", "/data"))
auth.init(DATA_DIR)
passkeys = Passkeys(DATA_DIR / "passkeys.json", settings.host_name, settings.username)
LAYOUT_FILE = DATA_DIR / "layout.json"
_LAYOUT_ID = re.compile(r"^[A-Za-z0-9:_\- .]{1,80}$")


def _load_layout() -> dict:
    try:
        data = json.loads(LAYOUT_FILE.read_text(encoding="utf-8"))
        return data if isinstance(data, dict) else {}
    except (OSError, ValueError):
        return {}


_layout: dict = _load_layout()


# ---------------------------------------------------------------- link warnings hidden on the topology page
HIDDEN_FILE = DATA_DIR / "topology-hidden.json"


def _load_hidden() -> set[str]:
    try:
        raw = json.loads(HIDDEN_FILE.read_text(encoding="utf-8"))
        return {str(k)[:300] for k in raw[:200]} if isinstance(raw, list) else set()
    except (OSError, ValueError):
        return set()


_hidden: set[str] = _load_hidden()


class HideBody(BaseModel):
    key: str
    hide: bool = True


@app.post("/api/topology/hidden")
async def hide_warning(body: HideBody) -> dict:
    """Hide or show one link warning. Only a warning that is on the map right now can be hidden."""
    if body.hide:
        if body.key not in {e.get("key") for e in topology.hide_known(_network_map(), _hidden)["edges"]} - {None}:
            raise HTTPException(404, "no such warning")
        if len(_hidden) >= 200:
            raise HTTPException(400, "too many hidden warnings")
        _hidden.add(body.key)
    else:
        _hidden.discard(body.key)
    saved = True
    try:
        DATA_DIR.mkdir(parents=True, exist_ok=True)
        tmp = HIDDEN_FILE.with_suffix(".tmp")
        tmp.write_text(json.dumps(sorted(_hidden), indent=1), encoding="utf-8")
        tmp.replace(HIDDEN_FILE)
    except OSError:
        saved = False
    return {"ok": True, "saved": saved}


# ---------------------------------------------------------------- alert state + notifications
alert_state = alerting.AlertState(DATA_DIR / "alerts.json")
SITE = lab.get("site_name") or ("Demo Lab" if settings.demo else "Home Lab")
notifier: alerting.Notifier | None = None
if isinstance(lab.get("notify"), dict) and not settings.demo:
    notifier = alerting.Notifier(lab["notify"], SITE)
    for p in notifier.problems():
        log.error("config: %s (notifications are off)", p)
    if notifier.problems():
        notifier = None
# New updates on the Updates page -> one batched message (notify.updates: true).
update_watch = (updates_watch.UpdateWatch(DATA_DIR / "updates-seen.json")
                if notifier and (lab.get("notify") or {}).get("updates") else None)


def _ready() -> bool:
    """True once every enabled source has answered (or failed) at least once."""
    off = _off_sources()
    return all(n in _cache for n in SOURCES if n not in off)


def _alert_view() -> dict:
    open_, silenced = alert_state.split(_alerts(), _ready())
    return {"alerts": open_, "silenced": silenced,
            "notify": notifier.info() if notifier else {"enabled": False}}


async def _notify_loop() -> None:
    """Keep checking while nobody has the page open, and send notifications."""
    while True:
        try:
            await _refresh(False)
            if notifier and _ready():
                events = alert_state.evaluate(
                    _alerts(), min_level=notifier.min_level, delay=notifier.delay,
                    include_security=notifier.include_security, resolved=notifier.resolved)
                await notifier.deliver(events)
                if update_watch:
                    pending = _updates()
                    msg = updates_watch.build_message(update_watch.check(pending), SITE, len(pending))
                    if msg:
                        await notifier.send_raw(msg)
        except Exception:  # the loop must survive anything
            log.exception("notify loop")
        await asyncio.sleep(REFRESH)


# ---------------------------------------------------------------- history (2.0.0, see app/history.py)
history_cfg = history.config(lab.get("history"))
history_store: history.Store | None = None
if history_cfg:
    try:
        history_store = history.Store(DATA_DIR / "history.db", history_cfg)
    except Exception as exc:  # history must never stop the dashboard
        log.error("history: can't open %s: %s", DATA_DIR / "history.db", exc)
        history_cfg = None


async def _history_upkeep(now: float, last: dict) -> None:
    """Hourly rollup and retention; nightly a consistent copy (00:45, before the usual 01:00 backups) and a VACUUM
    (03:30, after them). Times are the container's local time."""
    assert history_store
    hour = time.localtime(now)
    if now - last.get("rollup", 0) >= 3600:
        await asyncio.to_thread(history_store.rollup, now)
        await asyncio.to_thread(history_store.prune, now)
        await asyncio.to_thread(history_store.refresh_status)
        last["rollup"] = now
    day = time.strftime("%Y-%m-%d", hour)
    if (hour.tm_hour, hour.tm_min) >= (0, 45) and last.get("backup") != day:
        await asyncio.to_thread(history_store.backup, DATA_DIR / "history-backup.db")
        last["backup"] = day
    if (hour.tm_hour, hour.tm_min) >= (3, 30) and last.get("vacuum") != day:
        await asyncio.to_thread(history_store.vacuum)
        last["vacuum"] = day


async def _history_loop() -> None:
    """Sample the lab into history.db every history.sample_seconds, whether or not anyone has the page open."""
    assert history_store and history_cfg
    if settings.demo:
        await _refresh(True)
        await asyncio.to_thread(demo.seed_history, history_store,
                                history.samples(_cache, {}) + history.alert_counts(_alerts()))
    done: dict[str, float] = {}
    try:
        before = json.loads(history_store.meta("alerts") or "{}")
    except ValueError:
        before = {}
    last: dict = {"rollup": 0, "net": 0}
    # Don't redo tonight's copy or VACUUM after a restart.
    for k in ("backup", "vacuum"):
        last[k] = history_store.meta(f"last_{k}")
    while True:
        try:
            await _refresh(False)
            now = time.time()
            rows = history.samples(_cache, done)
            events: list[dict] = []
            if _ready():
                current = _alerts()
                rows += history.alert_counts(current)
                new, before = history.alert_events(current, before, now)
                events += new
                await asyncio.to_thread(history_store.meta, "alerts", json.dumps(before))
            if not settings.demo:   # demo tasks are made up fresh on every call; seed_history has its own
                events += history.task_events((_cache.get("proxmox") or {}).get("data") or {})
            if (history_cfg.get("network_events") and lab.get("unifi") and not settings.demo
                    and now - last["net"] >= 600):
                last["net"] = now
                try:
                    events += history.network_events(await unifi.fetch_events(lab["unifi"], 0.25))
                except ConnectorError as exc:
                    log.info("history: no network events this time (%s)", exc)
            await asyncio.to_thread(history_store.write, rows, now)
            await asyncio.to_thread(history_store.add_events, events)
            history_store.status["error"] = None
            before_marks = (last.get("backup"), last.get("vacuum"))
            await _history_upkeep(now, last)
            for k, old in zip(("backup", "vacuum"), before_marks, strict=True):
                if last.get(k) != old:
                    await asyncio.to_thread(history_store.meta, f"last_{k}", str(last[k]))
        except Exception as exc:  # the loop must survive anything
            history_store.status["error"] = type(exc).__name__
            log.exception("history loop")
        await asyncio.sleep(history_cfg["sample_seconds"])


def _range(range_: str, start: float | None, end: float | None) -> tuple[float, float]:
    now = time.time()
    end = min(now, end) if end else now
    if start is None:
        start = end - history.RANGES.get(range_, 86400)
    if end - start > history.RANGES["2y"] or end <= start:
        raise HTTPException(400, "range must be positive and at most two years")
    return start, end


def _pve_metrics() -> list[dict]:
    """The node and guest charts Proxmox can draw from its own RRD (nothing stored by Labsight)."""
    px = (_cache.get("proxmox") or {}).get("data") or {}
    out = []
    for n in px.get("nodes", []):
        for field, (label, unit) in proxmox.RRD_FIELDS["node"].items():
            out.append({"key": f"pve/node/{n['name']}/{field}", "label": f"{n['name']} {label}",
                        "unit": unit, "group": "Proxmox nodes", "source": "proxmox"})
    for g in px.get("guests", []):
        for field, (label, unit) in proxmox.RRD_FIELDS["guest"].items():
            name = g.get("name") or g["vmid"]
            out.append({"key": f"pve/guest/{g['vmid']}/{field}", "label": f"{name} {label}",
                        "unit": unit, "group": "Proxmox guests", "source": "proxmox"})
    return out


async def _pve_series(keys: list[str], start: float, end: float) -> list[dict]:
    px = (_cache.get("proxmox") or {}).get("data") or {}
    guests = {str(g.get("vmid")): g for g in px.get("guests", [])}
    nodes = {n.get("name") for n in px.get("nodes", [])}
    frame = proxmox.rrd_frame(time.time() - start)
    meta = {m["key"]: m for m in _pve_metrics()}
    wanted: dict[tuple, list[tuple[str, str]]] = {}
    for key in keys:
        parts = key.split("/")
        if len(parts) != 4 or key not in meta:
            continue
        _, kind, ident, field = parts
        if kind == "node" and ident in nodes:
            wanted.setdefault(("node", ident, None, "qemu"), []).append((key, field))
        elif kind == "guest" and ident in guests:
            g = guests[ident]
            wanted.setdefault(("guest", g.get("node"), int(ident), "lxc" if g.get("type") == "CT" else "qemu"),
                              []).append((key, field))

    async def one(spec: tuple, fields: list[tuple[str, str]]) -> list[dict]:
        kind, node, vmid, gtype = spec
        try:
            rows = (demo.rrd(kind, str(vmid or node), frame) if settings.demo else
                    await proxmox.fetch_rrd(lab["proxmox"], kind, node, vmid, gtype, frame))
        except ConnectorError as exc:
            return [{**meta[k], "points": [], "error": str(exc)} for k, _ in fields]
        out = []
        for k, field in fields:
            pts = [[int(r["time"]), round(v, 3), None, None] for r in rows
                   if start <= r["time"] <= end and (v := proxmox.rrd_value(kind, field, r)) is not None]
            out.append({**meta[k], "points": pts})
        return out

    if not wanted or not (settings.demo or lab.get("proxmox")):
        return []
    parts = await asyncio.gather(*(one(spec, f) for spec, f in wanted.items()))
    return [x for p in parts for x in p]


def _storage_metrics() -> dict[str, dict]:
    """Storage charts by key, each with the nodes whose RRD has its past (several for shared storage)."""
    px = (_cache.get("proxmox") or {}).get("data") or {}
    online = {n.get("name") for n in px.get("nodes", []) if n.get("status") == "online"}
    out: dict[str, dict] = {}
    for s in px.get("storage", []):
        base, name = history.storage_key(s)
        for field, (label, unit) in proxmox.RRD_FIELDS["storage"].items():
            key = f"{base}/{field}"
            m = out.setdefault(key, {"key": key, "label": f"{name} {label}", "unit": unit, "group": "Storage",
                                     "source": "proxmox", "_nodes": [], "_storage": s.get("storage"), "_field": field})
            if s.get("node") not in m["_nodes"]:
                m["_nodes"].append(s.get("node"))
    for m in out.values():                                      # don't wait for nodes that are down
        m["_nodes"] = [n for n in m["_nodes"] if n in online] or m["_nodes"]
    return out


async def _storage_past(m: dict, frame: str) -> list[dict]:
    """What Proxmox remembers of one storage. Every node keeps its own record of a shared storage, from the day
    the node was installed: take the longest one and fill its gaps (reboots) from the others."""
    if settings.demo:
        return demo.rrd("storage", m["key"].rsplit("/", 1)[0], frame)
    got = await asyncio.gather(*(proxmox.fetch_rrd(lab["proxmox"], "storage", n, frame=frame, storage=m["_storage"])
                                 for n in m["_nodes"]), return_exceptions=True)
    for x in got:
        if isinstance(x, BaseException) and not isinstance(x, ConnectorError):
            raise x
    records = [[r for r in x if proxmox.rrd_value("storage", m["_field"], r) is not None]
               for x in got if not isinstance(x, BaseException)]
    if not records:                                             # no node answered
        raise got[0] if got else ConnectorError("no node has this storage")
    rows: dict[int, dict] = {}
    for rec in sorted((x for x in records if x), key=lambda x: x[0]["time"]):
        for row in rec:
            rows.setdefault(int(row["time"]), row)
    return [rows[t] for t in sorted(rows)]


async def _with_storage_past(series: list[dict], keys: list[str], start: float, end: float) -> list[dict]:
    """Storage series start when Labsight did; put what Proxmox remembers from before in front."""
    if not (settings.demo or lab.get("proxmox")):
        return series
    known, have = _storage_metrics(), {s["key"]: s for s in series}
    frame = proxmox.rrd_frame(time.time() - start)

    async def one(key: str) -> dict | None:
        m, own = known[key], have.get(key)
        points = own["points"] if own else []
        if points and points[0][0] - start < max(900, (end - start) / 50):
            return own                                          # recorded from the start of the range
        try:
            rows = await _storage_past(m, frame)
        except ConnectorError as exc:
            log.info("history: no storage past from Proxmox (%s)", exc)
            return own or {**{k: v for k, v in m.items() if k[0] != "_"}, "points": [], "error": str(exc)}
        older = [[int(r["time"]), round(v, 3), None, None] for r in rows
                 if start <= r["time"] <= end and (v := proxmox.rrd_value("storage", m["_field"], r)) is not None]
        merged = history.extend_back(points, older)
        source = own["source"] if own and len(merged) == len(points) else "proxmox+labsight" if points else "proxmox"
        return {**{k: v for k, v in m.items() if k[0] != "_"}, "source": source, "points": merged}

    wanted = [k for k in keys if k in known]
    done = {s["key"]: s for s in await asyncio.gather(*(one(k) for k in wanted)) if s}
    return [s for s in series if s["key"] not in done] + list(done.values())


async def _history(keys: list[str], start: float, end: float) -> dict:
    keys = list(dict.fromkeys(k for k in keys if k))[:12]
    pve = [k for k in keys if k.startswith("pve/node/") or k.startswith("pve/guest/")]
    own = [k for k in keys if k not in pve]
    local = await asyncio.to_thread(history_store.series, own, start, end) if history_store and own else {"series": []}
    series = await _with_storage_past(local["series"], own, start, end) + await _pve_series(pve, start, end)
    order = {k: i for i, k in enumerate(keys)}
    series.sort(key=lambda x: order.get(x["key"], 99))
    for x in series:
        x["label"] = redact(x["label"], 120)
    return {"from": int(start), "to": int(end), "step": local.get("step"), "series": series}


def _split_keys(keys: str) -> list[str]:
    return [k.strip() for k in keys.split(",") if k.strip()][:12]


@app.get("/api/history/metrics")
async def history_metrics() -> dict:
    await _refresh(False)
    own = await asyncio.to_thread(history_store.metrics) if history_store else []
    have = {m["key"] for m in own}
    storage = [{k: v for k, v in m.items() if k[0] != "_"} for key, m in _storage_metrics().items() if key not in have]
    return {"enabled": bool(history_store), "metrics": own + storage + _pve_metrics(),
            "status": history_store.status if history_store else None}


@app.get("/api/history")
async def history_series(keys: str = "", range: str = "24h", start: float | None = None,  # noqa: A002
                         end: float | None = None) -> dict:
    s, e = _range(range, start, end)
    return await _history(_split_keys(keys), s, e)


@app.get("/api/events")
async def history_events(range: str = "24h", start: float | None = None, end: float | None = None,  # noqa: A002
                         kinds: str = "") -> dict:
    s, e = _range(range, start, end)
    if not history_store:
        return {"events": [], "enabled": False}
    k = [x for x in kinds.split(",") if x] or None
    return {"enabled": True, "events": await asyncio.to_thread(history_store.events, s, e, k)}


def _api_kinds(kinds: str) -> list[str]:
    cfg = lab.get("api") or {}
    allowed = [k for k in history.EVENT_KINDS
               if k not in history.PRIVATE_KINDS or cfg.get(history.PRIVATE_KINDS[k])]
    asked = [x for x in kinds.split(",") if x]
    return [k for k in (asked or allowed) if k in allowed]


@app.get("/api/v1/history/metrics")
async def api_history_metrics(request: Request) -> Response:
    """Which metrics have history (names, units, groups). Same token and gate as the summary."""
    if refused := await _api_refused(request):
        return refused
    return JSONResponse(await history_metrics())


@app.get("/api/v1/history")
async def api_history(request: Request, keys: str = "", range: str = "24h",  # noqa: A002
                      start: float | None = None, end: float | None = None) -> Response:
    """Up to 12 metrics over a time range, at most ~800 points each: [time, average, min, max]."""
    if refused := await _api_refused(request):
        return refused
    try:
        s, e = _range(range, start, end)
    except HTTPException as exc:
        return JSONResponse({"detail": exc.detail}, status_code=400)
    return JSONResponse(await _history(_split_keys(keys), s, e))


@app.get("/api/v1/events")
async def api_events(request: Request, range: str = "24h", start: float | None = None,  # noqa: A002
                     end: float | None = None, kinds: str = "", limit: int = 200) -> Response:
    """The event timeline (alerts, backups, migrations, power, updates; network and security events only when
    api.network_events / api.include_security allow them), newest first."""
    if refused := await _api_refused(request):
        return refused
    try:
        s, e = _range(range, start, end)
    except HTTPException as exc:
        return JSONResponse({"detail": exc.detail}, status_code=400)
    if not history_store:
        return JSONResponse({"enabled": False, "events": []})
    rows = await asyncio.to_thread(history_store.events, s, e, _api_kinds(kinds), max(1, min(int(limit), 500)))
    return JSONResponse({"enabled": True, "events": [{**x, "text": redact(x["text"], 200)} for x in rows]})


class MuteBody(BaseModel):
    hours: float = 4


def _current(aid: str) -> dict:
    for a in _alerts():
        if a["id"] == aid:
            return a
    raise HTTPException(404, "no such alert (it may have cleared)")


@app.post("/api/alerts/{aid}/ack")
async def alert_ack(aid: str) -> dict:
    a = _current(aid)
    alert_state.ack(aid, a["level"])
    return {"ok": True, "saved": alert_state.saved}


@app.post("/api/alerts/{aid}/mute")
async def alert_mute(aid: str, body: MuteBody) -> dict:
    a = _current(aid)
    until = alert_state.mute(aid, body.hours, a["text"])
    return {"ok": True, "until": until, "saved": alert_state.saved}


@app.post("/api/alerts/{aid}/clear")
async def alert_clear(aid: str) -> dict:
    if not re.fullmatch(r"[0-9a-f]{12}", aid):
        raise HTTPException(400, "invalid id")
    alert_state.clear(aid)
    return {"ok": True}


@app.post("/api/notify/test")
async def notify_test() -> dict:
    if not notifier:
        raise HTTPException(409, "notifications are not configured (config.yaml notify:)")
    try:
        await notifier.test()
    except RuntimeError as exc:
        notifier.last_error = str(exc)
        raise HTTPException(502, str(exc)) from None
    return {"ok": True}


class LayoutBody(BaseModel):
    id: str
    order: list[str] = []


@app.get("/api/layout")
async def get_layout() -> dict:
    return {"layout": _layout}


@app.post("/api/layout")
async def set_layout(body: LayoutBody) -> dict:
    if not _LAYOUT_ID.match(body.id) or len(body.order) > 300:
        raise HTTPException(400, "invalid layout")
    order = [str(k)[:120] for k in body.order]
    if order:
        _layout[body.id] = order
    else:
        _layout.pop(body.id, None)
    saved = True
    try:
        DATA_DIR.mkdir(parents=True, exist_ok=True)
        tmp = LAYOUT_FILE.with_suffix(".tmp")
        tmp.write_text(json.dumps(_layout, indent=1), encoding="utf-8")
        tmp.replace(LAYOUT_FILE)
    except OSError:
        saved = False  # read-only or missing volume: layout lives until restart
    return {"ok": True, "saved": saved}


# ---------------------------------------------------------------- sidebar (sections, order, hide / turn off)
SIDEBAR_FILE = DATA_DIR / "sidebar.json"
# Pages that can be placed in groups. Until 1.9.0 network/protect/drive sat under a "unifi" parent;
# old saved layouts are migrated in _clean_sidebar (the parent is replaced by its pages in place).
PAGES = ("overview", "history", "network", "topology", "protect", "drive", "compute", "vms", "containers", "backups",
         "github", "websites", "home", "mcp", "services", "notes")
UNIFI_PAGES = ("network", "protect", "drive")
# Sources a page owns: turning the page "off" stops polling these (no data, alerts or updates).
OWNS = {"network": ("unifi",), "protect": ("protect",), "drive": ("unas",),
        "compute": ("proxmox", "pve_updates", "disks", "snapshots"), "containers": ("portainer", "portainer_updates"),
        "backups": ("pbs",), "github": ("github",), "websites": ("websites",), "home": ("homeassistant",),
        "mcp": ("mcp",), "services": ("services",)}
_LABEL_RE = re.compile(r"^[^\x00-\x1f<>]{1,24}$")
_GROUP_ID_RE = re.compile(r"^[a-z0-9-]{1,24}$")


def _clean_sidebar(raw: object) -> dict:
    """Keep only known pages and sane labels; the page fills in anything missing."""
    if not isinstance(raw, dict):
        return {}
    out: dict[str, Any] = {}
    seen: set[str] = set()
    groups = []
    # Old layouts: the "unifi" parent with its own child order -> the three pages, in that order.
    kids = raw.get("children", {}).get("unifi") if isinstance(raw.get("children"), dict) else None
    kid_order = [k for k in kids if k in UNIFI_PAGES] if isinstance(kids, list) else []
    kid_order += [k for k in UNIFI_PAGES if k not in kid_order]
    for g in raw.get("groups", [])[:12] if isinstance(raw.get("groups"), list) else []:
        if not isinstance(g, dict) or not _GROUP_ID_RE.match(str(g.get("id", ""))):
            continue
        label = str(g.get("label", "")).strip()
        if not _LABEL_RE.match(label):
            continue
        items = []
        for i in g.get("items", []) if isinstance(g.get("items"), list) else []:
            for page in (kid_order if i == "unifi" else [i]):
                if page in PAGES and page not in seen:
                    items.append(page)
                    seen.add(page)
        groups.append({"id": g["id"], "label": label, "items": items})
    if groups:
        out["groups"] = groups
    hidden = dict(raw.get("hidden")) if isinstance(raw.get("hidden"), dict) else {}
    parent = hidden.pop("unifi", None)          # old layouts: hiding the parent hid all three pages
    if parent in ("hide", "off"):
        for k in UNIFI_PAGES:
            hidden.setdefault(k, parent)
    out["hidden"] = {k: v for k, v in hidden.items() if k in PAGES and k != "overview" and v in ("hide", "off")}
    shown = raw.get("shown") if isinstance(raw.get("shown"), list) else []
    out["shown"] = [p for p in shown if p in PAGES and p not in out["hidden"]][:len(PAGES)]
    return out


def _load_sidebar() -> dict:
    try:
        return _clean_sidebar(json.loads(SIDEBAR_FILE.read_text(encoding="utf-8")))
    except (OSError, ValueError):
        return {}


_sidebar: dict = _load_sidebar()


def _off_sources() -> set[str]:
    off: set[str] = set()
    for page, mode in (_sidebar.get("hidden") or {}).items():
        if mode == "off":
            off.update(OWNS.get(page, ()))
    return off


@app.get("/api/sidebar")
async def get_sidebar() -> dict:
    return _sidebar


@app.post("/api/sidebar")
async def set_sidebar(request: Request) -> dict:
    global _sidebar
    try:
        raw = await request.json()
    except ValueError:
        raise HTTPException(400, "expected JSON") from None
    clean = {} if raw == {} else _clean_sidebar(raw)   # {} = back to the default sidebar
    _sidebar = clean
    saved = True
    try:
        DATA_DIR.mkdir(parents=True, exist_ok=True)
        tmp = SIDEBAR_FILE.with_suffix(".tmp")
        tmp.write_text(json.dumps(clean, indent=1), encoding="utf-8")
        tmp.replace(SIDEBAR_FILE)
    except OSError:
        saved = False
    return {"ok": True, "saved": saved, "sidebar": clean}


# ---------------------------------------------------------------- Home Assistant push (HA -> Labsight)
MAX_PUSH_BYTES = 512 * 1024


def _push_allowed(ip: str, allowed: list) -> bool:
    if not allowed:
        return True
    try:
        addr = ipaddress.ip_address(ip)
        return any(addr in ipaddress.ip_network(str(n), strict=False) for n in allowed)
    except ValueError:
        return False


@app.post(PUSH_PATH)
async def ha_push(request: Request) -> Response:
    """Home Assistant sends its status here (rest_command). Bearer secret, optional source-IP list."""
    cfg = lab.get("homeassistant") or {}
    secret = str(cfg.get("push_token") or "")
    if settings.demo or len(secret) < 24:
        return JSONResponse({"detail": "not found"}, status_code=404)
    ip = _client_ip(request)
    if not _push_allowed(ip, cfg.get("push_from") or []):
        log.warning("HA push refused from %s (not in push_from)", ip)
        return JSONResponse({"detail": "forbidden"}, status_code=403)
    sent = request.headers.get("authorization", "")
    if not hmac.compare_digest(sent.encode(), f"Bearer {secret}".encode()):
        log.warning("HA push with a wrong token from %s", ip)
        await asyncio.sleep(0.5)
        return JSONResponse({"detail": "invalid token"}, status_code=401)
    if int(request.headers.get("content-length") or 0) > MAX_PUSH_BYTES:
        return JSONResponse({"detail": "too large"}, status_code=413)
    body = await request.body()
    if len(body) > MAX_PUSH_BYTES:
        return JSONResponse({"detail": "too large"}, status_code=413)
    try:
        payload = json.loads(body)
    except ValueError:
        return JSONResponse({"detail": "body is not JSON (check the rest_command payload template)"}, status_code=400)
    if not isinstance(payload, dict) or not isinstance(payload.get("entities", []), list):
        return JSONResponse({"detail": "expected an object with an entities list"}, status_code=400)
    payload["entities"] = payload.get("entities", [])[:3000]
    payload["unavailable"] = (payload.get("unavailable") if isinstance(payload.get("unavailable"), list) else [])[:3000]
    homeassistant.accept_push(payload)
    _cache.get("homeassistant", {}).pop("checked", None)  # show it on the next refresh
    return JSONResponse({"ok": True, "entities": len(payload["entities"])})


# ---------------------------------------------------------------- two-factor sign-in (profile panel)
_pending_totp: dict[str, tuple[str, float]] = {}   # session token -> (new secret, expires)
PENDING_SECONDS = 600


class PasswordBody(BaseModel):
    password: str = ""
    code: str = ""


class CodeBody(BaseModel):
    code: str = ""


async def _security_notice(title: str, message: str) -> None:
    """Security events go to the notification channel even when alerts are filtered."""
    if not notifier or not notifier.channel:
        return
    try:
        await notifier.channel.send([{"title": f"{SITE}: {title}", "message": message, "priority": 4,
                                      "tags": ["closed_lock_with_key"]}])
    except RuntimeError as exc:
        log.warning("notify: %s", exc)


def _reauth(request: Request, body: PasswordBody, *, need_code: bool) -> None:
    """Changing the second factor needs the password (and the current code or a recovery code)."""
    ip = _client_ip(request)
    wait = auth.is_locked(ip)
    if wait:
        raise HTTPException(429, f"Too many attempts. Try again in {wait // 60 + 1} min.")
    ok = auth.check_password(settings.username, body.password[:1024])
    if ok and need_code and auth.factor.enabled:
        ok = auth.factor.check_totp(body.code[:32]) or auth.factor.use_recovery(body.code[:32])
    if not ok:
        auth._record_failure(ip)
        log.warning("2fa change refused from %s (wrong password or code)", ip)
        raise HTTPException(401, "Wrong password or code.")


@app.get("/api/2fa")
async def twofa_status() -> dict:
    return auth.factor.status()


@app.post("/api/2fa/start")
async def twofa_start(body: PasswordBody, request: Request) -> dict:
    if auth.factor.source == "env":
        raise HTTPException(400, "2FA is set with DASH_TOTP_SECRET in .env. Remove it there to manage 2FA here.")
    if auth.factor.enabled:
        raise HTTPException(400, "2FA is already on. Turn it off first to move it to a new app.")
    await asyncio.to_thread(_reauth, request, body, need_code=False)
    import pyotp

    secret = pyotp.random_base32()
    token = request.cookies.get(auth.COOKIE_NAME) or ""
    _pending_totp[token] = (secret, time.time() + PENDING_SECONDS)
    uri = pyotp.TOTP(secret).provisioning_uri(name=settings.username or "owner",
                                              issuer_name=f"Labsight {SITE}".strip())
    return {"secret": secret, "uri": uri, "qr": qr_svg(uri), "expires_in": PENDING_SECONDS}


@app.post("/api/2fa/enable")
async def twofa_enable(body: CodeBody, request: Request) -> dict:
    token = request.cookies.get(auth.COOKIE_NAME) or ""
    secret, until = _pending_totp.get(token, ("", 0.0))
    if not secret or until < time.time():
        _pending_totp.pop(token, None)
        raise HTTPException(400, "Setup timed out. Start again.")
    step = SecondFactor.matching_step(secret, body.code[:32])
    if step is None:
        raise HTTPException(400, "That code doesn't match. Check the time on your phone and try the next code.")
    _pending_totp.pop(token, None)
    codes = await asyncio.to_thread(auth.factor.enable, secret, step)
    log.info("2fa turned on")
    asyncio.create_task(_security_notice("2FA turned on", "Sign-in now needs an authenticator code."))
    return {"ok": True, "recovery_codes": codes, **auth.factor.status()}


@app.post("/api/2fa/recovery")
async def twofa_new_codes(body: PasswordBody, request: Request) -> dict:
    if not auth.factor.enabled:
        raise HTTPException(400, "Turn on 2FA first.")
    await asyncio.to_thread(_reauth, request, body, need_code=True)
    codes = await asyncio.to_thread(auth.factor.regenerate)
    log.info("2fa recovery codes replaced")
    asyncio.create_task(_security_notice("New recovery codes", "The old recovery codes no longer work."))
    return {"ok": True, "recovery_codes": codes, **auth.factor.status()}


@app.post("/api/2fa/disable")
async def twofa_disable(body: PasswordBody, request: Request) -> dict:
    if auth.factor.source == "env":
        raise HTTPException(400, "2FA is set with DASH_TOTP_SECRET in .env. Remove it there.")
    if not auth.factor.enabled:
        return auth.factor.status()
    await asyncio.to_thread(_reauth, request, body, need_code=True)
    await asyncio.to_thread(auth.factor.disable)
    log.warning("2fa turned off")
    asyncio.create_task(_security_notice("2FA turned off", "Sign-in now needs only the password."))
    return {"ok": True, **auth.factor.status()}


# ---------------------------------------------------------------- passkeys (see app/passkeys.py)
class PasskeyFinish(BaseModel):
    credential: dict
    name: str = ""


class PasskeyLogin(BaseModel):
    id: str = ""
    credential: dict
    app: bool = False


@app.get("/api/passkeys")
async def passkey_list() -> dict:
    return passkeys.status()


@app.post("/api/passkeys/register/start")
async def passkey_register_start(body: PasswordBody, request: Request) -> dict:
    """Adding a passkey needs the password, plus the current code when 2FA is on."""
    await asyncio.to_thread(_reauth, request, body, need_code=True)
    try:
        return {"options": passkeys.registration_options(request.cookies.get(auth.COOKIE_NAME) or "")}
    except ValueError as exc:
        raise HTTPException(400, str(exc)) from None


@app.post("/api/passkeys/register/finish")
async def passkey_register_finish(body: PasskeyFinish, request: Request) -> dict:
    try:
        key = await asyncio.to_thread(passkeys.register, request.cookies.get(auth.COOKIE_NAME) or "",
                                      body.credential, body.name)
    except ValueError as exc:
        raise HTTPException(400, str(exc)) from None
    log.info("passkey added: %s", key["name"])
    asyncio.create_task(_security_notice("Passkey added",
                                         f"A passkey named \"{key['name']}\" can now sign in to Labsight."))
    return {"ok": True, **passkeys.status()}


@app.post("/api/passkeys/{cid}/remove")
async def passkey_remove(cid: str, body: PasswordBody, request: Request) -> dict:
    await asyncio.to_thread(_reauth, request, body, need_code=False)
    name = next((k.get("name") for k in passkeys.keys if k["id"] == cid), None)
    if not await asyncio.to_thread(passkeys.remove, cid):
        raise HTTPException(404, "No such passkey.")
    log.warning("passkey removed: %s", name)
    asyncio.create_task(_security_notice("Passkey removed", f"The passkey \"{name}\" can no longer sign in."))
    return {"ok": True, **passkeys.status()}


@app.post("/api/passkey/login/start")
async def passkey_login_start(request: Request) -> Response:
    wait = auth.is_locked(_client_ip(request))
    if wait:
        return JSONResponse({"detail": f"Too many attempts. Try again in {wait // 60 + 1} min."}, status_code=429)
    if not passkeys.enabled:
        return JSONResponse({"detail": "No passkeys are set up."}, status_code=400)
    rid, options = passkeys.login_options()
    return JSONResponse({"id": rid, "options": options})


@app.post("/api/passkey/login/finish")
async def passkey_login_finish(body: PasskeyLogin, request: Request) -> Response:
    ip = _client_ip(request)
    wait = auth.is_locked(ip)
    if wait:
        return JSONResponse({"detail": f"Too many attempts. Try again in {wait // 60 + 1} min."}, status_code=429)
    key = await asyncio.to_thread(passkeys.login, body.id[:64], body.credential)
    if not key:
        auth._record_failure(ip)
        log.warning("failed passkey sign-in from %s", ip)
        await asyncio.sleep(0.6)
        return JSONResponse({"detail": "That passkey didn't work. Try again or use your password."}, status_code=401)
    auth._failures.pop(ip, None)
    log.info("login from %s with passkey %s%s", ip, key.get("name"), " (app)" if body.app else "")
    return _signed_in(body.app)


# ---------------------------------------------------------------- profile (display name + logo colours)
PROFILE_FILE = DATA_DIR / "profile.json"
LOGOS = ("auto", "aurora", "midnight", "unifi-proxmox", "classic", "emerald", "sunset", "berry")
DEFAULT_LOGO = "auto"  # Aurora in the light theme, Midnight in the dark theme
_NAME_RE = re.compile(r"^[^\x00-\x1f<>]{0,40}$")


def _load_profile() -> dict:
    try:
        data = json.loads(PROFILE_FILE.read_text(encoding="utf-8"))
    except (OSError, ValueError):
        return {}
    if not isinstance(data, dict):
        return {}
    out = {}
    if isinstance(data.get("name"), str) and _NAME_RE.match(data["name"]):
        out["name"] = data["name"].strip()
    if data.get("logo") in LOGOS:
        out["logo"] = data["logo"]
    return out


_profile: dict = _load_profile()


class ProfileBody(BaseModel):
    name: str = ""
    logo: str = DEFAULT_LOGO


# ---------------------------------------------------------------- read-only machine API
API_TOKEN = os.environ.get("DASH_API_TOKEN", "").strip()


async def _api_refused(request: Request) -> Response | None:
    """Shared gate for the machine API: off without a token, IP allowlist, constant-time bearer check."""
    cfg = lab.get("api") or {}
    if len(API_TOKEN) < 32:
        return JSONResponse({"detail": "not found"}, status_code=404)
    ip = _client_ip(request)
    if not _push_allowed(ip, cfg.get("from") or []):
        log.warning("API request refused from %s (not in api.from)", ip)
        return JSONResponse({"detail": "forbidden"}, status_code=403)
    sent = request.headers.get("authorization", "")
    if not hmac.compare_digest(sent.encode(), f"Bearer {API_TOKEN}".encode()):
        log.warning("API request with a wrong token from %s", ip)
        await asyncio.sleep(0.5)
        return JSONResponse({"detail": "invalid token"}, status_code=401)
    return None


@app.get(API_PATH)
async def api_summary(request: Request) -> Response:
    """Curated, read-only lab summary for labsight-mcp and other machine clients.
    Off (404) unless DASH_API_TOKEN is set. Optional source-IP allowlist: config.yaml api.from."""
    cfg = lab.get("api") or {}
    if refused := await _api_refused(request):
        return refused
    await _refresh(False)
    open_, silenced = alert_state.split(_alerts(), _ready())
    return JSONResponse(summary.build(
        _cache, open_ + silenced, _updates(),
        site=lab.get("site_name") or ("Demo Lab" if settings.demo else "Home Lab"),
        version=VERSION, include_security=bool(cfg.get("include_security", False)),
    ))


def _source_failed(name: str, exc: ConnectorError) -> JSONResponse:
    """What a machine client hears when a source fails: a fixed text. The detail goes to Labsight's own log."""
    log.warning("machine API: %s: %s", name, exc)
    text = str(exc)
    if "HTTP 401" in text or "HTTP 403" in text:
        why = "refused the request: check the token and its permissions"
    elif "timeout" in text.lower() or "unreachable" in text or "ConnectError" in text:
        why = "can't be reached"
    else:
        why = "gave no usable answer (details in Labsight's log)"
    return JSONResponse({"detail": f"{name} {why}"}, status_code=502)


@app.get("/api/v1/task-log")
async def api_task_log(request: Request, upid: str = "", lines: int = 150) -> Response:
    """The status and last lines of one Proxmox task, by UPID (from recent_tasks in the summary).
    Read-only, same token and gate as the summary. Addresses are removed from every line."""
    if refused := await _api_refused(request):
        return refused
    lines = max(10, min(int(lines), 300))
    task = proxmox.UPID_RE.match(upid)
    if not task:
        return JSONResponse({"detail": "not a valid task id (UPID)"}, status_code=400)
    try:
        if settings.demo:
            data = demo.task_log(upid)
        else:
            if not lab.get("proxmox"):
                return JSONResponse({"detail": "Proxmox is not configured"}, status_code=404)
            known = {n.get("name") for n in ((_cache.get("proxmox") or {}).get("data") or {}).get("nodes", [])}
            if task.group(1) not in known:
                return JSONResponse({"detail": "unknown node in task id"}, status_code=400)
            data = await proxmox.fetch_task_log(lab["proxmox"], upid, known, lines)
    except ConnectorError as exc:
        return _source_failed("Proxmox", exc)
    data["lines"] = [redact(x, 300) for x in data.get("lines", [])][-lines:]
    data["status"] = redact(data.get("status"), 200)
    return JSONResponse(data)


@app.get("/api/v1/network-events")
async def api_network_events(request: Request, hours: float = 24, match: str = "", limit: int = 200) -> Response:
    """UniFi Network events (client connects/disconnects/roams, wired links, admin access) by name,
    newest first. Off unless config.yaml api.network_events is true: Wi-Fi events also show when
    cameras or doorbells drop, which is physical-security information."""
    if refused := await _api_refused(request):
        return refused
    if not (lab.get("api") or {}).get("network_events"):
        return JSONResponse({"detail": "network events are off (config.yaml api.network_events: true)"},
                            status_code=404)
    hours = max(0.25, min(float(hours), 72.0))
    limit = max(1, min(int(limit), 500))
    try:
        if settings.demo:
            events = demo.network_events()
        else:
            if not lab.get("unifi"):
                return JSONResponse({"detail": "UniFi is not configured"}, status_code=404)
            events = await unifi.fetch_events(lab["unifi"], hours)
    except ConnectorError as exc:
        return _source_failed("UniFi", exc)
    needle = match.strip().lower()[:80]
    rows = []
    for e in events:
        e = {k: (redact(v, 300) if isinstance(v, str) else v) for k, v in e.items()}
        if needle and needle not in " ".join(str(v) for v in e.values()).lower():
            continue
        rows.append(e)
    return JSONResponse({"hours": hours, "match": needle or None, "total": len(rows), "events": rows[:limit]})


@app.get("/api/v1/topology")
async def api_topology(
    request: Request, layer: Literal["network", "compute", "storage", "power"] = "network",
) -> Response:
    """One layer of the topology map as names, links and states (see topology_api.py). Same token and gate."""
    if refused := await _api_refused(request):
        return refused
    return JSONResponse(topology_api.compact(await topology_map(layer)))


@app.get("/api/profile")
async def get_profile() -> dict:
    return {"name": _profile.get("name") or settings.display_name, "logo": _profile.get("logo") or DEFAULT_LOGO,
            "logos": list(LOGOS)}


@app.post("/api/profile")
async def set_profile(body: ProfileBody) -> dict:
    name = body.name.strip()
    if not _NAME_RE.match(name):
        raise HTTPException(400, "Name: up to 40 characters, no < or >.")
    if body.logo not in LOGOS:
        raise HTTPException(400, "Unknown logo style.")
    _profile.update({"name": name, "logo": body.logo})
    saved = True
    try:
        DATA_DIR.mkdir(parents=True, exist_ok=True)
        tmp = PROFILE_FILE.with_suffix(".tmp")
        tmp.write_text(json.dumps(_profile, indent=1), encoding="utf-8")
        tmp.replace(PROFILE_FILE)
    except OSError:
        saved = False  # read-only or missing volume: kept until restart
    return {"ok": True, "saved": saved, "name": name or settings.display_name, "logo": body.logo}


# ---------------------------------------------------------------- Protect camera snapshots (proxied, cached)
_snap_cache: dict[str, tuple[float, bytes, str]] = {}
SNAP_TTL = 20
LIVE_TTL = 1.8
DEMO_SNAPSHOT = (
    '<svg xmlns="http://www.w3.org/2000/svg" viewBox="0 0 640 360"><defs><linearGradient id="g" x1="0" y1="0" '
    'x2="1" y2="1"><stop offset="0" stop-color="#1e293b"/><stop offset="1" stop-color="#0f766e"/></linearGradient>'
    '</defs><rect width="640" height="360" fill="url(#g)"/><text x="320" y="190" fill="#e2e8f0" '
    'font-family="sans-serif" font-size="28" text-anchor="middle">Demo camera</text></svg>'
)


@app.get("/api/protect/snapshot/{camera_id}")
async def protect_snapshot(camera_id: str, live: bool = False) -> Response:
    cams = {d["id"] for d in ((_cache.get("protect") or {}).get("data") or {}).get("devices", [])
            if d.get("kind") == "Camera" and d.get("id")}
    if camera_id not in cams:  # only ids we already know: no arbitrary paths to the console
        raise HTTPException(404, "unknown camera")
    now = time.time()
    hit = _snap_cache.get(camera_id)
    # live view refreshes about every 2 s; never faster, to respect Protect's rate limit
    if not hit or now - hit[0] > (LIVE_TTL if live else SNAP_TTL):
        if settings.demo:
            hit = (now, DEMO_SNAPSHOT.encode(), "image/svg+xml")
        else:
            own = lab["protect"] if isinstance(lab.get("protect"), dict) else {}
            pcfg = {**(lab.get("unifi") or {}), **own}
            try:
                hit = (now, await protect.snapshot(pcfg, camera_id), "image/jpeg")
            except ConnectorError:
                if not _snap_cache.get(camera_id):
                    raise HTTPException(502, "snapshot unavailable") from None
                hit = _snap_cache[camera_id]
        _snap_cache[camera_id] = hit
    return Response(hit[1], media_type=hit[2], headers={"Cache-Control": "private, max-age=15"})


# ---------------------------------------------------------------- notes (markdown docs on the host)
_md = (
    MarkdownIt("commonmark", {"html": False, "linkify": False, "typographer": False})
    .enable("table")
    .enable("strikethrough")
)


def _note_files() -> list[Path]:
    root = settings.notes_dir
    if not root.is_dir():
        return []
    files = [p for p in root.rglob("*.md") if p.is_file() and len(p.relative_to(root).parts) <= 3
             and not any(part.startswith(".") for part in p.relative_to(root).parts)]
    return sorted(files, key=lambda p: str(p.relative_to(root)).lower())


def _note_path(name: str) -> Path:
    root = settings.notes_dir.resolve()
    target = (root / name).resolve()
    if root not in target.parents or target.suffix != ".md" or not target.is_file():
        raise HTTPException(404, "note not found")
    return target


def _title(p: Path) -> str:
    try:
        with p.open(encoding="utf-8") as fh:
            for line in fh:
                if line.startswith("# "):
                    return line[2:].strip()
    except OSError:
        pass
    return p.stem.replace("-", " ").replace("_", " ").title()


@app.get("/api/notes")
async def notes_list(q: str = "") -> dict:
    root_ok = settings.notes_dir.is_dir() and os.access(settings.notes_dir, os.W_OK)
    root = settings.notes_dir
    items = []
    q = q.strip().lower()[:100]
    for p in _note_files():
        rel = str(p.relative_to(root))
        item = {"path": rel, "title": _title(p), "folder": "" if p.parent == root else str(p.parent.relative_to(root)),
                "modified": p.stat().st_mtime}
        if q:
            text = p.read_text(encoding="utf-8", errors="replace")
            hits = [ln.strip() for ln in text.splitlines() if q in ln.lower()]
            if not hits and q not in item["title"].lower():
                continue
            item["hits"] = [h[:160] for h in hits[:3]]
        items.append(item)
    folders = sorted({i["folder"] for i in items if i["folder"]})
    return {"notes": items, "writable": root_ok, "folders": folders}


# ---- create / edit / delete notes from the dashboard
MAX_NOTE = 1_000_000
_NAME_OK = re.compile(r"^[\w .()&+,'-]{1,80}$")


class NoteBody(BaseModel):
    content: str
    title: str = ""
    folder: str = ""


def _notes_writable() -> None:
    root = settings.notes_dir
    if not root.is_dir() or not os.access(root, os.W_OK):
        raise HTTPException(409, "The notes folder is read-only for the dashboard. See README → Notes.")


def _safe_parts(folder: str) -> list[str]:
    parts = [p for p in folder.replace("\\", "/").split("/") if p]
    if len(parts) > 2 or any(p in (".", "..") or p.startswith(".") or not _NAME_OK.match(p) for p in parts):
        raise HTTPException(400, "Invalid folder name")
    return parts


def _slug(title: str) -> str:
    slug = re.sub(r"[^\w\- ]+", "", title).strip().replace(" ", "-")
    slug = re.sub(r"-{2,}", "-", slug).strip("-")[:70]
    if not slug:
        raise HTTPException(400, "Give the note a title")
    return slug


def _write_note(target: Path, content: str) -> None:
    if len(content.encode("utf-8")) > MAX_NOTE:
        raise HTTPException(413, "Note is larger than 1 MB")
    target.parent.mkdir(parents=True, exist_ok=True)
    tmp = target.with_name(f".{target.name}.tmp")
    tmp.write_text(content, encoding="utf-8")
    tmp.replace(target)


@app.post("/api/notes")
async def note_create(body: NoteBody) -> dict:
    _notes_writable()
    root = settings.notes_dir.resolve()
    parts = _safe_parts(body.folder)
    target = root.joinpath(*parts, f"{_slug(body.title)}.md")
    if target.exists():
        raise HTTPException(409, "A note with that name already exists in this folder")
    content = body.content if body.content.lstrip().startswith("# ") else f"# {body.title.strip()}\n\n{body.content}"
    _write_note(target, content)
    return {"path": str(target.relative_to(root))}


@app.put("/api/notes/{name:path}")
async def note_update(name: str, body: NoteBody) -> dict:
    _notes_writable()
    target = _note_path(name)
    _write_note(target, body.content)
    return {"path": name}


@app.delete("/api/notes/{name:path}")
async def note_delete(name: str) -> dict:
    _notes_writable()
    target = _note_path(name)
    target.unlink()
    return {"ok": True}


@app.post("/api/notes-preview")
async def note_preview(body: NoteBody) -> dict:
    if len(body.content) > MAX_NOTE:
        raise HTTPException(413, "Too large")
    return {"html": _md.render(body.content)}


@app.get("/api/notes/{name:path}")
async def note(name: str) -> dict:
    p = _note_path(name)
    text = p.read_text(encoding="utf-8", errors="replace")
    return {"path": name, "title": _title(p), "html": _md.render(text), "source": text,
            "modified": p.stat().st_mtime, "writable": os.access(p, os.W_OK)}


# ---------------------------------------------------------------- pages
@app.get("/healthz")
async def healthz() -> dict:
    return {"ok": True}


@app.get("/login")
async def login_page(request: Request) -> Response:
    if auth.get_session(request.cookies.get(auth.COOKIE_NAME)):
        return RedirectResponse("/", status_code=303)
    return FileResponse(STATIC / "login.html")


APP_ICONS = ("aurora", "midnight", "unifi-proxmox", "classic-light", "classic-dark", "emerald", "sunset", "berry")


@app.get("/manifest.webmanifest")
async def manifest(icon: str = "aurora", theme: str = "light") -> Response:
    """Lets phones and desktops install Labsight as an app (served at the root so its scope is the whole site).
    The page asks for the icon that matches its current theme and logo colours (theme.js), so the installed
    app gets that icon. Unknown values fall back to the default."""
    icon = icon if icon in APP_ICONS else "aurora"
    bg = "#0a0e16" if theme == "dark" else "#f3f5f9"
    base = f"/static/img/icons/{icon}"
    body = {
        "name": "Labsight", "short_name": "Labsight", "description": "Your home lab at a glance",
        "id": "/", "start_url": "/", "scope": "/", "display": "standalone",
        "background_color": bg, "theme_color": bg,
        "icons": [
            {"src": f"{base}-192.png", "sizes": "192x192", "type": "image/png", "purpose": "any"},
            {"src": f"{base}-512.png", "sizes": "512x512", "type": "image/png", "purpose": "any"},
            {"src": f"{base}-maskable.png", "sizes": "512x512", "type": "image/png", "purpose": "maskable"},
        ],
    }
    return JSONResponse(body, media_type="application/manifest+json", headers={"Cache-Control": "no-cache"})


@app.get("/")
async def index() -> Response:
    return FileResponse(STATIC / "index.html")


app.mount("/static", StaticFiles(directory=STATIC), name="static")
