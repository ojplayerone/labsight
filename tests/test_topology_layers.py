"""Topology: Compute and Storage layers. All records are made up."""
from __future__ import annotations

import asyncio
import copy

import httpx
import pytest
from conftest import PASSWORD
from fastapi.testclient import TestClient

from app import auth, main, topology_layers
from app.connectors import pbs, portainer, proxmox

GB = 1024 ** 3
MAC = "02:00:00:00:09:01"
NAS, PBS, BOX = "192.0.2.20", "192.0.2.60", "192.0.2.50"


def guest(vmid, name, node, typ="VM", status="running"):
    return {"vmid": vmid, "name": name, "node": node, "type": typ, "status": status, "cpu": .1, "maxcpu": 2,
            "mem": GB, "maxmem": 4 * GB, "uptime": 60}


def px():
    return {
        "cluster": {"name": "lab", "quorate": True},
        "nodes": [{"name": n, "status": "online", "cpu": .2, "maxcpu": 8, "mem": GB, "maxmem": 8 * GB}
                  for n in ("a", "b")],
        "guests": [guest(100, "box", "a"), guest(101, "web", "b", "CT"), guest(102, "vault", "b")],
        "storage": [
            *({"storage": "fast", "node": n, "status": "available", "disk": 10, "maxdisk": 100, "shared": False,
               "plugin": "zfspool"} for n in ("a", "b")),
            *({"storage": "local", "node": n, "status": "available", "disk": 1, "maxdisk": 100, "shared": False,
               "plugin": "dir"} for n in ("a", "b")),
            *({"storage": "files", "node": n, "status": "available", "disk": 20, "maxdisk": 100, "shared": True,
               "plugin": "nfs"} for n in ("a", "b")),
            {"storage": "bk", "node": "a", "status": "available", "disk": 5, "maxdisk": 100, "shared": True,
             "plugin": "pbs"}],
        "ha": [{"sid": "vm:100", "state": "started"}],
        "replication": [{"id": "100-0", "guest": 100, "target": "b", "last_sync": 1000, "fail_count": 0},
                        {"id": "101-0", "guest": 101, "target": "a", "last_sync": 900, "fail_count": 0}],
        "_guests": {100: {"macs": [MAC], "disks": [{"key": "scsi0", "storage": "fast", "size": "32G"}]},
                    101: {"macs": [], "disks": [{"key": "rootfs", "storage": "fast", "size": "4G"}]},
                    102: {"macs": [], "disks": [{"key": "scsi0", "storage": "fast", "size": "8G"}]}},
        "_storages": [{"storage": "files", "type": "nfs", "server": NAS, "content": "iso,backup"},
                      {"storage": "bk", "type": "pbs", "server": PBS}],
    }


def instance(name="docker one", **states):
    states = states or {"app": "running", "db": "running"}
    return {"name": name, "hosts": [{"endpoint": "local", "containers": [
        {"name": k, "state": v, "status": v, "image": f"{k}:1", "stack": "shop" if k in ("app", "db") else None}
        for k, v in states.items()]}]}


STA = [{"mac": MAC.upper(), "name": "whatever", "ip": BOX}, {"mac": "02:00:00:00:09:20", "name": "Big NAS", "ip": NAS},
       {"mac": "02:00:00:00:09:21", "name": "Big-NAS", "ip": "192.0.2.21"},
       {"mac": "02:00:00:00:09:60", "name": "vault", "ip": PBS}]
UNAS = {"pools": [{"status": "fullyOperational", "capacity": 1000, "usage": 250,
                   "raid": [{"level": "raid5", "can_lose": 1}]}], "disks": [{"cache": False}, {"cache": True}]}
PBS_DATA = {"datastores": [{"store": "main", "total": 100, "used": 30, "error": None}],
            "backups": [{"store": "main", "type": "vm", "id": "100", "last": 500, "count": 3}]}


def node(t, name):
    return next(n for n in t["nodes"] if n["name"] == name)


def parent(t, name):
    return next((n["name"] for n in t["nodes"] if n["id"] == node(t, name)["parent"]), None)


def info(x, key):
    return next((r[1] for r in x["info"] if r and r[0] == key), None)


