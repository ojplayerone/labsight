"""Proxmox VE (read-only API token, role PVEAuditor on /)."""
from __future__ import annotations

import asyncio
import re
import time
from collections.abc import Awaitable, Callable

from .base import ConnectorError, client, get_json, require

# Known causes in a failed task's log -> a short, human explanation for the alert.
CAUSES = (
    (("ESTALE", "Stale file handle"),
     "stale NFS file handle on the backup storage (after a NAS update? nfs-heal should fix it)"),
    (("No space left on device", "ENOSPC"), "backup storage is full"),
    (("Connection refused", "connection timed out", "Connection timed out", "No route to host"),
     "backup server not reachable"),
    (("unable to get shared lock", "unable to acquire lock", "can't lock file"), "storage lock problem"),
    (("permission denied", "Permission denied", "403 Forbidden"), "permission denied on the backup target"),
    (("got timeout", "VM quit/powerdown failed"), "guest did not shut down in time"),
)

# Previous counter samples per guest, to turn Proxmox's cumulative byte counters into rates.
_prev: dict[str, tuple[float, dict]] = {}
_COUNTERS = ("diskread", "diskwrite", "netin", "netout")

# Console windows in the web UI. They "fail" whenever a browser tab or the network drops, which says nothing about
# the lab, so they never raise an alert (the task list still shows them).
CONSOLE_TASKS = {"vncshell", "vncproxy", "termproxy", "spiceshell", "spiceproxy"}


# Slow-changing details for the topology page: read every 5 minutes, not on every refresh.
_SLOW_TTL = 300
_slow: dict[str, tuple[float, object]] = {}


async def _cached(key: str, call: Callable[[], Awaitable[object]]) -> object:
    """An optional detail: None when it can't be read (also remembered, so a refusal isn't retried all the time)."""
    hit = _slow.get(key)
    if hit and time.time() - hit[0] < _SLOW_TTL:
        return hit[1]
    try:
        value = await call()
    except Exception:  # noqa: BLE001  never fail the source for it
        value = None
    _slow[key] = (time.time(), value)
    return value


def parse_guest_config(conf: dict) -> dict:
    """A guest's config reduced to its MAC addresses and disks (the rest may hold keys and passwords)."""
    macs, disks = [], []
    for k, v in sorted(conf.items()):
        if not isinstance(v, str):
            continue
        if re.fullmatch(r"net\d+", k):
            macs += re.findall(r"(?:[0-9A-Fa-f]{2}:){5}[0-9A-Fa-f]{2}", v)[:1]
        elif re.fullmatch(r"(?:scsi|virtio|sata|ide|mp)\d+|rootfs", k) and "media=cdrom" not in v:
            m = re.match(r"([A-Za-z][\w.-]*):\S+", v)
            if m:
                size = re.search(r"(?:^|,)size=(\d+[KMGT]?)", v)
                disks.append({"key": k, "storage": m.group(1), "size": size.group(1) if size else None})
    return {"macs": [m.lower() for m in macs], "disks": disks}


def explain(lines: list[str]) -> str | None:
    text = "\n".join(lines)
    for needles, why in CAUSES:
        if any(n in text for n in needles):
            return why
    return None


def _rates(key: str, r: dict, now: float) -> dict:
    """Bytes/second since the last sample; None until there are two samples or after a counter reset."""
    cur = {k: r.get(k) or 0 for k in _COUNTERS}
    prev = _prev.get(key)
    _prev[key] = (now, cur)
    if not prev or now - prev[0] < 1:
        return {f"{k}_bps": None for k in _COUNTERS}
    dt = now - prev[0]
    return {f"{k}_bps": (cur[k] - prev[1][k]) / dt if cur[k] >= prev[1][k] else None for k in _COUNTERS}


