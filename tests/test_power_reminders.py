"""Power layer, hidden link warnings, reminders and never-backed-up guests. All records are made up."""
from __future__ import annotations

import datetime as dt

import pytest
from conftest import PASSWORD
from fastapi.testclient import TestClient

from app import auth, main, reminders, topology, topology_power

HDR = {"X-Requested-With": "homelab-dashboard"}


def dev(nid, typ, name, ports=(), health="ok"):
    return {"id": nid, "type": typ, "name": name, "health": health, "state": "online" if health == "ok" else "offline",
            "unifi": True, "model": None, "ip": None,
            "ports": [{"idx": i, "name": f"Port {i}", "poe_w": w, "to": to} for i, w, to in ports]}


def link(a, b, port, poe=None):
    return {"source": a, "target": b, "source_port": port, "poe_w": poe}


def net():
    return {"nodes": [dev("gw", "gateway", "Gate Way"),
                      dev("sw", "switch", "Core", [(1, None, None), (2, 9.5, "small"), (5, 3.25, "Camera")]),
                      dev("s2", "switch", "Small", [(1, 7, "ap")]), dev("ap", "ap", "Roof AP"),
                      dev("n1", "proxmox", "node-1"), dev("bk", "backup", "vault"), dev("u", "ups", "Rack")],
            "edges": [link("gw", "sw", 1), link("sw", "s2", 2, 9.5), link("s2", "ap", 1, 7), link("sw", "n1", 1)]}


def rack(**kw):
    return {"name": "Rack", "online": True, "on_battery": False, "battery_pct": 90, "runtime_s": 1800, "load_w": 100,
            "budget_w": 1000, "outlets": [{"index": 1, "name": "gate-way", "on": True, "battery": True},
                                          {"index": 2, "name": "Outlet 2", "on": True, "battery": True},
                                          {"index": 5, "name": "Outlet 5", "on": False, "battery": False}], **kw}


def build(ups=None, config=None, **kw):
    return topology_power.build(net(), [rack()] if ups is None else ups, topology_power.power_config(config), **kw)


def tree(t):
    names = {n["id"]: n["name"] for n in t["nodes"]}
    return {n["name"]: names.get(n["parent"]) for n in t["nodes"]}


def test_power_tree_with_poe():
    t = build(config={"Rack": {2: "Core"}, "Other UPS": ["node-1"]})
    assert tree(t) == {"Mains": None, "Rack": "Mains", "Gate Way": "Rack", "Core": "Rack", "Other UPS": "Mains",
                       "node-1": "Other UPS", "Small": "Core", "Roof AP": "Small"}
    text = {e["target"]: e["text"] for e in t["edges"]}
    assert (text["ups:rack"], text["gw"], text["s2"]) == ("100 W", "outlet 1", "PoE\n9.5 W")
    groups = {(g["parent"], g["label"]): [c["name"] for c in g["clients"]] for g in t["groups"]}
    assert groups == {("ups:rack", "Other outlets"): ["Outlet 5"], ("sw", "PoE devices"): ["Camera"]}
    other = next(n for n in t["nodes"] if n["name"] == "Other UPS")
    assert (other["state"], other["health"]) == ("not monitored", "off")
    assert t["summary"] == "2 UPS · 5 devices · 100 W measured" and not t["notes"] and not t["problems"]


def test_power_without_config():
    t = build()
    assert tree(t)["Core"] == "Mains" and tree(t)["Small"] == "Core"          # PoE needs its switch on the map
    rest = next(g for g in t["groups"] if g["label"] == "No known UPS")
    assert [c["name"] for c in rest["clients"]] == ["node-1"] and "topology.power" in t["notes"][0]


def test_badge_for_devices_without_a_ups():
    t = build(config={"Rack": {2: "Core"}})
    rest = next(g for g in t["groups"] if g["parent"] == "mains")
    assert rest["label"] == "Not on a UPS" and [c["name"] for c in rest["clients"]] == ["node-1"]


def test_power_cut_and_offline_device():
    alerts = [{"source": "ups", "level": "warning", "text": "Rack is on battery (power cut?): 90%"}]
    t = build([rack(on_battery=True)], alerts=alerts)
    by = {n["name"]: n for n in t["nodes"]}
    assert (by["Mains"]["state"], by["Rack"]["state"], by["Rack"]["health"]) == ("power cut?", "on battery", "warn")
    assert next(e for e in t["edges"] if e["target"] == "ups:rack")["status"] == "down"
    assert t["problems"][0]["node"] == "ups:rack"


def test_power_config_mistakes():
    t = build(config={"Rack": {2: "Gate Way", 9: "Core", 5: "Lamp"}})
    assert any("no outlet 9" in n for n in t["notes"]) and any("more than one outlet" in n for n in t["notes"])
    assert tree(t)["Lamp"] == "Rack"                                          # unknown to UniFi, still drawn
    assert next(e for e in t["edges"] if "lamp" in e["target"])["text"] == "outlet 5\nOFF"
    assert topology_power.power_config(["x"]) == {} == topology_power.power_config(None)
    assert topology_power.build({}, None)["nodes"][0]["name"] == "Mains"


