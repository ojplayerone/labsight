"""The Compute and Storage layers of the Topology page. Same output shape as topology.build().

- compute: cluster -> Proxmox nodes -> VMs and CTs -> Docker containers, one badge per compose stack.
- storage: NAS -> what uses it (Proxmox storage, backup server, guests that mount shares), and
  Proxmox nodes -> local storage -> guest disks, with the replication between the nodes.

Pure functions, no I/O. No API says which guest mounts which NAS share, so that part comes from
`topology.nas_mounts` in config.yaml. Anything else that is missing costs a detail and adds a note."""

from __future__ import annotations

import re
import time

from . import topology as T

UNSCHEDULED = ("exited", "dead", "restarting", "paused", "removing")
VM, LXC, DOCKER = "VM", "LXC", "Docker"
SHARED, LOCAL, BACKUPS = "Shared (NAS)", "Local", "Backups"
PLUGINS = {"nfs": "NFS", "cifs": "SMB", "zfspool": "ZFS", "lvmthin": "LVM-thin", "lvm": "LVM", "dir": "Directory",
           "btrfs": "Btrfs", "cephfs": "CephFS", "rbd": "Ceph RBD", "pbs": "Backup server", "iscsi": "iSCSI"}
NET_PLUGINS = ("nfs", "cifs")
QUOTA = {"used": "the quota, at the last garbage collection",
         "unknown": "the whole disk (no garbage collection yet, so the quota can't be used)"}


def _plain(s: object) -> str:
    return re.sub(r"[\W_]+", "", str(s or "").lower())


def _pct(used: object, total: object) -> float | None:
    u, t = T._num(used), T._num(total)
    return round(u / t * 100, 1) if t and u is not None else None


def _pct_text(used: object, total: object) -> str:
    """Whole percent from the raw numbers: rounding an already rounded value turned 9.46 into 10."""
    return f"{(T._num(used) or 0) / (T._num(total) or 1) * 100:.0f}%"


def _node(nid: str, typ: str, name: object, **kw: object) -> dict:
    return {"id": nid, "type": typ, "name": str(name or "?"), "model": None, "ip": None, "state": "online",
            "health": "ok", "parent": None, "unifi": False, "ports": [], "network": None, "info": [], "meters": None,
            "open": None, **kw}


def _edge(a: str, b: str, text: str = "", **kw: object) -> dict:
    return {"id": f"e:{a}:{b}", "source": a, "target": b, "source_port": None, "target_port": None, "speed": None,
            "max": None, "poe_w": None, "kind": "wired", "extra": False, "status": "ok", "text": text, "info": [], **kw}


def _group(gid: str, parent: str, label: str, network: str, unit: str, rows: list[dict], down: int = 0) -> dict:
    rows = sorted(rows, key=lambda r: str(r["name"]).lower())
    return {"id": gid, "parent": parent, "kind": "list", "label": label, "port": None, "unit": unit, "count": len(rows),
            "down": down, "networks": [network],
            "clients": [{"ip": None, "vlan": None, "signal": None, "port": None, "network": network, **r}
                        for r in rows]}


def _finish(nodes: list[dict], edges: list[dict], groups: list[dict], filters: list[tuple[str, int]], title: str,
            alerts: list[tuple[dict, str | None]], notes: list[str], summary: str) -> dict:
    """Colours, legend and the problem list. `alerts` are (alert, node id or None)."""
    by_id, rank = {n["id"]: n for n in nodes}, {"off": 0, "ok": 0, "warn": 1, "crit": 2}
    problems = []
    for a, nid in alerts:
        level = {"critical": "crit", "warning": "warn"}.get(a.get("level"))
        if not level:
            continue
        n = by_id.get(nid or "")
        if n and rank[level] > rank[n["health"]]:
            n["health"] = level
        problems.append({"level": level, "node": nid, "text": str(a.get("text") or "")})
    colour = dict(filters)
    for x in nodes:
        x["colour"] = colour.get(x["network"])
    for x in groups:
        x["colour"] = colour.get(x["networks"][0])
    types, used = {n["type"] for n in nodes}, {n["network"] for n in nodes} | {g["networks"][0] for g in groups}
    return {"nodes": nodes, "edges": edges, "groups": groups, "notes": notes, "summary": summary,
            "problems": sorted(problems, key=lambda p: p["level"] != "crit"),
            "legend": {"types": [{"id": t, "label": T.TYPE_LABELS[t]} for t in T.TYPE_LABELS if t in types],
                       "title": title, "wifi": [],
                       "networks": [{"name": n, "vlan": None, "colour": c} for n, c in filters if n in used]}}