async def fetch(cfg: dict) -> dict:
    require(cfg, "url", "token")
    headers = {"Authorization": f"PVEAPIToken={cfg['token']}"}
    async with client(cfg["url"], headers, cfg.get("verify_tls", True)) as c:
        status, resources, ha, tasks = await asyncio.gather(
            get_json(c, "/api2/json/cluster/status"),
            get_json(c, "/api2/json/cluster/resources"),
            get_json(c, "/api2/json/cluster/ha/status/current"),
            get_json(c, "/api2/json/cluster/tasks"),
        )
        status, resources, ha, tasks = (x.get("data", []) for x in (status, resources, ha, tasks))

        cluster = next((s for s in status if s.get("type") == "cluster"), {})
        nodes_online = [s["name"] for s in status if s.get("type") == "node" and s.get("online")]

        async def node_repl(node: str):
            try:
                data = await get_json(c, f"/api2/json/nodes/{node}/replication")
                return data.get("data", [])
            except Exception:
                return []

        repl_lists = await asyncio.gather(*(node_repl(n) for n in nodes_online))

        try:  # HA rules (PVE 9; PVE 8 has groups instead and answers an error here)
            ha_rules = (await get_json(c, "/api2/json/cluster/ha/rules")).get("data", [])
        except Exception:  # noqa: BLE001  optional detail
            ha_rules = []

        async def guest_config(r: dict) -> dict | None:
            path = f"/api2/json/nodes/{r['node']}/{r['type']}/{r['vmid']}/config"

            async def call():
                return parse_guest_config((await get_json(c, path)).get("data") or {})
            return await _cached(path, call)

        async def storage_defs():
            keep = ("storage", "type", "server", "content", "nodes")
            found = (await get_json(c, "/api2/json/storage")).get("data", [])
            return [{k: s[k] for k in keep if s.get(k)} for s in found]

        real = [r for r in resources if r.get("type") in ("qemu", "lxc") and not r.get("template")
                and r.get("vmid") and r.get("node") in nodes_online]
        storages, *configs = await asyncio.gather(_cached("storages", storage_defs), *(guest_config(r) for r in real))

        day_ago = time.time() - 86400
        failed = [t for t in tasks
                  if t.get("type") not in CONSOLE_TASKS
                  and t.get("endtime") and t.get("status") not in (None, "OK") and t.get("starttime", 0) > day_ago
                  and not str(t.get("status", "")).startswith("WARNINGS")][:20]

        async def cause(t: dict) -> str | None:
            # Only for jobs where the reason matters and the summary hides it ("job errors").
            if t.get("type") not in ("vzdump", "qmreboot", "qmshutdown", "vzshutdown") or not t.get("upid"):
                return None
            try:
                log = await get_json(c, f"/api2/json/nodes/{t['node']}/tasks/{t['upid']}/log", limit=400)
                return explain([str(x.get("t", "")) for x in log.get("data", [])]) or explain([t.get("status", "")])
            except Exception:  # noqa: BLE001  the cause is a bonus; never fail the source for it
                return explain([t.get("status", "")])

        causes = await asyncio.gather(*(cause(t) for t in failed[:6]))

    sampled = time.time()
    hidden = set(cfg.get("hide_storage") or [])
    nodes, guests, storage = [], [], []
    for r in resources:
        t = r.get("type")
        if t == "node":
            nodes.append({
                "name": r.get("node"), "status": r.get("status"),
                "cpu": r.get("cpu", 0), "maxcpu": r.get("maxcpu", 0),
                "mem": r.get("mem", 0), "maxmem": r.get("maxmem", 0),
                "disk": r.get("disk", 0), "maxdisk": r.get("maxdisk", 0),
                "uptime": r.get("uptime", 0),
            })
        elif t in ("qemu", "lxc"):
            running = r.get("status") == "running"
            guests.append({
                "vmid": r.get("vmid"), "name": r.get("name"), "type": "VM" if t == "qemu" else "CT",
                "status": r.get("status"), "node": r.get("node"),
                "cpu": r.get("cpu", 0), "maxcpu": r.get("maxcpu", 0),
                "mem": r.get("mem", 0), "maxmem": r.get("maxmem", 0),
                "disk": r.get("disk", 0), "maxdisk": r.get("maxdisk", 0),
                "uptime": r.get("uptime", 0), "hastate": r.get("hastate"),
                "template": bool(r.get("template")),
                **(_rates(f"{t}/{r.get('vmid')}", r, sampled) if running
                   else {f"{k}_bps": None for k in _COUNTERS}),
            })
        elif t == "storage" and r.get("storage") not in hidden:
            storage.append({
                "storage": r.get("storage"), "node": r.get("node"), "status": r.get("status"),
                "disk": r.get("disk", 0), "maxdisk": r.get("maxdisk", 0),
                "shared": bool(r.get("shared")), "plugin": r.get("plugintype"),
            })

    ha_services = [
        {"sid": h.get("sid"), "state": h.get("state"), "node": h.get("node"), "status": h.get("status"),
         "request": h.get("request_state")}
        for h in ha if h.get("type") == "service"
    ]
    ha_manager = {
        "quorum": next((h.get("status") for h in ha if h.get("type") == "quorum"), None),
        "master": next((h.get("status") for h in ha if h.get("type") == "master"), None),
        "lrm": [{"node": h.get("node"), "status": h.get("status")} for h in ha if h.get("type") == "lrm"],
        "fencing": next((h.get("status") for h in ha if h.get("type") == "fencing"), None),
        "rules": [{"rule": r.get("rule"), "type": r.get("type"), "resources": r.get("resources"),
                   "nodes": r.get("nodes"), "affinity": r.get("affinity"), "strict": bool(r.get("strict")),
                   "disabled": bool(r.get("disable"))} for r in ha_rules],
    }
    replication = []
    for lst in repl_lists:
        for j in lst:
            replication.append({
                "id": j.get("id"), "guest": j.get("guest"), "target": j.get("target"),
                "last_sync": j.get("last_sync", 0), "fail_count": j.get("fail_count", 0),
                "error": (j.get("error") or "")[:200],
                "duration": j.get("duration"), "next_sync": j.get("next_sync"),
                "schedule": j.get("schedule"), "rate": j.get("rate"),
            })
    failed_tasks = [
        {"type": t.get("type"), "id": t.get("id"), "node": t.get("node"),
         "status": (t.get("status") or "")[:120], "time": t.get("starttime", 0),
         "cause": causes[i] if i < len(causes) else None}
        for i, t in enumerate(failed)
    ]

    guests.sort(key=lambda g: g["vmid"] or 0)
    nodes.sort(key=lambda n: n["name"] or "")
    return {
        "cluster": {"name": cluster.get("name"), "quorate": bool(cluster.get("quorate")),
                    "nodes": cluster.get("nodes"), "version": cluster.get("version")},
        "nodes": nodes, "guests": [g for g in guests if not g["template"]],
        "storage": storage, "ha": ha_services, "ha_manager": ha_manager, "replication": replication,
        "failed_tasks": failed_tasks,
        # Only for topology.py (finds the nodes among the UniFi clients); never sent to the browser.
        "_node_ips": {s["name"]: s.get("ip") for s in status if s.get("type") == "node" and s.get("name")},
        "_guests": {r["vmid"]: conf for r, conf in zip(real, configs, strict=True) if conf is not None},
        "_storages": storages or [],
        "recent_tasks": [
            {"upid": t.get("upid"), "type": t.get("type"), "id": t.get("id"), "node": t.get("node"),
             "user": t.get("user"), "status": (t.get("status") or "running")[:120],
             "start": t.get("starttime"), "end": t.get("endtime")}
            for t in sorted(tasks, key=lambda x: x.get("starttime", 0), reverse=True)
            if t.get("starttime", 0) > day_ago and t.get("upid")
        ][:60],
    }


