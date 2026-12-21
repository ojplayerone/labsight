"""Network topology for Infrastructure -> Topology: {nodes, edges, groups, legend, problems, notes}.

Pure functions, no I/O. Input is what Labsight already polls:
- UniFi classic `stat/device` (uplink, port_table, lldp_table) and `stat/sta` (clients), reduced here by
  `trim_devices` / `trim_clients` to the few fields used (the raw records also hold keys and settings);
- the UniFi Integration API result (state, firmware, CPU/memory, port limits, networks, Wi-Fi);
- Proxmox node names and IPs, to recognise the nodes among the wired clients.

The classic endpoints are undocumented, so everything is optional: a missing field costs that detail
(and adds a line to `notes`), never the page."""

from __future__ import annotations

import re
from collections.abc import Iterable
from urllib.parse import urlsplit

GATEWAY, SWITCH, AP, UPS, DEVICE = "gateway", "switch", "ap", "ups", "device"
PROXMOX, NAS, BACKUP, PC, SERVER = "proxmox", "nas", "backup", "pc", "server"
TYPE_LABELS = {GATEWAY: "Gateway", SWITCH: "Switch", AP: "Access point", PROXMOX: "Proxmox node", NAS: "NAS",
               BACKUP: "Backup server", SERVER: "Server", PC: "PC", UPS: "UPS", DEVICE: "Other device",
               "cluster": "Cluster", "vm": "VM", "ct": "CT (LXC)", "docker": "Docker host", "storage": "Storage",
               "mains": "Mains"}
ENDPOINT_TYPES = (PROXMOX, NAS, BACKUP, PC, SERVER)
VLAN_COLOURS = 8                       # --topo-v0 … --topo-v7 in app.css
BLOCKED = {"blocking", "discarding", "broken"}
MEDIA_MAX = {"FE": 100, "GE": 1000, "SFP": 1000, "2P5GE": 2500, "5GE": 5000, "10GE": 10000, "SFP+": 10000,
             "SFP28": 25000}

_NAS_RE = re.compile(r"\b(unas|nas|truenas|synology|diskstation|qnap)\b", re.I)
_PC_RE = re.compile(r"\b(pc|desktop|workstation|imac)\b", re.I)
_LLDP_PORT = re.compile(r"^(?:port\s*|0/|eth)?(\d{1,2})$", re.I)


# ---------------------------------------------------------------- small helpers
def _d(v: object) -> dict:
    return v if isinstance(v, dict) else {}


def _rows(v: object) -> list[dict]:
    return [x for x in v if isinstance(x, dict)] if isinstance(v, list) else []


def _num(v: object) -> float | int | None:
    """A number, also when UniFi sends it as text ("5.23"); None for anything else."""
    if isinstance(v, bool):
        return None
    if isinstance(v, (int, float)):
        return v
    if isinstance(v, str):
        try:
            return float(v)
        except ValueError:
            return None
    return None


def _int(v: object) -> int | None:
    n = _num(v)
    return int(n) if n is not None else None


def _mac(v: object) -> str | None:
    s = str(v or "").strip().lower().replace("-", ":")
    return s if re.fullmatch(r"(?:[0-9a-f]{2}:){5}[0-9a-f]{2}", s) else None


def _pick(d: dict, *keys: str) -> dict:
    return {k: d[k] for k in keys if d.get(k) is not None}


# ---------------------------------------------------------------- reducing the raw UniFi records
def trim_devices(rows: object) -> list[dict] | None:
    """`stat/device` rows reduced to the topology fields. None when the call gave nothing usable."""
    if not isinstance(rows, list):
        return None
    out = []
    for d in _rows(rows):
        if d.get("adopted") is False:
            continue
        up = "uplink_mac", "ap_mac", "uplink_remote_port", "port_idx", "speed", "max_speed", "type", "up"
        out.append({
            **_pick(d, "mac", "name", "model", "type", "ip", "state", "version", "uptime"),
            "uplink": _pick(_d(d.get("uplink")), *up), "last_uplink": _pick(_d(d.get("last_uplink")), *up),
            "ups": isinstance(d.get("vbms_table"), dict),
            "ports": [_pick(p, "port_idx", "name", "up", "enable", "speed", "poe_power", "stp_state", "is_uplink",
                            "media") for p in _rows(d.get("port_table"))],
            "downlinks": [_pick(x, "mac", "port_idx", "speed") for x in _rows(d.get("downlink_table"))],
            "lldp": [_pick(x, "chassis_id", "local_port_idx", "port_id") for x in _rows(d.get("lldp_table"))],
        })
    return out