def storage(p=None, **kw):
    kw = {"nas": UNAS, "nas_host": NAS, "pbs": PBS_DATA, "pbs_host": PBS, "sta": STA, "now": 2000,
          "mounts": {"vault": ["Backups"], "box": ["Photos", "Media"]}, **kw}
    return topology_layers.storage(p or px(), **kw)


# ---------------------------------------------------------------- compute
def test_compute_tree():
    t = topology_layers.compute(px(), backups=PBS_DATA["backups"])
    assert [parent(t, x) for x in ("a", "box", "web")] == ["lab", "a", "b"]
    assert (node(t, "box")["type"], node(t, "web")["type"]) == ("vm", "ct")
    box = node(t, "box")
    assert [info(box, k) for k in ("High availability", "Replicated to", "Last backup")] == ["started", "b", 500]
    assert (info(node(t, "vault"), "Replicated to"), info(node(t, "vault"), "Last backup")) == ("nowhere", "not in PBS")
    assert node(t, "a")["meters"] == {"CPU": 20, "MEM": 12}
    assert t["summary"] == "2 nodes · 3 guests" and not t["problems"]


@pytest.mark.parametrize(("name", "conf"), [
    ("docker one", {"host": BOX}),                         # address -> UniFi client -> MAC -> guest
    ("box", {}),                                           # named like the guest
    ("docker one", {"host": "box.example.lan"}),
    ("docker one", {"host": "192.0.2.99", "guest": "box"}),   # said so in config.yaml
    ("docker one", {"guest": 100}),
])
def test_docker_host_is_matched_to_its_guest(name, conf):
    t = topology_layers.compute(px(), docker=[instance(name)], docker_hosts=[conf], sta=STA)
    assert t["groups"][0]["parent"] == node(t, "box")["id"] and not t["notes"]


def test_unknown_docker_host_stands_alone():
    t = topology_layers.compute(px(), docker=[instance()], docker_hosts=[{"host": "192.0.2.99"}], sta=STA)
    assert node(t, "docker one")["type"] == "docker" and "guest:" in t["notes"][0]


def test_containers_group_by_stack_and_show_what_is_down():
    t = topology_layers.compute(px(), docker=[instance("box", app="running", db="exited", tool="running")])
    assert [(g["label"], g["count"], g["down"]) for g in t["groups"]] == [("shop", 2, 1), ("no stack", 1, 0)]
    assert [c["name"] for c in t["groups"][0]["clients"] if c["bad"]] == ["db"]


def test_compute_offline_node_stopped_guest_and_alerts():
    p = px()
    p["nodes"][1]["status"] = "offline"
    p["guests"][0]["status"] = "stopped"
    alerts = [{"source": "proxmox", "level": "critical", "text": "Node b is offline"},
              {"source": "proxmox", "level": "warning", "text": "HA vm:100 is error"},
              {"source": "docker", "level": "warning", "text": "box: app is unhealthy"},
              {"source": "proxmox", "level": "info", "text": "box is fine"},
              {"source": "github", "level": "critical", "text": "box: no"}]
    t = topology_layers.compute(p, docker=[instance("box")], alerts=alerts)
    assert node(t, "b")["health"] == "crit" and node(t, "b")["meters"] is None
    assert next(e for e in t["edges"] if e["target"] == "pve:b")["status"] == "down"
    assert node(t, "box")["health"] == "warn" and node(t, "box")["state"] == "stopped"
    assert [(x["level"], x["node"]) for x in t["problems"]] == [
        ("crit", "pve:b"), ("warn", "guest:100"), ("warn", "guest:100")]


def test_single_node_has_no_cluster_box():
    p = px()
    p["nodes"], p["guests"] = p["nodes"][:1], p["guests"][:1]
    assert [n["type"] for n in topology_layers.compute(p)["nodes"]] == ["proxmox", "vm"]