async def fetch_updates(cfg: dict) -> dict:
    """Pending apt packages per node (from Proxmox's own daily apt refresh; reading does not trigger one)."""
    require(cfg, "url", "token")
    headers = {"Authorization": f"PVEAPIToken={cfg['token']}"}
    async with client(cfg["url"], headers, cfg.get("verify_tls", True)) as c:
        status = (await get_json(c, "/api2/json/cluster/status")).get("data", [])
        nodes = [s["name"] for s in status if s.get("type") == "node" and s.get("online")]

        async def one(node: str):
            try:
                pkgs = (await get_json(c, f"/api2/json/nodes/{node}/apt/update")).get("data", [])
            except Exception as exc:  # noqa: BLE001
                return {"node": node, "error": str(exc) if hasattr(exc, "args") else "error", "packages": []}
            return {"node": node, "error": None, "packages": [
                {"name": p.get("Package"), "current": p.get("OldVersion"), "latest": p.get("Version"),
                 "priority": p.get("Priority"), "origin": p.get("Origin")} for p in pkgs]}

        return {"nodes": list(await asyncio.gather(*(one(n) for n in nodes)))}


# ---------------------------------------------------------------- disks / S.M.A.R.T.
_NVME_FIELDS = {  # smartctl NVMe health log line -> our key
    "critical warning": "critical_warning", "temperature": "temp_c", "available spare": "spare_pct",
    "available spare threshold": "spare_threshold_pct", "percentage used": "used_pct",
    "power on hours": "power_on_hours", "unsafe shutdowns": "unsafe_shutdowns",
    "media and data integrity errors": "media_errors", "power cycles": "power_cycles",
}
_ATA_IDS = {  # SMART attribute id -> our key (raw value)
    5: "reallocated", 9: "power_on_hours", 194: "temp_c", 190: "temp_c", 197: "pending", 198: "uncorrectable",
    199: "crc_errors", 12: "power_cycles", 192: "unsafe_shutdowns",
}


