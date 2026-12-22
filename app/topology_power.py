"""The Power layer of the Topology page: mains -> UPS -> what is plugged into it -> what that feeds over PoE.

Built from the Network layer (devices, PoE draw per port) and the UPS data (UniFi or NUT). An outlet named like a
device in UniFi is matched by itself; anything else, and every UPS Labsight can't read, comes from config.yaml:

topology:
  power:
    Rack UPS: { 1: Gateway, 2: Core Switch }     # a UniFi UPS: outlet number -> device name
    Server UPS: [pve1, pve2, pve3]               # any other UPS, by its name under nut:"""

from __future__ import annotations

from . import topology as T
from .topology_layers import _edge, _finish, _group, _node, _plain, plural

BATTERY, SURGE, POE, UNKNOWN = "Battery", "Surge only", "PoE", "Not known"
MAINS_POWERED = (T.GATEWAY, T.SWITCH, T.AP, T.PROXMOX, T.NAS, T.PC, T.SERVER)


def power_config(raw: object) -> dict[str, list[tuple[int | None, str]]]:
    """{ups name: [(outlet or None, device name)]}"""
    out: dict[str, list[tuple[int | None, str]]] = {}
    for name, feeds in raw.items() if isinstance(raw, dict) else ():
        if isinstance(feeds, dict):
            out[str(name)] = [(T._int(k), str(v)) for k, v in feeds.items() if v]
        elif isinstance(feeds, list):
            out[str(name)] = [(None, str(v)) for v in feeds if v]
    return out


def _watts(w: float) -> str:
    return f"{w:.1f}".rstrip("0").rstrip(".") + " W"