def plural(n: int, word: str) -> str:
    return f"{n} {word}{'' if n == 1 else 's'}"


# ---------------------------------------------------------------- who is behind an address
class Finder:
    """Turns a host (address or name) into a guest: by name, or by the MAC address UniFi sees for that IP."""

    def __init__(self, guests: list[dict], configs: dict, sta: list[dict] | None) -> None:
        self.by_name = {_plain(g.get("name")): g for g in guests if g.get("name")}
        self.by_name.update({str(g.get("vmid")): g for g in guests})
        macs = {T._mac(m): g for g in guests for m in (configs.get(g.get("vmid")) or {}).get("macs") or []}
        self.by_ip: dict[str, dict] = {}
        self.names: dict[str, str] = {}
        for c in sta or []:
            for ip in {c.get("ip"), c.get("last_ip")} - {None}:
                self.names[ip] = str(c.get("name") or c.get("hostname") or "").strip()
                g = macs.get(T._mac(c.get("mac"))) or self.by_name.get(_plain(c.get("name"))) \
                    or self.by_name.get(_plain(c.get("hostname")))
                if g:
                    self.by_ip[ip] = g

    def guest(self, *hints: object) -> dict | None:
        for x in hints:
            if not x:
                continue
            s = str(x)
            g = self.by_ip.get(s) or self.by_name.get(_plain(s))
            if not g and not re.fullmatch(r"[\d.]+", s):
                g = self.by_name.get(_plain(s.split(".")[0]))
            if g:
                return g
        return None


def _meters(x: dict, up: bool) -> dict | None:
    """CPU and memory in percent, drawn on the machine."""
    if not up:
        return None
    return {"CPU": round((x.get("cpu") or 0) * 100), "MEM": round(_pct(x.get("mem"), x.get("maxmem")) or 0)}


def _online(px: dict) -> dict[str, bool]:
    return {n["name"]: n.get("status") == "online" for n in px.get("nodes") or [] if n.get("name")}


def _pve_node(n: dict, nid: str, parent: str | None) -> dict:
    up = n.get("status") == "online"
    return _node(nid, T.PROXMOX, n["name"], parent=parent, state=str(n.get("status") or "unknown"),
                 health="ok" if up else "crit", uptime=n.get("uptime") or None, meters=_meters(n, up),
                 info=[["CPU", f"{(n.get('cpu') or 0) * 100:.0f}% of {n.get('maxcpu') or '?'} threads"],
                       ["Memory", [n.get("mem"), n.get("maxmem")], "of"]] if up else [],
                 open={"view": "compute", "label": "Open in Proxmox"})


def _guest_node(g: dict, nid: str, parent: str | None, ha: dict, ip: str | None = None) -> dict:
    vm, up = g.get("type") == "VM", g.get("status") == "running"
    sid = f"{'vm' if vm else 'ct'}:{g.get('vmid')}"
    size = f"{g.get('maxcpu') or '?'} vCPU · {(g.get('maxmem') or 0) / 1024 ** 3:.3g} GB"
    return _node(nid, "vm" if vm else "ct", g.get("name") or sid, parent=parent, model=size, ip=ip,
                 network=VM if vm else LXC, state=str(g.get("status") or "unknown"), health="ok" if up else "off",
                 uptime=g.get("uptime") or None, meters=_meters(g, up), mem_cache=vm,
                 info=[["ID", f"{'VM' if vm else 'CT'} {g.get('vmid')}"],
                       ["CPU", f"{(g.get('cpu') or 0) * 100:.0f}% of {g.get('maxcpu') or '?'} vCPU"] if up else None,
                       ["Memory (with file cache)" if vm else "Memory", [g.get("mem"), g.get("maxmem")], "of"],
                       ["High availability", ha.get(sid) or "not managed"]],
                 open={"view": "vms", "label": "Open in VMs"})