def trim_clients(rows: object) -> list[dict] | None:
    """`stat/sta` rows reduced to the topology fields. None when the call gave nothing usable."""
    if not isinstance(rows, list):
        return None
    return [_pick(c, "mac", "name", "hostname", "ip", "last_ip", "is_wired", "sw_mac", "sw_port", "last_uplink_mac",
                  "last_uplink_remote_port", "gw_mac", "ap_mac", "essid", "network", "vlan", "signal",
                  "wired_rate_mbps") for c in _rows(rows)]


# ---------------------------------------------------------------- classification
def device_type(classic: dict, integ: dict) -> str:
    model = f"{classic.get('model') or ''} {integ.get('model') or ''}".upper()
    kind = str(classic.get("type") or "").lower()
    feats = integ.get("features") or []
    if classic.get("ups") or re.search(r"\bUPS\b|^USWDA", model):
        return UPS
    if kind in ("udm", "ugw", "uxg", "ucg") or re.search(r"\b(UDM|UCG|UXG|UDR|UDW)|DREAM|GATEWAY", model):
        return GATEWAY
    if re.search(r"\bE?UNAS\b", model):
        return NAS
    if kind == "uap" or "accessPoint" in feats:
        return AP
    if kind == "usw" or "switching" in feats:
        return SWITCH
    return DEVICE


def host_of(url: object) -> str | None:
    try:
        return urlsplit(str(url or "")).hostname
    except ValueError:
        return None


def _match_endpoint(c: dict, pve: list[dict], hosts: dict[str, str], wanted: dict[str, str]) -> tuple | None:
    """(key, type, name, certain) when a wired client is one of the known machines, else None."""
    ips = {c.get("ip"), c.get("last_ip")} - {None}
    names = {str(c.get(k)).strip() for k in ("name", "hostname") if c.get(k)}
    low = {n.lower() for n in names}
    label = str(c.get("name") or c.get("hostname") or c.get("ip") or c.get("mac") or "?").strip()
    # The two links of one machine can be named "Big NAS 4" and "Big-NAS-4": ignore case and punctuation.
    same = re.sub(r"[\W_]+", "", label.lower()) or label
    for n in pve:
        if (n.get("ip") and n["ip"] in ips) or str(n.get("name") or "").lower() in low:
            return f"pve:{n['name']}", PROXMOX, n["name"], True
    for want, typ in wanted.items():
        if want.lower() in low or want in ips:
            return f"cfg:{want.lower()}", typ, label, True
    for typ, host in hosts.items():
        if host and (host in ips or host.lower() in low):
            # A NAS found by address and its second link (same name, other address) are one machine.
            return (f"name:{same}" if typ == NAS else f"host:{typ}"), typ, label, True
    if any(_NAS_RE.search(n) for n in names):
        return f"name:{same}", NAS, label, False
    if any(_PC_RE.search(n) for n in names):
        return f"name:{same}", PC, label, False
    return None


def endpoint_config(raw: object) -> dict[str, str]:
    """unifi.topology.endpoints from config.yaml: {client name or IP: type}, or a plain list (type server)."""
    if isinstance(raw, dict):
        return {str(k): (v if v in ENDPOINT_TYPES else SERVER) for k, v in raw.items()}
    if isinstance(raw, list):
        return {str(k): SERVER for k in raw if isinstance(k, (str, int))}
    return {}


# ---------------------------------------------------------------- links
def _limit(*ends: float | int | None) -> tuple[float | int | None, bool]:
    known = [e for e in ends if e]
    return (min(known) if known else None), len(known) == len(ends)


def link_status(speed, max_a, max_b, *, up=True, stp=(), strict=False) -> str:
    """ok | slow | blocked | down. Slow = below what both ends can do; when only one end's limit is known,
    only Fast Ethernet (100M or less) on a faster port counts (never with `strict`)."""
    if not up:
        return "down"
    if any(str(s or "").lower() in BLOCKED for s in stp):
        return "blocked"
    limit, both = _limit(max_a, max_b)
    if speed and limit and speed < limit and (both or (not strict and speed <= 100)):
        return "slow"
    return "ok"