# ---------------------------------------------------------------- storage
def test_storage_under_the_nas():
    t = storage()
    assert [parent(t, x) for x in ("files", "box", "vault", "main")] == ["Big NAS"] * 3 + ["vault"]
    nas = node(t, "Big NAS")
    assert nas["model"] == "RAID 5 · 25%" and info(nas, "Can lose") == "1 disk" and info(nas, "Disks") == 1
    assert node(t, "vault")["type"] == "backup" and info(node(t, "vault"), "Proxmox storage") == "bk"
    text = {e["target"]: e["text"] for e in t["edges"]}
    assert (text["guest:102"], text["guest:100"], text["st:files"]) == ("Backups", "2 shares", "NFS")
    assert not [n for n in t["nodes"] if n["name"] == "bk"] and not t["notes"]


def test_second_nas_address_is_the_same_nas():
    p = px()
    p["_storages"][0]["server"] = "192.0.2.21"
    assert [n["name"] for n in storage(p)["nodes"] if n["type"] == "nas"] == ["Big NAS"]
    p["_storages"][0]["server"] = "192.0.2.77"
    assert [n["name"] for n in storage(p)["nodes"] if n["type"] == "nas"] == ["Big NAS", "File server 192.0.2.77"]


def test_local_storage_disks_and_spare():
    t = storage()
    groups = {(g["parent"], g["label"]): [c["name"] for c in g["clients"]] for g in t["groups"]}
    assert groups[("st:fast:a", "Guest disks")] == ["box"] and groups[("st:fast:b", "Guest disks")] == ["vault", "web"]
    assert groups[("pve:a", "Other storage")] == ["local"]
    assert groups[("ds:main", "Backups")] == ["box"]


def test_replication_is_one_line_per_pair():
    e = [x for x in storage()["edges"] if x["extra"]]
    assert len(e) == 1 and e[0]["text"] == "repl ×2" and info(e[0], "Oldest sync") == 900 and e[0]["status"] == "ok"
    p = px()
    p["replication"][1]["fail_count"] = 2
    e = next(x for x in storage(p)["edges"] if x["extra"])
    assert e["status"] == "blocked" and info(e, "Failing") == "web"


def test_full_and_missing_storage():
    p = px()
    p["storage"][0]["disk"] = 90
    p["storage"][5]["status"] = "unknown"
    alerts = [{"source": "proxmox", "level": "warning", "text": "Storage fast on a above 85%"},
              {"source": "unas", "level": "critical", "text": "Pool 1: degraded"},
              {"source": "pbs", "level": "warning", "text": "Datastore main above 85%"}]
    t = storage(p, alerts=alerts)
    health = {n["id"]: n["health"] for n in t["nodes"]}
    assert (health["st:fast:a"], health["st:files"], health["ds:main"]) == ("warn", "crit", "warn")
    assert node(t, "Big NAS")["health"] == "crit" and len(t["problems"]) == 3
    assert info(node(t, "files"), "Not available on") == "b"


def test_storage_without_mounts_or_details():
    t = storage(mounts={})
    assert parent(t, "vault") is None and "nas_mounts" in t["notes"][0]
    assert "no VM or CT called nope" in storage(mounts={"nope": ["x"]})["notes"][0]
    p = px()
    del p["_guests"], p["_storages"]
    t = storage(p)
    assert parent(t, "files") == "Big NAS" and any("disks of 3 guests" in n for n in t["notes"])
    assert node(t, "fast")                                 # still drawn, it just can't list the disks


def test_mounts_config():
    assert topology_layers.mounts_config({"box": "Photos", 100: ["A", None]}) == {"box": ["Photos"], "100": ["A"]}
    assert topology_layers.mounts_config(["x"]) == {} == topology_layers.mounts_config(None)


def test_any_part_may_be_missing():
    full = px()
    for key in full:
        p = copy.deepcopy(full)
        del p[key]
        topology_layers.compute(p, docker=[instance(), {"name": "x", "error": "no"}, {}], sta=[{}])
        storage(p, nas=None, sta=None)
    assert topology_layers.compute({})["nodes"] == [] and topology_layers.storage({})["nodes"] == []


def test_vm_memory_is_marked_as_with_cache():
    t = topology_layers.compute(px())
    assert node(t, "box")["mem_cache"] is True and node(t, "web")["mem_cache"] is False
    assert "mem_cache" not in node(t, "a")


def test_nas_shows_its_cache_drives():
    assert info(node(storage(), "Big NAS"), "SSD cache") == "1 SSD"
    assert info(node(storage(nas={**UNAS, "disks": [{"cache": False}]}), "Big NAS"), "SSD cache") is None


