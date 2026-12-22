"""Topology: tree, port labels, STP, slow links, client grouping and missing data. All records are made up."""
from __future__ import annotations

import asyncio
import copy
import re
from pathlib import Path

import httpx
import pytest
from conftest import PASSWORD
from fastapi.testclient import TestClient

from app import auth, topology
from app.connectors import unifi
from app.main import app

STATIC = Path(__file__).resolve().parents[1] / "app" / "static"
GW, CORE, EDGE, AP = (f"02:00:00:00:00:0{i}" for i in range(1, 5))


def port(idx, speed=1000, **kw):
    return {"port_idx": idx, "up": True, "speed": speed, "stp_state": "forwarding", **kw}


def raw_devices():
    """stat/device rows as UniFi sends them, with extra fields that must not survive."""
    return [
        {"mac": GW, "type": "udm", "name": "gw", "state": 1, "x_authkey": "SECRET", "uplink": {"type": "wire"},
         "port_table": [port(9, 10000, media="SFP+")]},
        {"mac": CORE, "type": "usw", "name": "core", "state": 1,
         "uplink": {"uplink_mac": GW, "uplink_remote_port": 9, "port_idx": 1, "speed": 10000, "type": "wire"},
         "port_table": [port(1, 10000, media="SFP+"), port(2, 100, media="2P5GE", poe_power="6.42"),
                        port(3, 2500, media="2P5GE", poe_power="0.00"), port(4), port(5), port(6)]},
        {"mac": EDGE, "type": "usw", "name": "edge", "state": 1,
         "uplink": {"uplink_mac": CORE, "uplink_remote_port": 2, "port_idx": 5, "speed": 100, "type": "wire"},
         "port_table": [port(1), port(5, 100, media="2P5GE")]},
        {"mac": AP, "type": "uap", "name": "ap", "state": 1,
         "uplink": {"uplink_mac": CORE, "uplink_remote_port": 3, "port_idx": 1, "speed": 2500, "max_speed": 2500,
                    "type": "wire"}},
    ]


def sta(n, name, **kw):
    return {"mac": f"02:00:00:00:01:{n:02x}", "name": name, "ip": f"192.0.2.{n}", "network": "Main", **kw}


def wired(n, name, sw, p, **kw):
    return sta(n, name, is_wired=True, sw_mac=sw, sw_port=p, **kw)


def wifi(n, name, ssid, **kw):
    return sta(n, name, is_wired=False, ap_mac=AP, essid=ssid, signal=-50, **kw)


UF = {"devices": [], "client_list": [], "wifi": [{"name": "home", "enabled": True, "network": "Main"}],
      "networks": [{"name": "Things", "vlan": 20}, {"name": "Main", "vlan": 1, "default": True}]}


def build(devices=None, clients=(), uf=UF, **kw):
    return topology.build(uf, {"devices": topology.trim_devices(raw_devices() if devices is None else devices),
                               "clients": topology.trim_clients(list(clients))}, **kw)


def names(t):
    return {n["id"]: n["name"] for n in t["nodes"]}


def edge(t, a, b):
    n = names(t)
    return next(e for e in t["edges"] if (n[e["source"]], n[e["target"]]) == (a, b))


def node(t, name):
    return next(n for n in t["nodes"] if n["name"] == name)


def test_tree_follows_the_uplinks():
    t = build()
    n = names(t)
    assert {(n[e["source"]], n[e["target"]]) for e in t["edges"]} == {("gw", "core"), ("core", "edge"), ("core", "ap")}
    assert node(t, "gw")["parent"] is None and node(t, "gw")["type"] == "gateway"
    assert [node(t, x)["type"] for x in ("core", "ap")] == ["switch", "ap"]
    assert t["notes"] == []


def test_link_labels_ports_speed_poe():
    e = edge(build(), "core", "edge")
    assert (e["source_port"], e["target_port"], e["speed"], e["poe_w"]) == (2, 5, 100, 6.4)
    assert edge(build(), "core", "ap")["poe_w"] is None            # "0.00" W is not worth a label