def _alert_target(text: str, nodes: list[dict], guests: dict[int, str]) -> str | None:
    """Which drawn node an alert is about: by guest ID (HA vm:100, Replication 100-0, vm/100), then by name."""
    m = re.match(r"(?:HA (?:vm|ct):|Replication |Last backup of (?:vm|ct)/|Task \S+ )(\d+)\b", text)
    if m and int(m.group(1)) in guests:
        return guests[int(m.group(1))]
    for n in sorted(nodes, key=lambda x: -len(x["name"])):
        if re.search(rf"(?<![\w-]){re.escape(n['name'])}(?![\w-])", text, re.I):
            return n["id"]
    return None


# ---------------------------------------------------------------- compute
def compute(px: dict, *, docker: list[dict] | None = None, docker_hosts: list[dict] | None = None,
            sta: list[dict] | None = None, backups: list[dict] | None = None, alerts: list[dict] | None = None) -> dict:
    """docker: Portainer instances as cached; docker_hosts: their config [{name, host, guest}] in the same order."""
    nodes, edges, groups, notes = [], [], [], []
    guests, configs = px.get("guests") or [], px.get("_guests") or {}
    ha = {h.get("sid"): h.get("state") for h in px.get("ha") or []}
    pve, cl = _online(px), px.get("cluster") or {}
    find = Finder(guests, configs, sta)
    ips = {g["vmid"]: ip for ip, g in find.by_ip.items()}
    last: dict[str, float] = {}
    for b in backups or []:
        last[str(b.get("id"))] = max(last.get(str(b.get("id")), 0), b.get("last") or 0)

    root = None
    if len(pve) > 1:
        root, up = "cluster", sum(pve.values())
        quorate = bool(cl.get("quorate"))
        mgr = px.get("ha_manager") or {}
        nodes.append(_node(root, "cluster", cl.get("name") or "Cluster", model=f"{up}/{len(pve)} nodes",
                           state="quorate" if quorate else "not quorate", health="ok" if quorate else "crit",
                           leds=list(pve.values()), open={"view": "compute", "label": "Open in Proxmox"},
                           info=[["Nodes online", f"{up} of {len(pve)}"], ["HA master", mgr.get("master")],
                                 ["HA services", len(ha)], ["Fencing", mgr.get("fencing")]]))
    for n in px.get("nodes") or []:
        if not n.get("name"):
            continue
        nid = f"pve:{n['name']}"
        nodes.append(_pve_node(n, nid, root))
        if root:
            edges.append(_edge(root, nid, status="ok" if pve[n["name"]] else "down"))
    gid = {}
    replicas: dict[int, list[str]] = {}
    for r in px.get("replication") or []:
        if r.get("target"):
            replicas.setdefault(r.get("guest"), []).append(r["target"])
    for g in sorted(guests, key=lambda x: x.get("vmid") or 0):
        parent = f"pve:{g.get('node')}" if g.get("node") in pve else None
        nid = gid[g.get("vmid")] = f"guest:{g.get('vmid')}"
        x = _guest_node(g, nid, parent, ha, ips.get(g.get("vmid")))
        x["info"].append(["Replicated to", ", ".join(sorted(replicas.get(g.get("vmid"), []))) or "nowhere"])
        if backups is not None:
            ts = last.get(str(g.get("vmid")))
            x["info"].append(["Last backup", ts, "ago"] if ts else ["Last backup", "not in PBS"])
        nodes.append(x)
        if parent:
            edges.append(_edge(parent, nid, f"{'VM' if g.get('type') == 'VM' else 'CT'} {g.get('vmid')}"))

    total, hosts = 0, {}
    for i, inst in enumerate(docker or []):
        conf = (docker_hosts or [])[i] if i < len(docker_hosts or []) else {}
        name = str(inst.get("name") or conf.get("host") or "Docker")
        g = find.guest(conf.get("guest"), conf.get("host"), name)
        nid = gid[g["vmid"]] if g else f"docker:{i}"
        if not g:
            nodes.append(_node(nid, "docker", name, model="Docker host", network=DOCKER,
                               open={"view": "containers", "label": "Open in Containers"}))
            notes.append(f"Docker host {name}: no matching VM or CT found, so it stands on its own. "
                         "Set `guest:` for it under `portainer:` in config.yaml.")
        hosts[name] = nid
        if inst.get("error"):
            continue                                       # already an alert
        unexpected = int(inst.get("hidden") or 0) - int(conf.get("expected_hidden") or 0)
        if unexpected > 0:
            notes.append(f"{name}: Portainer counts {plural(unexpected, 'more container')} than its user may see. "
                         "Give that user access to them in Portainer (Access control) to show them here, "
                         "or set `expected_hidden:` for this host under `portainer:` if that's on purpose.")
        for host in inst.get("hosts") or []:
            stacks: dict[str, list[dict]] = {}
            for c in host.get("containers") or []:
                stacks.setdefault(c.get("stack") or "", []).append(c)
            for stack, rows in sorted(stacks.items(), key=lambda s: (not s[0], s[0])):
                total += len(rows)
                bad = [c for c in rows if c.get("state") in UNSCHEDULED or "unhealthy" in str(c.get("status") or "")]
                groups.append(_group(
                    f"grp:{nid}:{i}:{host.get('endpoint')}:{stack}", nid, stack or "no stack", DOCKER, "container",
                    [{"name": c.get("name") or "?", "bad": c in bad,
                      "detail": " · ".join(str(v) for v in (c.get("status"), c.get("image")) if v)} for c in rows],
                    len(bad)))

    mapped = []
    for a in alerts or []:
        text = str(a.get("text") or "")
        if a.get("source") in ("docker", "portainer"):
            mapped.append((a, next((nid for name, nid in hosts.items() if text.startswith(f"{name}:")), None)))
        elif a.get("source") == "proxmox" and not text.startswith("Storage "):
            mapped.append((a, root if "quorate" in text else _alert_target(text, nodes, gid)))
    parts = [plural(len(pve), "node"), plural(len(guests), "guest")] + ([plural(total, "container")] if total else [])
    return _finish(nodes, edges, groups, [(VM, 0), (LXC, 3), (DOCKER, 6)], "kind", mapped, notes, " · ".join(parts))