def test_percentages_are_rounded_once():
    d = {**PBS_DATA, "datastores": [{"store": "main", "total": 10000, "used": 946, "error": None}]}
    assert node(storage(pbs=d), "main")["model"] == "Datastore · 9%"


def test_containers_portainer_hides_are_noted():
    t = topology_layers.compute(px(), docker=[{**instance("box"), "hidden": 2}])
    assert "2 more containers" in t["notes"][0]
    assert not topology_layers.compute(px(), docker=[{**instance("box"), "hidden": 0}])["notes"]


# ---------------------------------------------------------------- connector + app
@pytest.mark.parametrize(("snapshots", "want"), [
    ([{"ContainerCount": 4}], 3), ([{"RunningContainerCount": 2, "StoppedContainerCount": 1}], 2),
    ([{"ContainerCount": 0}], 0), ([{}], 0), ([], 0), (None, 0), ("x", 0)])
def test_portainer_counts_hidden_containers(monkeypatch, snapshots, want):
    def answer(req):
        if req.url.path == "/api/endpoints":
            return httpx.Response(200, json=[{"Id": 1, "Name": "local", "Status": 1, "Snapshots": snapshots}])
        return httpx.Response(200, json=[{"Names": ["/app"], "State": "running"}])

    monkeypatch.setattr(portainer, "client", lambda url, headers=None, verify=True: httpx.AsyncClient(
        base_url=url, transport=httpx.MockTransport(answer)))
    d = asyncio.run(portainer.fetch([{"url": "https://docker.example", "api_key": "x"}]))["instances"][0]
    assert d["hidden"] == want and len(d["hosts"][0]["containers"]) == 1


def test_datastore_quota():
    raw = {"store": "main", "total": 9000 * 1000 ** 3, "used": 2000 * 1000 ** 3, "avail": 7000 * 1000 ** 3,
           "gc-status": {"disk-bytes": 450 * 1000 ** 3}}
    plain = pbs.datastore(raw, None)
    assert plain["used"] == raw["used"] and plain["quota"] is None
    d = pbs.datastore(raw, 500)
    assert (d["used"], d["total"], d["avail"], d["quota"]) == (450 * 1000 ** 3, 500 * 1000 ** 3, 50 * 1000 ** 3, "used")
    assert pbs.datastore({**raw, "avail": 1000}, 500)["avail"] == 1000        # the pool itself is nearly full
    assert pbs.datastore({**raw, "gc-status": {"disk-bytes": 600 * 1000 ** 3}}, 500)["avail"] == 0
    for gc in (None, {}, {"disk-bytes": 0}):
        d = pbs.datastore({**raw, "gc-status": gc}, 500)
        assert d["used"] == raw["used"] and d["quota"] == "unknown"
    assert pbs.quotas({"main": 500, "a": "x", "b": 0, "c": True}) == {"main": 500.0} and pbs.quotas([1]) == {}


def test_datastore_quota_reaches_the_connector(monkeypatch):
    row = {"store": "main", "total": 10 ** 15, "used": 10 ** 14, "avail": 10 ** 14,
           "gc-status": {"disk-bytes": 10 ** 11}}

    def answer(req):
        return httpx.Response(200, json={"data": [row] if req.url.path.endswith("datastore-usage") else []})

    monkeypatch.setattr(pbs, "client", lambda url, headers=None, verify=True: httpx.AsyncClient(
        base_url=url, transport=httpx.MockTransport(answer)))
    d = asyncio.run(pbs.fetch({"url": "https://pbs.example", "token": "x", "quota_gb": {"main": 500}}))
    assert d["datastores"][0]["used"] == 10 ** 11 and d["datastores"][0]["total"] == 5 * 10 ** 11