def test_slow_link_is_reported():
    t = build()
    assert edge(t, "core", "edge")["status"] == "slow" and edge(t, "core", "edge")["max"] == 2500
    assert edge(t, "core", "ap")["status"] == "ok"
    assert [p["text"] for p in t["problems"]] == ["core to edge: running at 100M, the ports can do 2.5G"]


@pytest.mark.parametrize(("args", "kw", "want"), [
    ((1000, 10000, 1000), {}, "ok"),             # a 1G device on a 10G port runs at its own maximum
    ((1000, 10000, None), {}, "ok"),             # other end unknown: 1G proves nothing
    ((100, 2500, None), {}, "slow"),
    ((100, 2500, None), {"strict": True}, "ok"),
    ((None, 2500, 2500), {}, "ok"),
    ((1000, 1000, 1000), {"stp": ("forwarding", "discarding")}, "blocked"),
    ((1000, 1000, 1000), {"up": False, "stp": ("blocking",)}, "down"),
])
def test_link_status(args, kw, want):
    assert topology.link_status(*args, **kw) == want


def test_blocked_spare_cable_from_lldp_is_drawn_once():
    d = raw_devices()
    d[1]["lldp_table"] = [{"chassis_id": EDGE, "local_port_idx": 6, "port_id": "aa"},
                          {"chassis_id": EDGE, "local_port_idx": 2, "port_id": "Port 5"}]
    d[2]["port_table"].append(port(4, stp_state="blocking"))
    d[2]["lldp_table"] = [{"chassis_id": CORE.upper(), "local_port_idx": 4, "port_id": "Port 6"}]
    t = build(d)
    extra = [e for e in t["edges"] if e["extra"]]
    assert len(extra) == 1
    assert (extra[0]["source_port"], extra[0]["target_port"], extra[0]["status"]) == (6, 4, "blocked")
    assert t["problems"][0]["level"] == "crit" and len(t["problems"]) == 2


def test_blocked_port_with_unknown_other_end_is_still_listed():
    d = raw_devices()
    d[1]["port_table"][5]["stp_state"] = "discarding"
    assert "core port 6: blocked by spanning tree" in [p["text"] for p in build(d)["problems"]]


def test_clients_collapse_per_ssid_and_port():
    t = build(clients=[wifi(1, "phone", "home"), wifi(2, "tablet", "home"), wifi(3, "bulb", "iot", network="Things"),
                       wired(4, "printer", EDGE, 1), wired(5, "scanner", EDGE, 1, network=None, vlan=20)])
    g = {(names(t)[x["parent"]], x["label"]): x for x in t["groups"]}
    assert {k: v["count"] for k, v in g.items()} == {("ap", "home"): 2, ("ap", "iot"): 1, ("edge", "Port 1"): 2}
    colours = {v["name"]: v["colour"] for v in t["legend"]["networks"]}
    assert colours == {"Main": 0, "Things": 1}                      # VLAN order
    assert g[("ap", "iot")]["colour"] == 1
    assert g[("edge", "Port 1")]["networks"] == ["Main", "Things"]
    assert g[("ap", "home")]["clients"][0] == {"name": "phone", "ip": "192.0.2.1", "network": "Main", "vlan": 1,
                                               "signal": -50, "port": None}


def test_proxmox_node_is_matched_by_ip_and_carries_its_guests():
    t = build(clients=[wired(10, "some-nic", CORE, 4), wired(11, "vm-nas", CORE, 4), wired(12, "vm-b", CORE, 4)],
              pve=[{"name": "node-a", "ip": "192.0.2.10", "status": "online"},
                   {"name": "node-b", "ip": "192.0.2.99", "status": "online"}])
    assert node(t, "node-a")["type"] == "proxmox" and edge(t, "core", "node-a")["source_port"] == 4
    guests = next(g for g in t["groups"] if g["kind"] == "guests")
    assert guests["parent"] == node(t, "node-a")["id"] and guests["count"] == 2      # vm-nas is a VM, not a NAS
    assert t["notes"] == ["Proxmox node node-b: not found among UniFi's wired clients."]