def _num(text: str) -> int | None:
    """'1,234', '38 Celsius', '1%', '0x00', '123 (Min/Max 20/40)' -> int."""
    t = str(text).strip()
    if t.lower().startswith("0x"):
        try:
            return int(t.split()[0], 16)
        except ValueError:
            return None
    digits = ""
    for ch in t.replace(",", ""):
        if ch.isdigit():
            digits += ch
        elif digits:
            break
    return int(digits) if digits else None


def parse_smart(smart: dict) -> dict:
    """Health numbers from /nodes/<node>/disks/smart (NVMe text block or ATA attribute list)."""
    out: dict = {}
    if smart.get("type") == "text":
        for line in str(smart.get("text") or "").splitlines():
            key, sep, val = line.partition(":")
            k = _NVME_FIELDS.get(key.strip().lower())
            if sep and k and k not in out:
                out[k] = _num(val)
    for a in smart.get("attributes") or []:
        try:
            k = _ATA_IDS.get(int(a.get("id")))
        except (TypeError, ValueError):
            continue
        if k and k not in out:
            out[k] = _num(a.get("raw", ""))
    return out


async def fetch_disks(cfg: dict) -> dict:
    """Physical disks per node with S.M.A.R.T. health (PVEAuditor / Sys.Audit is enough)."""
    require(cfg, "url", "token")
    headers = {"Authorization": f"PVEAPIToken={cfg['token']}"}
    async with client(cfg["url"], headers, cfg.get("verify_tls", True)) as c:
        status = (await get_json(c, "/api2/json/cluster/status")).get("data", [])
        nodes = sorted(s["name"] for s in status if s.get("type") == "node" and s.get("online"))

        async def smart(node: str, dev: str) -> dict:
            try:
                return (await get_json(c, f"/api2/json/nodes/{node}/disks/smart", disk=dev)).get("data") or {}
            except Exception:  # noqa: BLE001  one unreadable disk must not hide the others
                return {}

        async def one(node: str) -> list[dict]:
            try:
                disks = (await get_json(c, f"/api2/json/nodes/{node}/disks/list")).get("data", [])
            except Exception as exc:  # noqa: BLE001
                return [{"node": node, "error": str(exc)[:120] or "unreadable"}]
            disks = [d for d in disks if d.get("type") in ("nvme", "ssd", "hdd") and d.get("devpath")]
            details = await asyncio.gather(*(smart(node, d["devpath"]) for d in disks))
            rows = []
            for d, s in zip(disks, details, strict=True):
                wear = d.get("wearout")
                rows.append({
                    "node": node, "dev": d.get("devpath"), "model": (d.get("model") or "").strip(),
                    "serial": d.get("serial"), "type": d.get("type"), "size": d.get("size", 0),
                    "used_for": d.get("used") or "",
                    "health": str(s.get("health") or d.get("health") or "UNKNOWN").upper(),
                    "life_left_pct": wear if isinstance(wear, int) else None,
                    **parse_smart(s),
                })
            return rows

        per_node = await asyncio.gather(*(one(n) for n in nodes))
    return {"disks": [d for rows in per_node for d in rows]}