def speed_text(mbps) -> str:
    if not mbps:
        return "unknown speed"
    return f"{mbps / 1000:g}G" if mbps >= 1000 else f"{mbps:g}M"


def _ports(classic: dict, integ: dict) -> list[dict]:
    ci = {p.get("port_idx"): p for p in classic.get("ports") or [] if _int(p.get("port_idx")) is not None}
    ii = {p.get("idx"): p for p in _rows(integ.get("ports")) if _int(p.get("idx")) is not None}
    out = []
    for idx in sorted(set(ci) | set(ii)):
        c, i = ci.get(idx) or {}, ii.get(idx) or {}
        up = bool(c["up"]) if "up" in c else i.get("state") == "UP"
        poe = _num(c.get("poe_power"))
        out.append({"idx": idx, "name": c.get("name") or f"Port {idx}", "up": up,
                    "speed": (_int(c.get("speed")) or _int(i.get("speed"))) if up else None,
                    "max": _int(i.get("max")) or MEDIA_MAX.get(str(c.get("media") or "").upper()),
                    "poe_w": round(poe, 1) if poe else None, "connector": i.get("connector") or c.get("media"),
                    "stp": (str(c.get("stp_state") or "").lower() or None) if up else None,
                    "uplink": bool(c.get("is_uplink")), "to": None})
    return out


class _Graph:
    def __init__(self) -> None:
        self.nodes: dict[str, dict] = {}
        self.edges: list[dict] = []
        self.by_mac: dict[str, str] = {}

    def port(self, node_id: str | None, idx: int | None) -> dict:
        ports = (self.nodes.get(node_id or "") or {}).get("ports") or []
        return next((p for p in ports if idx is not None and p["idx"] == idx), {})

    def link(self, a: str, b: str, pa: int | None, pb: int | None, *, speed=None, kind="wired", max_b=None,
             extra=False, up=True) -> dict:
        """Add an edge a (parent side) -> b, taking speed, PoE, STP and limits from both port tables."""
        A, B = self.port(a, pa), self.port(b, pb)
        speed = _int(speed) or A.get("speed") or B.get("speed")
        max_a, max_b = A.get("max"), B.get("max") or _int(max_b)
        status = "ok" if up else "down"
        if kind == "wired":
            status = link_status(speed, max_a, max_b, up=up, stp=(A.get("stp"), B.get("stp")),
                                 strict=self.nodes[b]["type"] == UPS)
        e = {"id": f"e:{a}:{pa or '-'}:{b}:{pb or '-'}", "source": a, "target": b, "source_port": pa,
             "target_port": pb, "speed": speed if up else None, "max": _limit(max_a, max_b)[0],
             "poe_w": A.get("poe_w") or None, "kind": kind, "extra": extra, "status": status}
        self.edges.append(e)
        for p, other in ((A, b), (B, a)):
            if p:
                p["to"] = self.nodes[other]["name"]
        return e

    def between(self, a: str, b: str) -> Iterable[dict]:
        return (e for e in self.edges if {e["source"], e["target"]} == {a, b})


def _end(e: dict, node: str) -> str:
    return "source_port" if e["source"] == node else "target_port"


def _uplink(classic: dict, integ: dict, g: _Graph, down: dict, sta: dict, names: dict) -> dict | None:
    """Where a device hangs: its uplink, its last known uplink, the parent's downlink table, the client list
    or the Integration API, in that order."""
    mac = _mac(classic.get("mac")) or _mac(integ.get("mac"))
    me = g.by_mac.get(mac or "")
    for key in ("uplink", "last_uplink"):
        u = classic.get(key) or {}
        for m in ("uplink_mac", "ap_mac"):
            parent = g.by_mac.get(_mac(u.get(m)) or "")
            if parent and parent != me:
                return {"parent": parent, "pa": _int(u.get("uplink_remote_port")), "pb": _int(u.get("port_idx")),
                        "speed": u.get("speed"), "max": u.get("max_speed"),
                        "kind": "wireless" if u.get("type") == "wireless" else "wired"}
    if mac in down and down[mac]["parent"] != me:
        return down[mac]
    c = sta.get(mac or "") or {}
    parent = g.by_mac.get(_mac(c.get("sw_mac")) or "")
    if parent and parent != me:
        return {"parent": parent, "pa": _int(c.get("sw_port")), "pb": None, "speed": c.get("wired_rate_mbps"),
                "max": None, "kind": "wired"}
    parent = names.get(integ.get("uplink_to"))
    if parent and parent != me:
        return {"parent": parent, "pa": None, "pb": None, "speed": None, "max": None, "kind": "wired"}
    return None