def test_running_guest_unifi_does_not_list_is_noted():
    guests = [{"name": "seen", "node": "node1", "macs": ["02:00:00:00:01:33"]},
              {"name": "quiet", "node": "node1", "macs": ["02:00:00:00:09:99"]},
              {"name": "unknown", "node": "node1", "macs": []}, {"name": "far", "node": "gone", "macs": [GW]}]
    kw = {"pve": [{"name": "node1", "ip": "192.0.2.50", "status": "online"}], "guests": guests}
    t = build(clients=[wired(50, "node1", CORE, 4), wired(51, "seen", CORE, 4)], **kw)
    assert [n.split()[0] for n in t["notes"]] == ["quiet"]


def test_nas_with_two_cables_and_backup_vm():
    t = build(clients=[wired(20, "big-nas", CORE, 5), wired(21, "Big NAS", CORE, 6), wired(10, "node-a", CORE, 4),
                       wired(22, "store", CORE, 4)],
              pve=[{"name": "node-a", "ip": None, "status": "offline"}],
              hosts={"nas": "192.0.2.20", "backup": "192.0.2.22"})
    nas = node(t, "big-nas")
    cables = sorted((e["source_port"], e["extra"]) for e in t["edges"] if e["target"] == nas["id"])
    assert cables == [(5, False), (6, True)]
    assert node(t, "store")["type"] == "backup" and edge(t, "node-a", "store")["kind"] == "virtual"
    assert node(t, "node-a")["health"] == "crit"


def test_configured_endpoints():
    cfg = topology.endpoint_config({"Media-Box": "server", "192.0.2.5": "pc", "odd": "spaceship"})
    assert cfg["odd"] == "server" and topology.endpoint_config(["a"]) == {"a": "server"}
    assert topology.endpoint_config(None) == {}
    t = build(clients=[wired(4, "media-box", EDGE, 1), wired(5, "x", CORE, 5)], endpoints=cfg)
    assert (node(t, "media-box")["type"], node(t, "x")["type"]) == ("server", "pc") and not t["groups"]


def test_offline_device_keeps_its_place():
    d = raw_devices()
    d[3].update(state=0, uplink={}, last_uplink={"uplink_mac": CORE, "uplink_remote_port": 3, "type": "wire"})
    t = build(d)
    assert edge(t, "core", "ap")["status"] == "down" and node(t, "ap")["health"] == "crit"
    assert {"level": "crit", "node": node(t, "ap")["id"], "text": "ap is offline"} in t["problems"]


def test_downlink_table_and_loops():
    d = raw_devices()
    d[3]["uplink"] = {}
    d[1]["downlink_table"] = [{"mac": AP, "port_idx": 3, "speed": 2500}]
    assert edge(build(d), "core", "ap")["source_port"] == 3
    d = raw_devices()
    d[1]["uplink"]["uplink_mac"] = EDGE                             # core <-> edge point at each other
    t = build(d)
    assert len(t["nodes"]) == 4 and any("conflicting" in n for n in t["notes"])


def test_mesh_access_point():
    d = raw_devices()
    d.append({"mac": "02:00:00:00:00:09", "type": "uap", "name": "mesh", "state": 1,
              "uplink": {"type": "wireless", "uplink_mac": AP, "speed": 1200}})
    e = edge(build(d), "ap", "mesh")
    assert (e["kind"], e["status"]) == ("wireless", "ok")


def test_alerts_colour_the_ring():
    t = build(alerts=[{"source": "unifi", "level": "warning", "text": "ap is updating"},
                      {"source": "proxmox", "level": "critical", "text": "edge something else"},
                      {"source": "github", "level": "critical", "text": "core is down"}])
    assert [node(t, n)["health"] for n in ("ap", "edge", "core", "gw")] == ["warn", "crit", "ok", "ok"]