async def fetch_snapshots(cfg: dict) -> dict:
    """Proxmox snapshots of every guest (not the ZFS replication snapshots, which the API doesn't list)."""
    require(cfg, "url", "token")
    headers = {"Authorization": f"PVEAPIToken={cfg['token']}"}
    async with client(cfg["url"], headers, cfg.get("verify_tls", True)) as c:
        res = (await get_json(c, "/api2/json/cluster/resources", type="vm")).get("data", [])
        guests = [r for r in res if r.get("type") in ("qemu", "lxc") and not r.get("template")]

        async def one(r: dict) -> list[dict]:
            kind = r["type"]
            try:
                snaps = (await get_json(c, f"/api2/json/nodes/{r['node']}/{kind}/{r['vmid']}/snapshot")).get("data", [])
            except Exception as exc:  # noqa: BLE001
                return [{"vmid": r.get("vmid"), "guest": r.get("name"), "error": str(exc)[:120] or "unreadable"}]
            return [{"vmid": r.get("vmid"), "guest": r.get("name"), "type": "VM" if kind == "qemu" else "CT",
                     "node": r.get("node"), "name": s.get("name"), "time": s.get("snaptime"),
                     "description": (s.get("description") or "").strip()[:120], "ram": bool(s.get("vmstate"))}
                    for s in snaps if s.get("name") != "current"]

        per = await asyncio.gather(*(one(r) for r in guests))
    out = [s for lst in per for s in lst]
    out.sort(key=lambda s: (s.get("time") or 0))
    return {"snapshots": out, "guests": len(guests)}


UPID_RE = re.compile(r"^UPID:([A-Za-z0-9][A-Za-z0-9-]{0,62}):[0-9A-Fa-f]{8}:[0-9A-Fa-f]{8}:[0-9A-Fa-f]{8}:"
                     r"[A-Za-z0-9_-]{1,40}:[^:/\\\s]{0,64}:[A-Za-z0-9@!._-]{1,128}:$")


async def fetch_task_log(cfg: dict, upid: str, known_nodes: set[str], lines: int = 300) -> dict:
    """One task's status and the last lines of its log (read-only; same token as the rest).

    The UPID is validated strictly and its node must be a cluster node Labsight already knows,
    so the value from a machine client can't steer the request anywhere else."""
    require(cfg, "url", "token")
    m = UPID_RE.match(upid or "")
    if not m:
        raise ConnectorError("not a valid task id (UPID)")
    node = m.group(1)
    if node not in known_nodes:
        raise ConnectorError("unknown node in task id")
    headers = {"Authorization": f"PVEAPIToken={cfg['token']}"}
    async with client(cfg["url"], headers, cfg.get("verify_tls", True)) as c:
        status = (await get_json(c, f"/api2/json/nodes/{node}/tasks/{upid}/status")).get("data") or {}
        total = None
        log = await get_json(c, f"/api2/json/nodes/{node}/tasks/{upid}/log", start=0, limit=1)
        total = log.get("total")
        start = max(0, int(total or 0) - lines)
        log = await get_json(c, f"/api2/json/nodes/{node}/tasks/{upid}/log", start=start, limit=lines)
    rows = [str(x.get("t", "")) for x in log.get("data", [])]
    return {"node": node, "type": status.get("type"), "id": status.get("id"), "user": status.get("user"),
            "status": status.get("status"), "exitstatus": status.get("exitstatus"),
            "start": status.get("starttime"), "lines_total": total, "lines": rows, "cause": explain(rows)}