def test_guest_config_is_reduced():
    conf = proxmox.parse_guest_config({
        "net0": f"virtio={MAC.upper()},bridge=vmbr0", "scsi0": "fast:vm-1-disk-0,iothread=1,size=32G",
        "ide2": "files:iso/x.iso,media=cdrom,size=1G", "ide3": "none,media=cdrom",
        "efidisk0": "fast:vm-1-disk-1,size=4M",
        "cipassword": "SECRET", "sshkeys": "SECRET", "memory": 4096})
    assert conf == {"macs": [MAC], "disks": [{"key": "scsi0", "storage": "fast", "size": "32G"}]}
    ct = proxmox.parse_guest_config({"net0": f"name=eth0,hwaddr={MAC},type=veth",
                                     "rootfs": "fast:subvol-2-disk-0,size=4G", "mp0": "/host/dir,mp=/data"})
    assert ct["macs"] == [MAC] and [d["key"] for d in ct["disks"]] == ["rootfs"]


def test_connector_reads_details_once_and_survives_refusal(monkeypatch):
    monkeypatch.setattr(proxmox, "_slow", {})
    calls, allowed = [], True
    api = {"cluster/status": [{"type": "node", "name": "a", "online": 1, "ip": "192.0.2.1"},
                              {"type": "node", "name": "b", "online": 0}],
           "cluster/resources": [{"type": "qemu", "vmid": 100, "node": "a", "name": "box", "status": "running"},
                                 {"type": "lxc", "vmid": 101, "node": "b", "name": "web", "status": "unknown"}],
           "cluster/ha/status/current": [], "cluster/tasks": []}

    def answer(req):
        path = req.url.path.removeprefix("/api2/json/")
        calls.append((req.method, path))
        if path == "nodes/a/qemu/100/config" and allowed:
            return httpx.Response(200, json={"data": {"scsi0": "fast:x,size=1G", "cipassword": "SECRET"}})
        if path == "storage" and allowed:
            row = {"storage": "files", "type": "nfs", "server": NAS, "export": "/x"}
            return httpx.Response(200, json={"data": [row]})
        return httpx.Response(200 if path in api else 403, json={"data": api.get(path)})

    monkeypatch.setattr(proxmox, "client", lambda url, headers=None, verify=True: httpx.AsyncClient(
        base_url=url, transport=httpx.MockTransport(answer)))
    cfg = {"url": "https://pve.example", "token": "x"}
    for _ in range(2):
        d = asyncio.run(proxmox.fetch(cfg))
    assert list(d["_guests"]) == [100] and "SECRET" not in str(d)
    assert d["_storages"] == [{"storage": "files", "type": "nfs", "server": NAS}]
    assert {m for m, _ in calls} == {"GET"} and [p for _, p in calls].count("nodes/a/qemu/100/config") == 1
    assert not [p for _, p in calls if p.startswith("nodes/b/")]          # never waits for a node that is off
    allowed = False
    monkeypatch.setattr(proxmox, "_slow", {})
    d = asyncio.run(proxmox.fetch(cfg))
    assert d["_guests"] == {} and d["_storages"] == [] and len(d["guests"]) == 2


def test_api_layers():
    auth._failures.clear()
    auth._locked_until.clear()
    hdr = {"X-Requested-With": "homelab-dashboard"}
    with TestClient(main.app) as c:
        assert c.get("/api/topology?layer=storage").status_code == 401
        c.post("/api/login", json={"username": "tester", "password": PASSWORD}, headers=hdr)
        c.post("/api/sidebar", json={}, headers=hdr)               # other tests turn sources off or fake their data
        c.get("/api/data?force=true")
        for layer, kind in (("network", "gateway"), ("compute", "vm"), ("storage", "storage"),
                            ("power", "ups")):
            t = c.get(f"/api/topology?layer={layer}").json()
            assert t["ok"] and t["layer"] == layer and t["layers"] == ["network", "compute", "storage", "power"]
            assert kind in {n["type"] for n in t["nodes"]} and t["summary"]
        assert c.get("/api/topology?layer=nope").status_code == 422
        assert '"_' not in c.get("/api/data").text


def test_expected_hidden_containers_are_not_noted():
    t = topology_layers.compute(px(), docker=[{**instance("box"), "hidden": 2}], docker_hosts=[{"expected_hidden": 2}])
    assert not t["notes"]
    t = topology_layers.compute(px(), docker=[{**instance("box"), "hidden": 3}], docker_hosts=[{"expected_hidden": 2}])
    assert "1 more container " in t["notes"][0] and "expected_hidden" in t["notes"][0]