def test_without_the_classic_api():
    """Only the official API answered: the tree and the clients are still there, with less detail."""
    uf = {**UF, "devices": [
        {"id": "a", "name": "gw", "model": "UDM SE", "state": "ONLINE", "features": ["switching"], "ports": []},
        {"id": "b", "name": "ap", "model": "U7", "state": "OFFLINE", "features": ["accessPoint"], "uplink_to": "gw",
         "ports": [{"idx": 1, "state": "DOWN", "speed": None, "max": 2500}]}],
        "client_list": [{"name": "phone", "type": "Wireless", "ip": "192.0.2.1", "via": "ap"},
                        {"name": "remote", "type": "Vpn", "ip": "192.0.2.2", "via": None}]}
    for raw in (None, {}, {"devices": None, "clients": None}):
        t = topology.build(uf, raw)
        assert edge(t, "gw", "ap")["source_port"] is None and node(t, "ap")["health"] == "crit"
        assert {g["label"]: g["count"] for g in t["groups"]} == {"Wi-Fi": 1, "VPN": 1}
        assert len(t["notes"]) == 2


def test_every_field_may_be_missing():
    base = raw_devices()
    for i, d in enumerate(base):
        for key in d:
            rows = copy.deepcopy(base)
            del rows[i][key]
            t = build(rows, clients=[{}, {"mac": "junk"}, wifi(1, "phone", None), wired(2, "x", None, None)])
            assert len(t["nodes"]) >= 3
    junk = [None, 5, {}, {"mac": GW, "uplink": [], "port_table": {}, "lldp_table": [None], "state": "1"}]
    assert build(junk)["nodes"]
    assert topology.build({}, None)["nodes"] == []
    assert topology.trim_devices({"a": 1}) is None and topology.trim_clients(None) is None


def test_trimming_drops_everything_else():
    assert "SECRET" not in str(topology.trim_devices(raw_devices()))
    assert "x_authkey" not in topology.trim_devices(raw_devices())[0]


def test_connector_reads_both_classic_calls(monkeypatch):
    base = unifi.BASE
    answers = {f"{base}/info": {"applicationVersion": "10.0"},
               f"{base}/sites": {"data": [{"id": "s", "internalReference": "default", "name": "Default"}]},
               f"{base}/sites/s/devices": {
                   "data": [{"id": "d", "name": "core", "macAddress": CORE, "state": "ONLINE"}]},
               "/proxy/network/api/s/default/stat/device": {"data": raw_devices()},
               "/proxy/network/api/s/default/stat/sta": {"data": [wifi(1, "phone", "home")]}}
    seen = []

    def answer(req):
        seen.append(req.method)
        body = answers.get(req.url.path)
        return httpx.Response(200 if body else 404, json=body or {})

    monkeypatch.setattr(unifi, "client", lambda url, headers=None, verify=True: httpx.AsyncClient(
        base_url=url, transport=httpx.MockTransport(answer)))
    data = asyncio.run(unifi.fetch({"url": "https://unifi.example", "api_key": "x"}))
    assert set(seen) == {"GET"}
    t = topology.build(data, data["_topology"])
    assert len(t["nodes"]) == 4 and t["groups"][0]["label"] == "home" and not t["notes"]
    del answers["/proxy/network/api/s/default/stat/sta"]            # refused: the page still works
    data = asyncio.run(unifi.fetch({"url": "https://unifi.example", "api_key": "x"}))
    assert data["_topology"]["clients"] is None and data["_topology"]["devices"]


# ---------------------------------------------------------------- the app
@pytest.fixture()
def client():
    auth._failures.clear()
    auth._locked_until.clear()
    with TestClient(app) as c:
        yield c