# ---------------------------------------------------------------- history from Proxmox's own RRD (2.0.0)
# Proxmox keeps CPU, memory, disk and network per node and guest at falling resolution (hour, day, week,
# month, year). Labsight reads it on demand instead of storing a copy.
RRD_FIELDS = {
    "node": {"cpu": ("CPU", "%"), "mem": ("Memory", "%"), "iowait": ("IO wait", "%"), "load": ("Load average", "load"),
             "netin": ("Network in", "B/s"), "netout": ("Network out", "B/s")},
    "guest": {"cpu": ("CPU", "%"), "mem": ("Memory", "%"), "netin": ("Network in", "B/s"),
              "netout": ("Network out", "B/s"), "diskread": ("Disk read", "B/s"), "diskwrite": ("Disk write", "B/s")},
    "storage": {"used_pct": ("used", "%"), "used": ("used", "B")},
}
RRD_FRAMES = (("hour", 3600), ("day", 86400), ("week", 7 * 86400), ("month", 31 * 86400), ("year", 366 * 86400))
_RRD_CACHE: dict[str, tuple[float, list[dict]]] = {}
_NAME = re.compile(r"^[A-Za-z0-9][A-Za-z0-9_.-]{0,62}$")


def rrd_frame(span: float) -> str:
    return next((name for name, secs in RRD_FRAMES if span <= secs * 1.02), "year")


def rrd_value(kind: str, field: str, row: dict) -> float | None:
    """One RRD row turned into the value Labsight shows (percent for CPU and memory)."""
    def num(k: str) -> float | None:
        v = row.get(k)
        return float(v) if isinstance(v, (int, float)) and not isinstance(v, bool) and v == v else None

    if field == "cpu":
        v = num("cpu")
        return v * 100 if v is not None else None
    if field == "iowait":
        v = num("iowait")
        return v * 100 if v is not None else None
    if field == "load":
        return num("loadavg")
    if kind == "storage":
        used, total = num("used"), num("total")
        if used is None or not total:           # an unreachable storage reports 0 of 0: a gap, not an empty disk
            return None
        return used / total * 100 if field == "used_pct" else used
    if field == "mem":
        used, total = (num("memused"), num("memtotal")) if kind == "node" else (num("mem"), num("maxmem"))
        return used / total * 100 if used is not None and total else None
    return num(field)


async def fetch_rrd(cfg: dict, kind: str, node: str, vmid: int | None = None, guest_type: str = "qemu",
                    frame: str = "day", storage: str = "") -> list[dict]:
    """Raw RRD rows (time + fields) for a node, a guest or a storage on a node, cached for a minute."""
    require(cfg, "url", "token")
    if not _NAME.match(node) or frame not in dict(RRD_FRAMES) or guest_type not in ("qemu", "lxc"):
        raise ConnectorError("bad history request")
    if kind == "storage" and not _NAME.match(storage):
        raise ConnectorError("bad history request")
    base = f"/api2/json/nodes/{node}"
    path = (f"{base}/rrddata" if kind == "node" else f"{base}/storage/{storage}/rrddata" if kind == "storage"
            else f"{base}/{guest_type}/{int(vmid or 0)}/rrddata")
    key = f"{path}:{frame}"
    hit = _RRD_CACHE.get(key)
    if hit and time.time() - hit[0] < 60:
        return hit[1]
    headers = {"Authorization": f"PVEAPIToken={cfg['token']}"}
    async with client(cfg["url"], headers, cfg.get("verify_tls", True)) as c:
        data = await get_json(c, path, timeframe=frame, cf="AVERAGE")
    rows = [r for r in (data.get("data") or []) if isinstance(r, dict) and isinstance(r.get("time"), (int, float))]
    if len(_RRD_CACHE) > 400:
        _RRD_CACHE.clear()
    _RRD_CACHE[key] = (time.time(), rows)
    return rows