# ---------------------------------------------------------------- the graph
def build(uf: dict, raw: dict | None = None, *, pve: list[dict] | None = None, hosts: dict | None = None,
          endpoints: dict[str, str] | None = None, guests: list[dict] | None = None,
          alerts: list[dict] | None = None) -> dict:
    """uf: the UniFi source data; raw: {"devices": trim_devices(), "clients": trim_clients()};
    pve: [{name, ip, status}]; hosts: {"nas": host, "backup": host}; endpoints: endpoint_config();
    guests: running guests as [{name, node, macs}], to explain a client count that is lower than the guest count."""
    raw, notes = raw or {}, []
    classic_rows, sta_rows = raw.get("devices"), raw.get("clients")
    if classic_rows is None:
        notes.append("UniFi didn't return its port details, so port numbers, PoE and STP are missing.")
    if sta_rows is None:
        notes.append("UniFi didn't return its client details, so clients aren't split by Wi-Fi network or port.")
    g = _Graph()

    # 1. UniFi devices (Integration API, enriched with the classic record of the same MAC)
    classic_by_mac = {_mac(d.get("mac")): d for d in classic_rows or [] if _mac(d.get("mac"))}
    pairs, used = [], set()
    for i in _rows(uf.get("devices")):
        m = _mac(i.get("mac"))
        pairs.append((classic_by_mac.get(m) or {}, i))
        used.add(m)
    pairs += [(d, {}) for m, d in classic_by_mac.items() if m not in used]
    src: dict[str, tuple[dict, dict]] = {}
    for c, i in pairs:
        mac = _mac(c.get("mac")) or _mac(i.get("mac"))
        nid = f"dev:{mac or i.get('id') or i.get('name')}"
        if "state" in i:
            online, state = i["state"] in ("ONLINE", None), str(i["state"] or "ONLINE").lower()
        else:
            online = c.get("state") == 1
            state = "online" if online else "offline"
        g.nodes[nid] = {
            "id": nid, "type": device_type(c, i), "state": state, "parent": None,
            "health": "ok" if online else "crit" if state in ("offline", "disconnected") else "warn",
            "name": str(i.get("name") or c.get("name") or i.get("model") or c.get("model") or "?").strip(),
            "model": i.get("model") or c.get("model"), "ip": i.get("ip") or c.get("ip"), "unifi": True,
            "firmware": i.get("firmware") or c.get("version"), "update": bool(i.get("update")),
            "uptime": i.get("uptime") or c.get("uptime"), "cpu": i.get("cpu"), "mem": i.get("mem"), "vlan": None,
            "ports": _ports(c, i)}
        if mac:
            g.by_mac[mac] = nid
        src[nid] = (c, i)

    names = {n["name"]: n["id"] for n in g.nodes.values()}
    sta = {_mac(c.get("mac")): c for c in sta_rows or [] if _mac(c.get("mac"))}
    down = {_mac(x.get("mac")): {"parent": nid, "pa": _int(x.get("port_idx")), "pb": None, "speed": x.get("speed"),
                                 "max": None, "kind": "wired"}
            for nid, (c, _) in src.items() for x in c.get("downlinks") or [] if _mac(x.get("mac"))}
    gateways = [n for n in g.nodes.values() if n["type"] == GATEWAY]
    root = gateways[0]["id"] if gateways else None

    # 2. The tree
    order = sorted(src, key=lambda n: (list(TYPE_LABELS).index(g.nodes[n]["type"]), g.nodes[n]["name"]))
    ups = {}
    for nid in order:
        if nid == root:
            continue
        u = _uplink(*src[nid], g, down, sta, names)
        if not u:
            notes.append(f"{g.nodes[nid]['name']}: UniFi doesn't say where it is connected.")
            continue
        seen, p = {nid}, u["parent"]                      # never close a loop
        while p and p not in seen:
            seen.add(p)
            p = g.nodes[p]["parent"]
        if p:
            notes.append(f"{g.nodes[nid]['name']}: conflicting uplink data, link not drawn.")
            continue
        g.nodes[nid]["parent"], ups[nid] = u["parent"], u
    for nid, u in sorted(ups.items(), key=lambda x: (x[1]["parent"], x[1]["pa"] or 99)):
        g.link(u["parent"], nid, u["pa"], u["pb"], speed=u["speed"], kind=u["kind"], max_b=u["max"],
               up=g.nodes[nid]["health"] != "crit")

    # 3. Known machines among the wired clients
    nets = {n.get("name"): _int(n.get("vlan")) for n in _rows(uf.get("networks"))}
    vlan_name = {v: k for k, v in nets.items() if v is not None}
    default = next((n.get("name") for n in _rows(uf.get("networks")) if n.get("default")), None)

    def net(c: dict) -> tuple[str | None, int | None]:
        name, vlan = c.get("network"), _int(c.get("vlan"))
        name = name or vlan_name.get(vlan) or (default if not vlan else None)
        return name, nets.get(name, vlan) if name else vlan

    def attach(c: dict) -> tuple[str | None, int | None]:
        if not c.get("is_wired"):
            return g.by_mac.get(_mac(c.get("ap_mac")) or ""), None
        for mk, pk in (("sw_mac", "sw_port"), ("last_uplink_mac", "last_uplink_remote_port"), ("gw_mac", "sw_port")):
            nid = g.by_mac.get(_mac(c.get(mk)) or "")
            if nid:
                return nid, _int(c.get(pk))
        return None, None

    clients = [c for m, c in sta.items() if m not in g.by_mac]
    pve = [n for n in pve or [] if n.get("name")]
    known = [(c, _match_endpoint(c, pve, hosts or {}, endpoints or {})) for c in clients if c.get("is_wired")]
    known = sorted((x for x in known if x[1]), key=lambda x: (x[1][1] != PROXMOX, not x[1][3], x[1][0]))
    hypervisor: dict[tuple, str] = {}                     # (switch, port) -> Proxmox node on it
    taken: set[str] = set()
    for c, (key, typ, name, certain) in known:
        where, port = attach(c)
        if not where:
            continue
        host = hypervisor.get((where, port)) if port is not None else None
        if host and not certain:
            continue                                      # a VM that merely sounds like a NAS or PC
        nid, mac = f"end:{key}", _mac(c.get("mac"))
        network, vlan = net(c)
        if nid not in g.nodes:
            px = next((n for n in pve if n["name"] == name), {}) if typ == PROXMOX else {}
            st = str(px.get("status") or "online")
            g.nodes[nid] = {"id": nid, "type": typ, "name": name, "model": None, "ip": c.get("ip") or c.get("last_ip"),
                            "state": st, "health": "ok" if st == "online" else "crit", "parent": host or where,
                            "unifi": False, "vlan": vlan, "network": network, "ports": []}
        elif any(e["target"] == nid and (e["source"], e["source_port"]) == (host or where, None if host else port)
                 for e in g.edges):
            taken.add(mac)
            continue                                      # a second address on the same cable
        if typ == PROXMOX and port is not None:
            hypervisor[(where, port)] = nid
        first = not any(e["target"] == nid for e in g.edges)
        g.link(host or where, nid, None if host else port, None, extra=not first,
               kind="virtual" if host else "wired", speed=None if host else c.get("wired_rate_mbps"))
        g.by_mac.setdefault(mac, nid)
        taken.add(mac)
    if sta_rows is not None:
        for n in pve:
            if f"end:pve:{n['name']}" not in g.nodes:
                notes.append(f"Proxmox node {n['name']}: not found among UniFi's wired clients.")

    # 4. Links outside the tree (redundant cables, aggregation), from LLDP
    for nid, (c, _) in src.items():
        for x in c.get("lldp") or []:
            peer, pa = g.by_mac.get(_mac(x.get("chassis_id")) or ""), _int(x.get("local_port_idx"))
            if not peer or peer == nid or pa is None:
                continue
            m = _LLDP_PORT.match(str(x.get("port_id") or "").strip())
            pb = int(m.group(1)) if m and g.nodes[peer]["ports"] else None
            same = list(g.between(nid, peer))
            if any(e["kind"] != "wired" or e[_end(e, nid)] == pa for e in same):
                continue
            # The same cable, known so far only from the other end (or without its port here)?
            open_ = [e for e in same if e[_end(e, nid)] is None and (pb is None or e[_end(e, peer)] in (None, pb))]
            if open_:
                old = open_[0]
                g.edges.remove(old)
                ends = {nid: pa, peer: old[_end(old, peer)] or pb}
                g.link(old["source"], old["target"], ends[old["source"]], ends[old["target"]], speed=old["speed"],
                       extra=old["extra"], up=old["status"] != "down")
                continue
            a, b, qa, qb = (peer, nid, pb, pa) if g.nodes[nid]["parent"] == peer else (nid, peer, pa, pb)
            g.link(a, b, qa, qb, extra=True)

    # 5. The other clients, collapsed into groups
    groups: dict[str, dict] = {}

    def put(gid: str, parent: str, kind: str, label: str, port: int | None, row: dict) -> None:
        grp = groups.setdefault(gid, {"id": gid, "parent": parent, "kind": kind, "label": label, "port": port,
                                      "clients": []})
        grp["clients"].append(row)

    lost = 0
    if sta_rows is not None:
        for c in clients:
            if _mac(c.get("mac")) in taken:
                continue
            where, port = attach(c)
            network, vlan = net(c)
            row = {"name": c.get("name") or c.get("hostname") or c.get("mac") or "?",
                   "ip": c.get("ip") or c.get("last_ip"), "network": network, "vlan": vlan,
                   "signal": None if c.get("is_wired") else _int(c.get("signal")), "port": port}
            if not where:
                lost += 1
            elif not c.get("is_wired"):
                ssid = c.get("essid") or "Wi-Fi"
                put(f"grp:{where}:ssid:{ssid}", where, "ssid", ssid, None, row)
            elif (where, port) in hypervisor:
                host = hypervisor[(where, port)]
                put(f"grp:{host}:guests", host, "guests", "VMs & containers", port, row)
            else:
                put(f"grp:{where}:port:{port or 0}", where, "port", f"Port {port}" if port else "Wired", port, row)
        drawn = {n["name"] for n in g.nodes.values() if n["type"] == PROXMOX}
        for x in guests or []:
            macs = {_mac(m) for m in x.get("macs") or []} - {None}
            if x.get("node") in drawn and macs and not macs & set(sta):
                notes.append(f"{x.get('name')} runs on {x['node']}, but UniFi doesn't list it as a client, "
                             "so it isn't in that node's count.")
        if lost:
            notes.append(f"{lost} client{'s' if lost > 1 else ''} without a known access point or switch.")
    for c in _rows(uf.get("client_list")):
        wired_or_wifi = c.get("type") in ("Wired", "Wireless")
        row = {"name": c.get("name") or "?", "ip": c.get("ip"), "network": None, "vlan": None, "signal": None,
               "port": None}
        if not wired_or_wifi and root:
            put(f"grp:{root}:vpn", root, "vpn", "VPN", None, {**row, "network": "VPN"})
        elif wired_or_wifi and sta_rows is None and names.get(c.get("via")):
            wifi = c["type"] == "Wireless"
            put(f"grp:{names[c['via']]}:{'wifi' if wifi else 'wired'}", names[c["via"]], "ssid" if wifi else "port",
                "Wi-Fi" if wifi else "Wired", None, row)

    # 6. Legend: a fixed colour per network, in VLAN order
    vlans = [{"name": n, "vlan": v, "colour": k % VLAN_COLOURS}
             for k, (n, v) in enumerate(sorted(nets.items(), key=lambda x: (x[1] is None, x[1] or 0)))]
    if any(x["kind"] == "vpn" for x in groups.values()) and "VPN" not in nets:
        vlans.append({"name": "VPN", "vlan": None, "colour": len(vlans) % VLAN_COLOURS})
    colour = {v["name"]: v["colour"] for v in vlans}
    for x in groups.values():
        x["clients"].sort(key=lambda r: str(r["name"]).lower())
        x["count"] = len(x["clients"])
        seen_nets = [r["network"] for r in x["clients"] if r["network"]]
        x["networks"] = sorted(set(seen_nets), key=lambda n: (-seen_nets.count(n), n))
        x["colour"] = colour.get(x["networks"][0]) if x["networks"] else None
        p = g.port(x["parent"], x["port"])
        if p and not p["to"]:
            p["to"] = x["clients"][0]["name"] if x["count"] == 1 else f"{x['count']} clients"
    for n in g.nodes.values():
        n["colour"] = colour.get(n.get("network"))
    ssids = [{"name": w.get("name"), "network": w.get("network"), "colour": colour.get(w.get("network"))}
             for w in _rows(uf.get("wifi")) if w.get("enabled") is not False]

    problems = _health(g, alerts or [])
    types = {n["type"] for n in g.nodes.values()}
    return {"nodes": list(g.nodes.values()), "edges": g.edges, "groups": sorted(groups.values(), key=_group_order),
            "legend": {"types": [{"id": t, "label": TYPE_LABELS[t]} for t in TYPE_LABELS if t in types],
                       "networks": vlans, "wifi": ssids},
            "problems": problems, "notes": notes,
            "summary": f"{len(g.nodes)} devices · {sum(x['count'] for x in groups.values())} clients"}