def test_endpoint_needs_a_session_and_is_read_only(client):
    hdr = {"X-Requested-With": "homelab-dashboard"}
    assert client.get("/api/topology").status_code == 401
    client.post("/api/login", json={"username": "tester", "password": PASSWORD}, headers=hdr)
    client.post("/api/sidebar", json={}, headers=hdr)               # other tests turn UniFi off or fake its data
    client.get("/api/data?force=true")
    t = client.get("/api/topology").json()
    assert t["ok"] and {"slow", "blocked"} <= {e["status"] for e in t["edges"]}
    assert client.post("/api/topology", headers=hdr).status_code == 405
    assert '"_' not in client.get("/api/data").text                 # internal keys stay on the server
    layout = {"groups": [{"id": "a", "label": "A", "items": ["topology"]}]}
    saved = client.post("/api/sidebar", json=layout, headers=hdr).json()["sidebar"]
    assert saved["groups"][0]["items"] == ["topology"]
    client.post("/api/sidebar", json={}, headers=hdr)


def test_libraries_are_served_locally(client):
    js = (STATIC / "js" / "topology.js").read_text(encoding="utf-8")
    libs = re.findall(r'"(/static/vendor/[^"]+)"', js)
    assert len(libs) == 2 and "https://" not in js
    for lib in libs:
        r = client.get(lib)
        assert r.status_code == 200 and "unsafe" not in r.headers["content-security-policy"]
    assert "Permission is hereby granted" in (STATIC / "vendor" / "LICENSES.txt").read_text(encoding="utf-8")


def _contrast(a: str, b: str) -> float:
    def lum(c):
        v = [int(c[i:i + 2], 16) / 255 for i in (1, 3, 5)]
        r, g, b_ = (x / 12.92 if x <= .04045 else ((x + .055) / 1.055) ** 2.4 for x in v)
        return .2126 * r + .7152 * g + .0722 * b_
    hi, lo = sorted((lum(a), lum(b)), reverse=True)
    return (hi + .05) / (lo + .05)


def _topo_colours(theme: str) -> dict:
    css = (STATIC / "css" / "app.css").read_text(encoding="utf-8").split("topology (1.19.0")[1]
    pairs = lambda block: dict(re.findall(r"--(topo-\w+|text|text-2|muted|ok|warn|crit): (#[0-9a-f]{6})", block))  # noqa: E731
    light = pairs(css.split("\n.topo {")[1].split("\n}")[0])
    if theme == "light":
        return light
    return {**light, **pairs(css.split('\n[data-theme="dark"] .topo {')[1].split("\n}")[0])}


@pytest.mark.parametrize("theme", ["light", "dark"])
def test_colours_are_readable(theme):
    colours = _topo_colours(theme)
    bg = colours["topo-bg"]
    assert (_contrast(bg, "#000000") > 10) == (theme == "light")            # the window follows the theme
    for t in topology.TYPE_LABELS:
        assert _contrast(colours[f"topo-{t}"], "#0a0e13") >= 4.5, t       # dark icon on the coloured tag
    for i in range(topology.VLAN_COLOURS):
        assert _contrast(colours[f"topo-v{i}"], bg) >= 4.5, i
    for text in ("text", "text-2", "muted", "ok", "warn", "crit"):
        assert _contrast(colours[text], bg) >= 4.5, text
        assert _contrast(colours[text], colours["topo-bar"]) >= 4.5, text
    assert _contrast(colours["topo-ink"], colours["ok"]) >= 4.5             # the selected tab
    assert len({colours[f"topo-v{i}"] for i in range(topology.VLAN_COLOURS)}) == topology.VLAN_COLOURS


def test_font_is_served_locally(client):
    css = (STATIC / "css" / "app.css").read_text(encoding="utf-8")
    fonts = re.findall(r'url\("(/static/vendor/[^"]+woff2)"\)', css)
    assert len(fonts) == 2 and all(client.get(f).status_code == 200 for f in fonts)
    assert "SIL Open Font License" in (STATIC / "vendor" / "LICENSES.txt").read_text(encoding="utf-8")