# ---------------------------------------------------------------- hidden warnings
def slow_map(speed=100):
    return {"edges": [{"id": "e1", "status": "slow", "speed": speed}, {"id": "e2", "status": "ok", "speed": 1000}],
            "problems": [{"edge": "e1", "text": "slow"}, {"node": "x", "text": "other"}], "notes": []}


def test_hidden_warning_returns_when_the_link_changes():
    hidden = {topology.hide_known(slow_map(), set())["edges"][0]["key"]}
    t = topology.hide_known(slow_map(), hidden)
    assert t["edges"][0]["muted"] and [p["text"] for p in t["problems"]] == ["other"] and "1 hidden" in t["notes"][0]
    t = topology.hide_known(slow_map(10), hidden)
    assert not t["edges"][0]["muted"] and len(t["problems"]) == 2


@pytest.fixture()
def client(monkeypatch, tmp_path):
    auth._failures.clear()
    auth._locked_until.clear()
    monkeypatch.setattr(main, "HIDDEN_FILE", tmp_path / "hidden.json")
    monkeypatch.setattr(main, "_hidden", set())
    with TestClient(main.app) as c:
        yield c


def login(c):
    c.post("/api/login", json={"username": "tester", "password": PASSWORD}, headers=HDR)
    c.post("/api/sidebar", json={}, headers=HDR)
    c.get("/api/data?force=true")


def test_hide_endpoint(client):
    assert client.post("/api/topology/hidden", json={"key": "x"}, headers=HDR).status_code == 401
    login(client)
    key = next(e["key"] for e in client.get("/api/topology").json()["edges"] if e["status"] == "slow")
    assert client.post("/api/topology/hidden", json={"key": key}).status_code == 403      # no CSRF header
    assert client.post("/api/topology/hidden", json={"key": "made-up"}, headers=HDR).status_code == 404
    assert client.post("/api/topology/hidden", json={"key": key}, headers=HDR).json()["saved"]
    assert main._load_hidden() == {key}
    assert not [p for p in client.get("/api/topology").json()["problems"] if p["level"] == "warn"]
    client.post("/api/topology/hidden", json={"key": key, "hide": False}, headers=HDR)
    assert main._load_hidden() == set()


# ---------------------------------------------------------------- reminders
def test_reminders():
    today = dt.date(2027, 1, 1)
    items = reminders.load([{"name": "far", "date": "2027-06-01"}, {"name": "soon", "date": dt.date(2027, 1, 31)},
                            {"name": "late", "date": "2026-12-31", "note": "x"}, {"name": "typo", "date": "31/12/2027"},
                            {"name": "own", "date": "2027-03-01", "days": 90}, {"name": "today", "date": today},
                            {"date": "2027-01-01"}, "junk"], today)
    assert [r["name"] for r in items] == ["typo", "late", "today", "soon", "own", "far"]
    assert [t for t, _ in reminders.alerts(items)] == [
        "typo: can't read its date in config.yaml (use YYYY-MM-DD)", "late was due 1 day ago (2026-12-31)",
        "today is due today (2027-01-01)", "soon is due in 30 days (2027-01-31)", "own is due in 59 days (2027-03-01)"]
    assert reminders.load(None, today) == [] == reminders.load({"a": 1}, today)


def test_reminder_alert_and_api(client):
    login(client)
    d = client.get("/api/data").json()
    assert [r["name"] for r in d["reminders"]] == ["GitHub token", "SSH key"]
    assert [a for a in d["alerts"] + d["silenced"] if a["source"] == "reminders"]


# ---------------------------------------------------------------- never backed up
def test_never_backed_up(monkeypatch):
    px = {"guests": [{"vmid": 1, "name": "a", "type": "VM"}, {"vmid": 2, "name": "b", "type": "CT"},
                     {"vmid": 3, "name": "c", "type": "VM"}, {"vmid": 5, "name": "vault", "type": "VM"}]}
    pb = {"backups": [{"id": "1"}], "unread": []}
    monkeypatch.setitem(main._cache, "unifi", {"ok": True, "data": {"_topology": {"clients": [
        {"mac": "02:00:00:00:00:05", "name": "vault", "ip": main.demo.PBS_HOST}]}}})
    monkeypatch.setitem(main.lab, "pbs", {"skip_guests": [3]})
    assert [g["name"] for g in main._never_backed_up(px, pb)] == ["b"]        # vault is the backup server
    monkeypatch.setitem(main.lab, "pbs", {"skip_guests": ["b", "c"]})
    assert main._never_backed_up(px, pb) == []
    monkeypatch.setitem(main.lab, "pbs", {})
    assert main._never_backed_up(px, {"backups": []}) == []                   # nothing readable: stay quiet
    assert main._never_backed_up(px, {**pb, "unread": ["other"]}) == []