def _group_order(x: dict) -> tuple:
    return x["parent"], x["port"] or 0, x["label"].lower()


def warning_key(e: dict) -> str:
    """Names one link warning, with its state and speed: a hidden warning comes back when either changes."""
    return f"{e['id']}|{e['status']}|{e['speed'] or 0}"


def hide_known(t: dict, hidden: set[str]) -> dict:
    """Takes the link warnings the user has hidden out of the problem list; their links are drawn grey."""
    count = 0
    for e in t["edges"]:
        if e["status"] in ("slow", "blocked"):
            e["key"] = warning_key(e)
            e["muted"] = e["key"] in hidden
            count += e["muted"]
    muted = {e["id"] for e in t["edges"] if e.get("muted")}
    t["problems"] = [p for p in t["problems"] if p.get("edge") not in muted]
    if count:
        many = "s" if count > 1 else ""
        t["notes"].append(f"{count} hidden link warning{many}: click the grey link to show it again.")
    return t


def _health(g: _Graph, alerts: list[dict]) -> list[dict]:
    """Rings from the open alerts, plus the list of problems shown above the map."""
    problems = []
    rank = {"ok": 0, "warn": 1, "crit": 2}
    for n in g.nodes.values():
        pat = re.compile(rf"^(?:node )?{re.escape(n['name'])}(?![\w-])", re.I)
        for a in alerts:
            if a.get("source") in ("unifi", "ups", "proxmox") and pat.search(str(a.get("text") or "")):
                level = {"critical": "crit", "warning": "warn"}.get(a.get("level"), "ok")
                n["health"] = max(n["health"], level, key=rank.get)
        if n["health"] == "crit" and n["state"] != "online":
            problems.append({"level": "crit", "node": n["id"], "text": f"{n['name']} is {n['state']}"})
    drawn = set()
    for e in g.edges:
        a, b = g.nodes[e["source"]], g.nodes[e["target"]]
        for n, p in ((a, e["source_port"]), (b, e["target_port"])):
            drawn.add((n["id"], p))
        if e["status"] == "blocked":
            problems.append({"level": "crit", "node": b["id"], "edge": e["id"],
                             "text": f"{a['name']} to {b['name']}: blocked by spanning tree"})
        elif e["status"] == "slow":
            problems.append({"level": "warn", "node": b["id"], "edge": e["id"],
                             "text": f"{a['name']} to {b['name']}: running at {speed_text(e['speed'])}, "
                                     f"the ports can do {speed_text(e['max'])}"})
    for n in g.nodes.values():
        for p in n["ports"]:
            if p["stp"] in BLOCKED and (n["id"], p["idx"]) not in drawn:
                problems.append({"level": "crit", "node": n["id"],
                                 "text": f"{n['name']} port {p['idx']}: blocked by spanning tree"})
    return sorted(problems, key=lambda x: x["level"] != "crit")