def build(net: dict, ups: list[dict] | None, config: dict | None = None, alerts: list[dict] | None = None) -> dict:
    """net: topology.build() of the network layer; ups: UPS records from UniFi and NUT; config: power_config()."""
    devices = {n["id"]: n for n in net.get("nodes") or [] if n["type"] not in (T.UPS, T.BACKUP)}
    by_name = {_plain(n["name"]): n for n in devices.values()}
    conf = {_plain(k): (k, v) for k, v in (config or {}).items()}
    nodes, edges, groups, notes = [], [], [], []
    placed: set[str] = set()
    root = "mains"
    nodes.append(_node(root, "mains", "Mains", state="on"))

    def place(dev: dict, parent: str, text: str, how: str) -> None:
        placed.add(dev["id"])
        nodes.append({**dev, "parent": parent, "network": how, "unifi": dev.get("unifi", False),
                      "info": dev.get("info") or [["Powered by", how]], "meters": None})
        edges.append(_edge(parent, dev["id"], text, kind="wired" if how != SURGE else "virtual",
                           status="down" if dev.get("health") == "crit" else "ok"))

    def feed(uid: str, name: str, text: str, how: str) -> None:
        dev = by_name.get(_plain(name))
        if dev and dev["id"] in placed:
            notes.append(f"{name} is listed on more than one outlet; only the first is drawn.")
            return
        if not dev:                                          # something UniFi doesn't know: a modem, a lamp
            dev = _node(f"plug:{_plain(name)}", T.DEVICE, name, state="plugged in")
        place(dev, uid, text, how)

    seen = set()
    for u in ups or []:
        name, key = str(u.get("name") or "UPS"), _plain(u.get("name"))
        seen.add(key)
        uid, on_bat = f"ups:{key}", bool(u.get("on_battery"))
        runtime, pct, load = u.get("runtime_s"), u.get("battery_pct"), u.get("load_w")
        mins = f"{round(runtime / 60)} min" if isinstance(runtime, (int, float)) else None
        nodes.append(_node(
            uid, T.UPS, name, parent=root, ip=u.get("ip"), network=BATTERY, battery=pct,
            model=" · ".join(x for x in (f"{pct:g}%" if isinstance(pct, (int, float)) else None, mins) if x) or None,
            state="offline" if not u.get("online", True) else "on battery" if on_bat else "on mains",
            health="crit" if not u.get("online", True) else "warn" if on_bat else "ok",
            open={"view": "network",
                  "label": "Open the UPS card" if u.get("via") == "nut" else "Open in UniFi Network"},
            info=[["Battery", f"{pct:g}%" if isinstance(pct, (int, float)) else None], ["Runtime left", mins],
                  ["Load", f"{load:g} W of {u['budget_w']:g} W" if load is not None and u.get("budget_w") else None],
                  ["Input", f"{u['input_v']:g} V" if u.get("input_v") else None],
                  ["Last self-test", u.get("last_self_test"), "ago"] if u.get("last_self_test") else None]))
        edges.append(_edge(root, uid, _watts(load) if load is not None else "", status="down" if on_bat else "ok"))
        wanted = {o: d for o, d in conf.get(key, ("", []))[1] if o is not None}
        free = []
        for o in u.get("outlets") or []:
            how = BATTERY if o.get("battery") else SURGE
            name_ = wanted.pop(o.get("index"), None) or (o["name"] if _plain(o.get("name")) in by_name else None)
            if name_:
                feed(uid, name_, f"outlet {o.get('index')}{'' if o.get('on') else chr(10) + 'OFF'}", how)
            else:
                free.append({"name": o.get("name") or f"Outlet {o.get('index')}",
                             "detail": f"{how.lower()} · {'on' if o.get('on') else 'off'}"})
        for o, d in wanted.items():
            notes.append(f"topology.power: {u.get('name')} has no outlet {o} (for {d}).")
        for o, d in conf.get(key, ("", []))[1]:
            if o is None:
                feed(uid, d, "", BATTERY)
        if free:
            groups.append(_group(f"grp:{uid}:free", uid, "Other outlets", UNKNOWN, "outlet", free))
    for key, (name, feeds) in conf.items():
        if key in seen:
            continue
        uid = f"ups:{key}"
        nodes.append(_node(uid, T.UPS, name, parent=root, network=BATTERY, model="not monitored", state="not monitored",
                           health="off",
                           info=[["Battery and load", "Labsight can't read this UPS (see nut: in config.yaml)"]]))
        edges.append(_edge(root, uid))
        for o, d in feeds:
            feed(uid, d, f"outlet {o}" if o is not None else "", BATTERY)

    # PoE: a powered device hangs under the switch that feeds it, unless it has its own outlet.
    poe = {e["target"]: e for e in net.get("edges") or [] if e.get("poe_w") and e["target"] in devices}
    for tid in poe:
        chain, cur = [], tid
        while cur in poe and cur not in placed and cur not in chain:
            chain.append(cur)
            cur = poe[cur]["source"]
        if cur not in devices or cur in chain:
            continue
        if cur not in placed:                                # the switch itself has no known outlet
            place(devices[cur], root, "not on a known UPS", UNKNOWN)
        for d in reversed(chain):
            place(devices[d], poe[d]["source"], f"PoE\n{_watts(poe[d]['poe_w'])}", POE)
    fed = {(e["source"], e["source_port"]) for e in net.get("edges") or []}
    for n in list(nodes):
        rows = [{"name": str(p.get("to") or p["name"]), "detail": f"port {p['idx']} · {_watts(p['poe_w'])}"}
                for p in n.get("ports") or [] if p.get("poe_w") and (n["id"], p["idx"]) not in fed]
        if rows:
            groups.append(_group(f"grp:{n['id']}:poe", n["id"], "PoE devices", POE, "device", rows))

    rest = [n for n in devices.values() if n["id"] not in placed and n["type"] in MAINS_POWERED]
    if rest:
        groups.append(_group("grp:mains:rest", root, "Not on a UPS" if conf else "No known UPS", UNKNOWN, "device",
                             [{"name": n["name"], "detail": T.TYPE_LABELS[n["type"]]} for n in rest]))
        if not conf:
            notes.append("Tell Labsight what is plugged in where with `topology.power` in config.yaml.")
    watched = [u for u in ups or [] if u.get("online", True)]
    if watched and all(u.get("on_battery") for u in watched):
        nodes[0].update(state="power cut?", health="crit")

    mapped = []
    for a in alerts or []:
        if a.get("source") == "ups":
            text = _plain(a.get("text"))
            hit = (n["id"] for n in nodes if n["type"] == T.UPS and text.startswith(_plain(n["name"])))
            mapped.append((a, next(hit, None)))
    total = sum(u.get("load_w") or 0 for u in ups or [])
    parts = [f"{sum(n['type'] == T.UPS for n in nodes)} UPS", plural(len(placed), "device")]
    if total:
        parts.append(f"{_watts(total)} measured")
    filters = [(BATTERY, 4), (SURGE, 2), (POE, 3), (UNKNOWN, 7)]
    out = _finish(nodes, edges, groups, filters, "power source", mapped, notes, " · ".join(parts))
    for n in out["nodes"]:                                   # already listed on the Network layer
        if n["health"] == "crit" and n["type"] not in (T.UPS, "mains"):
            out["problems"].append({"level": "crit", "node": n["id"], "text": f"{n['name']} is {n['state']}"})
    return out