# ---------------------------------------------------------------- storage
def mounts_config(raw: object) -> dict[str, list[str]]:
    """topology.nas_mounts from config.yaml: {guest name or ID: [share, ...]} (one share may be a plain string)."""
    if not isinstance(raw, dict):
        return {}
    return {str(k): [str(s) for s in (v if isinstance(v, list) else [v]) if s] for k, v in raw.items()}


def storage(px: dict, *, nas: dict | None = None, nas_host: str | None = None, pbs: dict | None = None,
            pbs_host: str | None = None, mounts: dict[str, list[str]] | None = None, sta: list[dict] | None = None,
            alerts: list[dict] | None = None, now: float | None = None) -> dict:
    nodes, edges, groups, notes = [], [], [], []
    now = now or time.time()
    guests, configs = px.get("guests") or [], px.get("_guests") or {}
    defs = {d.get("storage"): d for d in px.get("_storages") or []}
    ha = {h.get("sid"): h.get("state") for h in px.get("ha") or []}
    pve, rows = _online(px), px.get("storage") or []
    find = Finder(guests, configs, sta)
    gname = {g.get("vmid"): g.get("name") or str(g.get("vmid")) for g in guests}
    shown: dict[tuple[str, str | None], str] = {}          # (storage, node or None when shared) -> node id

    def card(nid: str, name: str, parent: str | None, used, total, kind: str, what: str, up: bool = True, **kw) -> dict:
        pct = _pct(used, total)
        health = "crit" if not up else "crit" if (pct or 0) >= 95 else "warn" if (pct or 0) >= 85 else "ok"
        n = _node(nid, "storage", name, parent=parent, network=kind, usage=pct, health=health,
                  state="available" if up else "not available",
                  model=f"{what} · {_pct_text(used, total)}" if pct is not None else what,
                  info=[["Type", what], ["Used", [used, total], "of"] if total else None, *kw.pop("info", [])], **kw)
        nodes.append(n)
        return n

    # 1. The NAS, and any other file server a Proxmox storage points to
    servers: dict[str, str] = {}

    def server(host: str | None) -> str:
        own = nas_host and (host in (None, nas_host) or (
            find.names.get(host) and _plain(find.names[host]) == _plain(find.names.get(nas_host))))
        key = nas_host if own else host or "?"
        if key in servers:
            return servers[key]
        nid = servers[key] = f"nas:{key}"
        name = find.names.get(key) or ("NAS" if own or key == "?" else f"File server {key}")
        n = _node(nid, T.NAS, name, ip=None if key == "?" else key, state="online")
        pools = (nas or {}).get("pools") or [] if own else []
        if pools:
            cap, use = sum(p.get("capacity") or 0 for p in pools), sum(p.get("usage") or 0 for p in pools)
            raid = [r for p in pools for r in p.get("raid") or []]
            level = str(raid[0].get("level") or "").upper().replace("RAID", "RAID ") if raid else ""
            lose = raid[0].get("can_lose") if raid else None
            disks = [d for d in nas.get("disks") or [] if not d.get("cache")]
            cache = len(nas.get("disks") or []) - len(disks)
            fine = all(str(p.get("status")).lower() == "fullyoperational" for p in pools)
            n.update(usage=_pct(use, cap), model=" · ".join(x for x in (level, _pct_text(use, cap)) if x),
                     health="ok" if fine else "crit", state="healthy" if fine else str(pools[0].get("status")),
                     open={"view": "drive", "label": "Open in UniFi Drive"},
                     info=[["Used", [use, cap], "of"], ["RAID", level or None], ["Disks", len(disks) or None],
                           ["SSD cache", plural(cache, "SSD") if cache else None],
                           ["Can lose", plural(lose, "disk") if lose is not None else None]])
        nodes.append(n)
        return nid

    if nas:
        server(nas_host)

    # 2. Shared Proxmox storage, one card each
    for sid in sorted({r.get("storage") for r in rows if r.get("shared") and r.get("storage")}):
        mine = [r for r in rows if r.get("storage") == sid]
        d, r = defs.get(sid) or {}, next((x for x in mine if x.get("status") == "available"), mine[0])
        plugin = d.get("type") or r.get("plugin")
        if plugin == "pbs":
            continue                                       # drawn as the backup server itself
        parent = server(d.get("server")) if plugin in NET_PLUGINS else None
        what = PLUGINS.get(plugin, str(plugin or "Shared"))
        off = [x.get("node") for x in mine if x.get("status") != "available" and pve.get(x.get("node"))]
        nid = shown[(sid, None)] = f"st:{sid}"
        card(nid, sid, parent, r.get("disk"), r.get("maxdisk"), SHARED, what, not off,
             info=[["Holds", (d.get("content") or "").replace(",", ", ") or None],
                   ["Not available on", ", ".join(sorted(map(str, off))) or None]],
             open={"view": "compute", "label": "Open in Proxmox"})
        if parent:
            edges.append(_edge(parent, nid, what, status="down" if off else "ok"))
        users = [x for x in mine if x.get("node")]
        groups.append(_group(f"grp:{nid}:nodes", nid, "Proxmox nodes", SHARED, "node",
                             [{"name": x["node"], "detail": str(x.get("status") or ""),
                               "bad": x.get("status") != "available"} for x in users], len(off)))

    # 3. Guests that mount NAS shares themselves; the backup server is usually one of them
    mounts = dict(mounts or {})
    pbs_guest = find.guest(pbs_host) if pbs_host else None
    pbs_id = None
    for key, shares in mounts.items():
        g = find.guest(key)
        if not g:
            notes.append(f"topology.nas_mounts: no VM or CT called {key}.")
            continue
        is_pbs = bool(pbs and pbs_guest and g is pbs_guest)
        nid, parent = f"guest:{g['vmid']}", server(nas_host)
        x = _guest_node(g, nid, parent, ha)
        if is_pbs:
            pbs_id = nid
            x.update(type=T.BACKUP, network=BACKUPS)
        nodes.append(x)
        edges.append(_edge(parent, nid, shares[0] if len(shares) == 1 else plural(len(shares), "share")))
        if len(shares) > 1:
            groups.append(_group(f"grp:{nid}:shares", nid, "NAS shares", SHARED, "share",
                                 [{"name": s, "detail": "from topology.nas_mounts"} for s in shares]))
    if pbs:
        if not pbs_id:
            if pbs_guest:
                pbs_id = f"guest:{pbs_guest['vmid']}"
                nodes.append({**_guest_node(pbs_guest, pbs_id, None, ha), "type": T.BACKUP, "network": BACKUPS})
                notes.append("If the backup server keeps its datastore on the NAS, add it to `topology.nas_mounts` "
                             "in config.yaml and it is drawn under the NAS.")
            else:
                pbs_id = "pbs"
                nodes.append(_node(pbs_id, T.BACKUP, "Backup server", network=BACKUPS, ip=pbs_host))
        x = next(n for n in nodes if n["id"] == pbs_id)
        x["open"] = {"view": "backups", "label": "Open in Backups"}
        used_as = sorted(str(s) for s, d in defs.items() if d.get("type") == "pbs")
        x["info"].append(["Proxmox storage", ", ".join(used_as) or None])
        for d in pbs.get("datastores") or []:
            nid = f"ds:{d.get('store')}"
            kept = [b for b in pbs.get("backups") or [] if b.get("store") == d.get("store")]
            card(nid, d.get("store") or "?", pbs_id, d.get("used"), d.get("total"), BACKUPS, "Datastore",
                 not d.get("error"), info=[["Measured against", QUOTA.get(d.get("quota"))]],
                 open={"view": "backups", "label": "Open in Backups"})
            edges.append(_edge(pbs_id, nid, "datastore", status="down" if d.get("error") else "ok"))
            if kept:
                groups.append(_group(f"grp:{nid}:backups", nid, "Backups", BACKUPS, "guest", [
                    {"name": gname.get(T._int(b.get("id"))) or f"{b.get('type')}/{b.get('id')}",
                     "detail": f"{b.get('count') or 0} kept", "time": b.get("last") or None} for b in kept]))

    # 4. Local storage per node, with the guest disks on it
    disks: dict[tuple[str, str | None], list[dict]] = {}
    shared_ids = {s for s, _ in shown}
    unread = 0
    for g in guests:
        conf = configs.get(g.get("vmid"))
        if conf is None:
            unread += 1
            continue
        for d in conf.get("disks") or []:
            where = (d.get("storage"), None if d.get("storage") in shared_ids else g.get("node"))
            disks.setdefault(where, []).append({"name": gname[g["vmid"]], "detail": " · ".join(
                x for x in (d.get("key"), d.get("size")) if x), "vmid": g["vmid"]})
    if unread:
        notes.append(f"Proxmox didn't return the disks of {plural(unread, 'guest')} (the token needs VM.Audit).")
    for name in pve:
        n = next(x for x in px["nodes"] if x.get("name") == name)
        pid, spare = f"pve:{name}", []
        nodes.append(_pve_node(n, pid, None))
        local = [r for r in rows if r.get("node") == name and not r.get("shared") and r.get("storage")]
        for r in sorted(local, key=lambda x: x["storage"]):
            what = PLUGINS.get(r.get("plugin"), str(r.get("plugin") or "Storage"))
            up = r.get("status") == "available" or not pve[name]
            here = disks.get((r["storage"], name))
            pct = _pct(r.get("disk"), r.get("maxdisk")) or 0
            if not here and up and pct < 85 and (configs or r.get("plugin") not in ("zfspool", "lvmthin")):
                used = _pct_text(r.get("disk"), r.get("maxdisk"))
                spare.append({"name": r["storage"], "detail": f"{what} · {used} used"})
                continue
            nid = shown[(r["storage"], name)] = f"st:{r['storage']}:{name}"
            card(nid, r["storage"], pid, r.get("disk"), r.get("maxdisk"), LOCAL, what, up,
                 open={"view": "compute", "label": "Open in Proxmox"})
            edges.append(_edge(pid, nid, status="ok" if up else "down"))
        if spare:
            groups.append(_group(f"grp:{pid}:spare", pid, "Other storage", LOCAL, "storage", spare))
    for where, rows_ in disks.items():
        if where in shown:
            kind = LOCAL if where[1] else SHARED
            groups.append(_group(f"grp:{shown[where]}:disks", shown[where], "Guest disks", kind, "disk", rows_))

    # 5. Replication: one line per pair of nodes, both directions together
    pairs: dict[tuple[str, str], list[dict]] = {}
    home = {g.get("vmid"): g.get("node") for g in guests}
    for j in px.get("replication") or []:
        a, b = home.get(j.get("guest")), j.get("target")
        ids = [d.get("storage") for d in (configs.get(j.get("guest")) or {}).get("disks") or []]
        ids += [r.get("storage") for r in rows if r.get("node") == a and r.get("plugin") == "zfspool"]
        ends = next(((shown[(s, a)], shown[(s, b)]) for s in ids if (s, a) in shown and (s, b) in shown), None)
        if ends and a != b:
            pairs.setdefault(tuple(sorted(ends)), []).append({**j, "from": a})
    for (a, b), jobs in sorted(pairs.items()):
        bad = [j for j in jobs if j.get("fail_count")]
        synced = [j["last_sync"] for j in jobs if j.get("last_sync")]
        edges.append(_edge(a, b, "REPL FAILING" if bad else f"repl ×{len(jobs)}", extra=True, kind="repl",
                           status="blocked" if bad else "ok", title="Replication",
                           state="failing" if bad else "in sync",
                           info=[["Jobs", len(jobs)], ["Oldest sync", min(synced), "ago"] if synced else None,
                                 ["Failing", ", ".join(sorted({gname.get(j.get("guest"), "?") for j in bad})) or None],
                                 ["Guests", ", ".join(sorted({gname.get(j.get("guest"), "?") for j in jobs}))]]))

    mapped = []
    first_nas = next(iter(servers.values()), None)
    for a in alerts or []:
        text, source = str(a.get("text") or ""), a.get("source")
        if source == "unas":
            mapped.append((a, first_nas))
        elif source == "pbs":
            m = re.match(r"Datastore (\S+) ", text)
            mapped.append((a, f"ds:{m.group(1)}" if m else pbs_id))
        elif source == "proxmox" and text.startswith("Storage "):
            m = re.match(r"Storage (\S+) on (\S+) ", text)
            mapped.append((a, (shown.get((m.group(1), m.group(2))) or shown.get((m.group(1), None))) if m else None))
        elif source == "proxmox" and text.startswith("Replication "):
            mapped.append((a, None))
        elif source == "proxmox" and text.startswith("Node "):
            mapped.append((a, _alert_target(text, nodes, {})))
    known = {n["id"] for n in nodes}
    mapped = [(a, nid if nid in known else None) for a, nid in mapped]
    cards = sum(n["type"] == "storage" for n in nodes)
    count = sum(len(v) for v in disks.values())
    parts = [plural(cards, "storage"), plural(count, "guest disk")]
    if px.get("replication"):
        parts.append(plural(len(px["replication"]), "replication job"))
    filters = [(SHARED, 1), (LOCAL, 2), (BACKUPS, 5)]
    return _finish(nodes, edges, groups, filters, "kind", mapped, notes, " · ".join(parts))
