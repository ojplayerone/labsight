"""Generic sample data for DASH_DEMO=true (screenshots, trying the UI, the public template).
Nothing here describes a real network."""
from __future__ import annotations

import math
import random
import time

GB = 1024 ** 3
TB = 1024 ** 4


def _rate(seed: float, base: float) -> float:
    """A byte rate that drifts around `base` (bytes/s)."""
    return base * (1 + 0.35 * math.sin(time.time() / 45 + seed)) * random.uniform(0.85, 1.15)


def _wave(seed: float, base: float, amp: float) -> float:
    t = time.time() / 60
    return max(0.01, min(0.99, base + amp * math.sin(t + seed) + random.uniform(-0.03, 0.03)))


NAS_HOST, PBS_HOST = "192.168.1.20", "192.168.1.60"
NAS_MOUNTS = {"docker-host": ["Photos", "Media"], "backup-server": ["Backups"]}


# What is plugged into the NUT UPS; the UniFi one has outlets that are named after the devices.
POWER = {"Server UPS": [(None, "pve1"), (None, "pve2"), (None, "pve3")]}


def reminders() -> list[dict]:
    def day(n: int) -> str:
        return time.strftime("%Y-%m-%d", time.localtime(time.time() + n * 86400))
    return [{"name": "GitHub token", "date": day(18), "note": "fine-grained, read-only"},
            {"name": "SSH key", "date": day(340), "note": "make a new one"}]


def proxmox() -> dict:
    now = time.time()
    nodes = [
        {"name": f"pve{i}", "status": "online", "cpu": _wave(i, 0.18 + i * 0.06, 0.08), "maxcpu": 20,
         "mem": int(64 * GB * _wave(i * 2, 0.42, 0.05)), "maxmem": 64 * GB,
         "disk": int(96 * GB * (0.18 + i * 0.03)), "maxdisk": 96 * GB, "uptime": 86400 * (3 + i)}
        for i in (1, 2, 3)
    ]
    guests = [
        (100, "docker-host", "VM", "pve1", 8, 16), (200, "home-assistant", "VM", "pve3", 4, 8),
        (400, "web-host", "VM", "pve2", 2, 8), (500, "backup-server", "VM", "pve3", 2, 4),
        (103, "cloudflared", "CT", "pve2", 1, 1), (104, "monitoring", "CT", "pve2", 1, 1),
        (106, "remote-gateway", "CT", "pve2", 2, 4), (107, "metrics-hub", "CT", "pve3", 2, 2),
    ]
    g_out = [
        {"vmid": v, "name": n, "type": t, "status": "running", "node": node,
         "cpu": _wave(v, 0.08, 0.05), "maxcpu": c, "mem": int(m * GB * _wave(v / 7, 0.5, 0.1)),
         "maxmem": m * GB, "uptime": 86400 * 2 + v, "hastate": "started", "template": False,
         "disk": int(m * 4 * GB * 0.4), "maxdisk": m * 4 * GB,
         "diskread_bps": _rate(v + 1, 1.5e6 if v == 100 else 2e5),
         "diskwrite_bps": _rate(v + 2, 3e6 if v == 500 else 1.5e5),
         "netin_bps": _rate(v + 3, 4e6 if v == 100 else 6e4),
         "netout_bps": _rate(v + 4, 2.4e7 if v == 100 else 8e4)}
        for v, n, t, node, c, m in guests
    ]
    storage = []
    for i in (1, 2, 3):
        storage.append({"storage": "tank", "node": f"pve{i}", "status": "available",
                        "disk": int(1.8 * TB * (0.12 + i * 0.05)), "maxdisk": int(1.8 * TB), "shared": False,
                        "plugin": "zfspool"})
        storage.append({"storage": "local", "node": f"pve{i}", "status": "available", "disk": int(9 * GB),
                        "maxdisk": int(96 * GB), "shared": False, "plugin": "dir"})
        storage.append({"storage": "nas-files", "node": f"pve{i}", "status": "available", "disk": int(7.9 * TB),
                        "maxdisk": int(35.8 * TB), "shared": True, "plugin": "nfs"})
    repl = [
        {"id": f"{v}-{k}", "guest": v, "target": tgt, "last_sync": int(now - random.randint(600, 6500)),
         "fail_count": 0, "error": ""}
        for v, _, _, node, _, _ in guests for k, tgt in enumerate(x for x in ("pve1", "pve2", "pve3") if x != node)
    ]
    return {
        "cluster": {"name": "homelab", "quorate": True, "nodes": 3, "version": 42},
        "nodes": nodes, "guests": g_out, "storage": storage,
        "ha": [{"sid": f"{'vm' if t == 'VM' else 'ct'}:{v}", "state": "started", "node": node, "status": "started"}
               for v, _, t, node, _, _ in guests],
        "ha_manager": {
            "quorum": "OK", "master": "pve2 (active)", "fencing": "armed",
            "lrm": [{"node": f"pve{i}", "status": f"pve{i} (active)"} for i in (1, 2, 3)],
            "rules": [{"rule": "docker-priority", "type": "node-affinity", "resources": "vm:100",
                       "nodes": "pve1:3,pve2:2,pve3:1", "affinity": None, "strict": True, "disabled": False}],
        },
        "replication": repl, "failed_tasks": [],
        "_guests": {v: {"macs": [], "disks": [{"key": "scsi0" if t == "VM" else "rootfs", "storage": "tank",
                                                "size": f"{m * 4}G"}]} for v, _, t, _, _, m in guests},
        "_storages": [{"storage": "nas-files", "type": "nfs", "server": NAS_HOST, "content": "backup,iso,vztmpl"},
                      {"storage": "pbs", "type": "pbs", "server": PBS_HOST, "content": "backup"}],
        "recent_tasks": [
            {"upid": f"UPID:pve{1 + k % 3}:0000{k:04X}:00A1B2C3:{int(now) - 3600 * k:08X}:{typ}:{vid}:root@pam:",
             "type": typ, "id": vid, "node": f"pve{1 + k % 3}", "user": "root@pam",
             "status": "OK", "start": int(now) - 3600 * k, "end": int(now) - 3600 * k + 90}
            for k, (typ, vid) in enumerate([("vzdump", "100"), ("qmigrate", "400"), ("aptupdate", ""),
                                             ("vzdump", "107"), ("vncshell", "")], start=1)
        ],
    }


def task_log(upid: str) -> dict:
    """Sample task log for the machine API in demo mode."""
    if not upid.startswith("UPID:"):
        from .connectors.base import ConnectorError
        raise ConnectorError("not a valid task id (UPID)")
    lines = ["INFO: starting new backup job: vzdump 100 --storage backups --mode snapshot",
             "INFO: Starting Backup of VM 100 (qemu)",
             "INFO: backup mode: snapshot",
             "INFO: creating Proxmox Backup Server archive 'vm/100/2026-12-20T01:00:02Z'",
             "INFO: transferred 32.0 GiB in 95 seconds (344.9 MiB/s)",
             "INFO: Finished Backup of VM 100 (00:01:38)",
             "INFO: Backup job finished successfully",
             "TASK OK"]
    return {"node": upid.split(":")[1], "type": "vzdump", "id": "100", "user": "root@pam", "status": "stopped",
            "exitstatus": "OK", "start": int(time.time()) - 3600, "lines_total": len(lines), "lines": lines,
            "cause": None}


def pbs() -> dict:
    now = time.time()
    ids = [("vm", 100), ("vm", 200), ("vm", 400), ("ct", 103), ("ct", 104), ("ct", 106), ("ct", 107)]
    return {
        "datastores": [{"store": "nas", "total": 500 * GB, "used": 118 * GB, "avail": 382 * GB, "error": None,
                        "quota": "used"}],
        "backups": [{"store": "nas", "type": t, "id": str(i), "last": int(now - 3600 * random.uniform(6, 9)),
                     "count": 9, "comment": "", "owner": "backup@pbs!cluster"} for t, i in ids],
    }


def portainer() -> dict:
    def ct(name, image, stack, ports, state="running"):
        return {"name": name, "image": image, "state": state,
                "status": "Up 2 days" if state == "running" else "Exited (0) 3 hours ago",
                "stack": stack, "ports": ports, "created": 0}

    return {"instances": [
        {"name": "docker-host", "url": "https://192.168.1.50:9443", "hosts": [{
            "endpoint": "local", "up": True, "error": None, "containers": [
                ct("immich_server", "ghcr.io/immich-app/immich-server:release", "immich", [2283]),
                ct("immich_machine_learning", "ghcr.io/immich-app/immich-machine-learning:release", "immich", []),
                ct("immich_postgres", "ghcr.io/immich-app/postgres:16", "immich", []),
                ct("immich_redis", "valkey/valkey:8", "immich", []),
                ct("jellyfin", "jellyfin/jellyfin:latest", "jellyfin", [8096]),
                ct("labsight", "ghcr.io/example/labsight:latest", "labsight", []),
                ct("caddy", "caddy:2", "dashboard", [8443]),
                ct("portainer", "portainer/portainer-ce:2.45.4", None, [9443]),
            ]}]},
        {"name": "web-host", "url": "https://192.168.1.51:9443", "hosts": [{
            "endpoint": "local", "up": True, "error": None, "containers": [
                ct("portainer", "portainer/portainer-ce:2.45.4", None, [9443]),
                ct("test-nginx", "nginx:alpine", "sandbox", [], state="exited"),
            ]}]},
    ]}


def homeassistant() -> dict:
    ents = [
        ("alarm_control_panel.home_alarm", "disarmed", "Home Alarm", None),
        ("person.alex", "home", "Alex", None), ("person.sam", "not_home", "Sam", None),
        ("binary_sensor.front_door", "off", "Front door", "door"),
        ("binary_sensor.back_door", "off", "Back door", "door"),
        ("binary_sensor.kitchen_window", "on", "Kitchen window", "window"),
        ("binary_sensor.garage", "off", "Garage", "garage_door"),
        ("binary_sensor.hall_motion", "off", "Hall motion", "motion"),
    ]
    return {
        "version": "2026.12.0", "location": "Home",
        "entities": [{"entity_id": e, "state": s, "name": n, "device_class": d, "unit": None, "picture": None,
                      "changed": None} for e, s, n, d in ents],
        "entity_count": 412, "unavailable": ["sensor.old_plug_power", "switch.old_plug"], "unavailable_count": 2,
        "lights_on": 3, "updates": [{"entity_id": "update.home_assistant_core_update", "title": "Home Assistant Core",
                                      "installed": "2026.12.0", "latest": "2026.12.1", "in_progress": False}],
        "domains": {"sensor": 188, "binary_sensor": 61, "switch": 34, "automation": 22,
                                    "light": 14, "camera": 4, "person": 2, "alarm_control_panel": 1},
    }


def unifi() -> dict:
    up = lambda n, speed=1000, poe=None, conn="RJ45": {"idx": n, "state": "UP", "connector": conn, "speed": speed,  # noqa: E731
                                                     "max": speed, "poe": poe}
    down = lambda n, conn="RJ45": {"idx": n, "state": "DOWN", "connector": conn, "speed": None, "max": 1000,  # noqa: E731
                                   "poe": None}
    radios = [{"ghz": 2.4, "channel": 1, "width": 20, "standard": "802.11be", "retries": 6.0},
              {"ghz": 5, "channel": 36, "width": 80, "standard": "802.11be", "retries": 3.1},
              {"ghz": 6, "channel": 37, "width": 160, "standard": "802.11be", "retries": 1.2}]

    def dev(i, name, model, ip, feats, ports=(), rad=(), clients=0, uplink=None, update=False):
        return {"id": f"d{i}", "name": name, "model": model, "ip": ip, "mac": "", "state": "ONLINE", "features": feats,
                "firmware": "7.6.11", "update": update, "uptime": 86400 * (5 + i), "cpu": _wave(i, 0.12, 0.06) * 100,
                "mem": 30 + i * 4, "load": 0.6, "tx": int(_wave(i, 0.3, 0.2) * 4e6), "rx": int(_wave(i * 3, 0.5, 0.3) * 2e7),
                "uplink_to": uplink, "ports": list(ports), "radios": list(rad), "clients": clients}

    devices = [
        dev(1, "Gateway", "UDM SE", "203.0.113.24", ["switching"], [up(n) for n in range(1, 6)] + [down(n) for n in range(6, 9)]
            + [up(9, 2500), up(11, 10000, conn="SFPPLUS")]),
        dev(2, "Core Switch", "USW Aggregation", "192.168.1.2", ["switching"],
            [up(n, 10000, conn="SFPPLUS") for n in (1, 2, 3, 4, 7)] + [down(n, "SFPPLUS") for n in (5, 6, 8)], uplink="Gateway"),
        dev(3, "PoE Switch", "USW Pro XG 10 PoE", "192.168.1.3", ["switching"],
            [up(n, 2500, "ON") for n in range(1, 9)] + [up(9, 10000, conn="SFPPLUS"), down(10, "SFPPLUS")],
            clients=6, uplink="Core Switch", update=True),
        dev(4, "AP Upstairs", "U7 Pro", "192.168.1.5", ["accessPoint"], rad=radios, clients=11, uplink="PoE Switch"),
        dev(5, "AP Downstairs", "U7 Pro", "192.168.1.6", ["accessPoint"], rad=radios, clients=9, uplink="PoE Switch"),
    ]
    # Topology (same shape as the reduced stat/device and stat/sta rows): one redundant cable that spanning
    # tree blocks and one switch stuck at 100M, so the map has something to show.
    for d, idx in ((devices[1], 5), (devices[2], 10)):
        d["ports"] = sorted([p for p in d["ports"] if p["idx"] != idx] + [up(idx, 10000, conn="SFPPLUS")],
                            key=lambda p: p["idx"])
    devices.append(dev(6, "USW Flex 2.5G 5 Upstairs Desk", "USW Flex 2.5G 5", "192.168.1.7", ["switching"],
                       [up(n, 2500) for n in (1, 2)] + [down(n) for n in (3, 4)] + [up(5, 100)], uplink="PoE Switch"))
    devices[5]["ports"][4]["max"] = 2500
    for i, d in enumerate(devices, 1):
        d["mac"] = f"02:00:00:00:00:0{i}"
    mac = [d["mac"] for d in devices]
    link = {1: (0, 11, 1, 10000), 2: (1, 2, 9, 10000), 3: (2, 5, 1, 2500), 4: (2, 6, 1, 2500), 5: (2, 8, 5, 100)}
    classic = []
    for i, d in enumerate(devices):
        blocked = {(1, 5), (2, 10)} if i in (1, 2) else set()
        classic.append({
            "mac": d["mac"], "type": ["udm", "usw", "usw", "uap", "uap", "usw"][i], "state": 1,
            "uplink": {"uplink_mac": mac[link[i][0]], "uplink_remote_port": link[i][1], "port_idx": link[i][2],
                       "speed": link[i][3], "max_speed": 2500 if i > 2 else 10000, "type": "wire"} if i in link else {},
            "ports": [{"port_idx": p["idx"], "up": p["state"] == "UP", "speed": p["speed"] or 0,
                       "stp_state": "discarding" if (i, p["idx"]) == (2, 10) and blocked else "forwarding",
                       **({"poe_power": f"{9 + p['idx'] * 0.7:.2f}"} if i == 2 and p["idx"] in (5, 6, 8) else {})}
                      for p in d["ports"]],
            "lldp": [{"chassis_id": mac[2], "local_port_idx": 5, "port_id": "Port 10"}] if i == 1 else []})

    def wired(n, name, ip, sw, port, net="Default", vlan=1, rate=None):
        return {"mac": f"02:00:00:00:01:{n:02x}", "name": name, "ip": ip, "is_wired": True, "sw_mac": mac[sw],
                "sw_port": port, "network": net, "vlan": vlan, "wired_rate_mbps": rate}

    sta = [wired(i, f"pve{i}", f"192.168.1.{10 + i}", 2, i) for i in (1, 2, 3)]
    sta += [wired(10, "docker-host", "192.168.1.50", 2, 1), wired(11, "web-host", "192.168.30.51", 2, 2, "IoT", 30),
            wired(12, "backup-server", "192.168.1.60", 2, 3), wired(13, "Main NAS", "192.168.1.20", 1, 3),
            wired(14, "Main-NAS", "192.168.1.21", 1, 4), wired(15, "Desktop PC", "192.168.1.30", 1, 7),
            wired(16, "Printer", "192.168.1.31", 5, 1), wired(17, "TV", "192.168.30.32", 5, 2, "IoT", 30),
            wired(18, "Garage Camera", "192.168.20.40", 2, 4, "Cameras", 20)]
    wifi_names = ["Laptop", "Phone", "Tablet", "Speaker", "Doorbell", "Thermostat", "Watch", "Guest phone"]
    for i in range(20):
        ssid, net, vlan = [("Home", "Default", 1), ("Home", "Default", 1), ("IoT", "IoT", 30),
                           ("Guest", "Guest", 99)][i % 4 if i < 14 else i % 3]
        sta.append({"mac": f"02:00:00:00:02:{i:02x}", "name": f"{wifi_names[i % 8]} {i + 1}", "is_wired": False,
                    "ip": f"192.168.{vlan}.{100 + i}", "ap_mac": mac[3 + (i // 2) % 2], "essid": ssid, "network": net,
                    "vlan": vlan, "signal": -45 - i})
    names = ["Laptop", "Phone", "Tablet", "TV", "Printer", "Doorbell", "Camera", "Speaker", "NAS", "Desktop"]
    client_list = [{"name": f"{n} {i}", "type": "Wireless" if i % 3 else "Wired", "ip": f"192.168.1.{100 + i}",
                    "since": "2026-12-04T08:00:00Z", "via": devices[3 + i % 2]["name"] if i % 3 else "PoE Switch",
                    "access": "DEFAULT"} for i, n in enumerate(names * 2)]
    return {
        "version": "11.1.61", "site": "Default", "devices": devices,
        "clients": len(client_list), "clients_by_type": {"Wireless": 13, "Wired": 7}, "client_list": client_list,
        "networks": [{"name": "Default", "vlan": 1, "enabled": True, "default": True, "management": "GATEWAY"},
                     {"name": "IoT", "vlan": 30, "enabled": True, "default": False, "management": "GATEWAY"},
                     {"name": "Cameras", "vlan": 20, "enabled": True, "default": False, "management": "GATEWAY"},
                     {"name": "Guest", "vlan": 99, "enabled": True, "default": False, "management": "GATEWAY"}],
        "wifi": [{"name": "Home", "enabled": True, "security": "WPA3 PERSONAL", "bands": [2.4, 5, 6], "network": "Default"},
                 {"name": "IoT", "enabled": True, "security": "WPA2 WPA3 PERSONAL", "bands": [2.4, 5], "network": "IoT"},
                 {"name": "Guest", "enabled": True, "security": "WPA2 WPA3 PERSONAL", "bands": [2.4, 5], "network": "Guest"}],
        "ups": [{
            "name": "Rack UPS", "model": "USWDA26", "ip": "192.168.1.246", "online": True, "firmware": "1.6.9",
            "on_battery": False, "charging": True, "battery_pct": 100, "runtime_s": 3420 + int(_wave(7, 60, 30)),
            "load_w": 140 + int(_wave(3, 6, 4)), "budget_w": 1000, "load_pct": 14.2, "output_v": 237.6, "input_v": 237.6,
            "current_a": 0.9, "power_factor": 0.65, "batteries_ready": 1, "batteries": 1, "anomaly": 0,
            "last_self_test": time.time() - 3 * 86400, "self_test_interval_s": 2592000, "shutdown_minutes": 10,
            "power_cycle_on_restore": True,
            "outlets": [{"index": i, "name": n, "on": True, "battery": i <= 4} for i, n in enumerate(
                ["Gateway", "Core Switch", "PoE Switch", "Main NAS", "Outlet 5", "Outlet 6", "Outlet 7", "Outlet 8"], 1)],
        }],
        "_topology": {"devices": classic, "clients": sta},
    }


def protect() -> dict:
    base = {"battery": None, "battery_low": False, "signal": None, "rssi": None}
    cams = [{**base, "id": f"cam{i}", "kind": "Camera", "name": n, "model": m, "state": "online", "mic": True,
             "hdr": "auto", "video_mode": "default", "smart": s, "smart_audio": ["smoke", "baby_cry"],
             "package_cam": i == 1, "speaker": i == 1, "snapshot": True}
            for i, (n, m, s) in enumerate([("Front Door", "UVC G4 Doorbell Pro", ["person", "vehicle", "package"]),
                                            ("Driveway", "UVC G6 Instant", ["person", "vehicle", "animal"])], 1)]
    sensors = [{**base, "id": f"s{i}", "kind": "Sensor", "name": n, "model": "USL-Entry", "state": "online",
                "battery": b, "battery_low": b < 20, "signal": 100 - i * 4, "rssi": -30 - i * 4, "open": o, "motion": False,
                "mount": "door", "temperature": None, "humidity": None, "light": None, "env": False, "leak": False,
                "tamper": False, "alarm": False, "open_changed": None}
               for i, (n, b, o) in enumerate([("Front Door", 88, False), ("Back Door", 74, False), ("Kitchen Window", 17, True)], 1)]
    sensors.append({**base, "id": "s9", "kind": "Sensor", "name": "Box Room Climate", "model": "USL-Environmental",
                    "state": "online", "battery": 96, "signal": 100, "rssi": -29, "open": None, "motion": False,
                    "mount": "none", "temperature": round(_wave(1, 0.5, 0.05) * 40, 1), "humidity": 51, "light": 0,
                    "env": True, "leak": False, "tamper": False, "alarm": False, "open_changed": None})
    others = [
        {**base, "id": "l1", "kind": "Light", "name": "Garden Floodlight", "model": "UP FloodLight", "state": "online",
         "on": False, "dark": False, "mode": "motion", "when": "dark", "pir": 80, "duration": 15000,
         "last_motion": time.time() - 5400, "motion": False},
        {**base, "id": "c1", "kind": "Chime", "name": "Hall Chime", "model": "UP Chime", "state": "online",
         "cameras": 1, "volume": 100},
        {**base, "id": "r1", "kind": "Siren", "name": "Front Siren", "model": "UP-Siren-PoE", "state": "online",
         "volume": 50, "active": False, "connection": "wired"},
    ]
    return {"version": "7.4.114", "errors": [], "devices": cams + sensors + others, "fetched": time.time(),
            "nvr": {"name": "Gateway", "model": "UDM-PRO-SE", "external_alarm": True, "arm_status": "disabled",
                    "breach": False}}


def github() -> dict:
    now = time.strftime("%Y-%m-%dT%H:%M:%SZ", time.gmtime(time.time() - 3600 * 5))
    return {"repos": [
        {"name": "labsight", "full_name": "example/labsight",
         "url": "https://github.com/example/labsight",
         "description": "Self-hosted homelab dashboard", "private": False, "language": "Python", "stars": 12,
         "pushed_at": now, "release": {"tag": "v1.1.0", "url": "https://github.com/example/labsight",
                                       "published": now},
         "ci": {"status": "completed", "conclusion": "success", "url": "https://github.com/example/labsight",
                "name": "CI", "when": now}, "open_prs": 1, "dependabot_alerts": 0,
         "dependency_prs": [{"title": "Bump uvicorn from 0.55.0 to 0.56.0", "url": "https://github.com/example", "number": 12}]},
        {"name": "proxmox-rolling-update", "full_name": "example/proxmox-rolling-update",
         "url": "https://github.com/example/proxmox-rolling-update",
         "description": "Update a Proxmox cluster one node at a time", "private": True, "language": "Shell",
         "stars": 0, "pushed_at": now, "release": None,
         "ci": {"status": "completed", "conclusion": "success", "url": "https://github.com/example",
                "name": "CI", "when": now}, "open_prs": 0, "dependabot_alerts": 0},
    ]}


def services() -> dict:
    rows = [
        ("Proxmox", "https://192.168.1.11:8006", "Infrastructure", "server"),
        ("Backup Server", "https://192.168.1.60:8007", "Infrastructure", "archive"),
        ("UniFi", "https://192.168.1.1", "Infrastructure", "network"),
        ("Portainer", "https://192.168.1.50:9443", "Infrastructure", "box"),
        ("Home Assistant", "http://192.168.1.20:8123", "Home", "home"),
        ("Immich", "http://192.168.1.50:2283", "Media", "image"),
        ("Jellyfin", "http://192.168.1.50:8096", "Media", "play"),
        ("Guacamole", "http://192.168.1.82:8080/guacamole", "Access", "terminal"),
    ]
    return {"services": [{"name": n, "url": u, "group": g, "icon": i, "description": None,
                          "state": "up", "code": 200, "ms": random.randint(3, 40)} for n, u, g, i in rows]}


def websites() -> dict:
    now = time.time()
    iso = lambda t: time.strftime("%Y-%m-%dT%H:%M:%SZ", time.gmtime(t))  # noqa: E731
    hdrs = {h: True for h in ("content-security-policy", "strict-transport-security", "x-content-type-options",
                              "x-frame-options", "referrer-policy")}
    return {"sites": [
        {"name": "example.com", "url": "https://example.com",
         "http": {"state": "up", "code": 200, "ms": random.randint(40, 120), "headers": hdrs},
         "cert": {"days": 71, "expires": now + 71 * 86400, "issuer": "Google Trust Services"},
         "redirects": [{"url": "https://www.example.com", "code": 301, "location": "https://example.com/"}],
         "github": {"repo": "example/website", "url": "https://github.com/example/website", "pushed_at": iso(now - 7200),
                    "ci": {"status": "completed", "conclusion": "success", "url": "https://github.com/example/website",
                           "when": iso(now - 7000)}},
         "cloudflare": {"deploy": {"when": iso(now - 6900), "source": "wrangler", "trigger": "deployment", "message": ""},
                        "domain": {"expires": iso(now + 540 * 86400), "auto_renew": True, "locked": True, "status": "active"},
                        "traffic": {"requests": 1840, "cached": 1312, "threats": 3, "visitors": 214}}},
    ]}


def pve_updates() -> dict:
    pk = [{"name": "pve-manager", "current": "9.3.1", "latest": "9.3.2", "priority": "optional", "origin": "Proxmox"},
          {"name": "proxmox-kernel-7.0", "current": "7.0.14-32", "latest": "7.0.15-1", "priority": "optional", "origin": "Proxmox"},
          {"name": "openssl", "current": "3.5.1-1", "latest": "3.5.1-2", "priority": "important", "origin": "Debian"}]
    return {"nodes": [{"node": f"pve{i}", "error": None, "packages": pk} for i in (1, 2, 3)]}


def disks() -> dict:
    def d(node, dev, model, used_for, size_tb, used, temp, hours, unsafe, life=None):
        return {"node": node, "dev": dev, "model": model, "serial": f"DEMO{node}{dev[-3:]}", "type": "nvme",
                "size": int(size_tb * 1e12), "used_for": used_for, "health": "PASSED",
                "life_left_pct": 100 - used if life is None else life, "critical_warning": 0, "temp_c": temp,
                "spare_pct": 100, "spare_threshold_pct": 10, "used_pct": used, "power_on_hours": hours,
                "unsafe_shutdowns": unsafe, "media_errors": 0, "power_cycles": 60}
    return {"disks": [
        d("pve1", "/dev/nvme0n1", "Samsung SSD 990 PRO 2TB", "ZFS", 2, 2, 38, 4210, 12),
        d("pve1", "/dev/nvme1n1", "KIOXIA KXG80 1TB", "BIOS boot", 1, 1, 33, 10526, 39),
        d("pve2", "/dev/nvme0n1", "Samsung SSD 990 PRO 2TB", "BIOS boot", 2, 3, 41, 6120, 8),
        d("pve2", "/dev/nvme1n1", "Samsung SSD 990 PRO 2TB", "ZFS", 2, 4, 44, 6120, 8),
        d("pve3", "/dev/nvme0n1", "Samsung SSD 990 PRO 2TB", "BIOS boot", 2, 2, 36, 5980, 5),
        d("pve3", "/dev/nvme1n1", "Samsung SSD 980 PRO 2TB", "ZFS", 2, 83, 52, 21400, 61),
    ]}


def snapshots() -> dict:
    now = time.time()
    return {"guests": 7, "snapshots": [
        {"vmid": 200, "guest": "homeassistant", "type": "VM", "node": "pve3", "name": "before-2026-12",
         "time": now - 2 * 86400, "description": "before the December update", "ram": False},
        {"vmid": 101, "guest": "docker", "type": "VM", "node": "pve1", "name": "pre-immich-upgrade",
         "time": now - 23 * 86400, "description": "", "ram": True},
    ]}


def unas() -> dict:
    def hdd(slot, temp):
        return {"slot": str(slot), "cache": False, "type": "HDD", "model": "ST12000NM021J", "size": 12_000_138_625_024,
                "state": "optimal", "temp_c": temp, "power_on_hours": 4552, "bad_sectors": 0, "uncorrectable": 0,
                "smart_read_errors": 0, "life_left_pct": None, "health_score": 5, "risks": [], "hot_spare": False}

    def ssd(slot, hours):
        return {"slot": str(slot), "cache": True, "type": "SSD", "model": "KIOXIA KXG80 1TB", "size": 1_024_209_543_168,
                "state": "optimal", "temp_c": 37, "power_on_hours": hours, "bad_sectors": 0, "uncorrectable": 0,
                "smart_read_errors": 0, "life_left_pct": 99, "health_score": 5, "risks": [], "hot_spare": False}
    return {"pools": [{"number": 1, "status": "fullyOperational", "data_status": "fullyOperational",
                       "capacity": 35_800_000_000_000, "usage": 7_900_000_000_000,
                       "raid": [{"level": "raid5", "can_lose": 1, "expected_can_lose": 1, "progress": None}],
                       "cache": {"status": "fullyOperational", "mode": "readOnly"},
                       "scrub": {"status": "idle", "last": "optimal", "last_at": None, "next": None}}],
            "disks": [hdd(1, 28), hdd(2, 29), hdd(3, 29), hdd(4, 29), ssd(1, 8373), ssd(2, 6402)]}


def portainer_updates() -> dict:
    return {"instances": [
        {"name": "docker-host", "url": "https://192.168.1.50:9443", "server": "2.45.4", "latest": "2.46.0", "update": True,
         "images": [{"container": "jellyfin", "image": "jellyfin/jellyfin:latest", "outdated": True, "stack": "jellyfin"},
                    {"container": "immich_server", "image": "ghcr.io/immich-app/immich-server:release", "outdated": False,
                     "stack": "immich"}]}]}


def mcp() -> dict:
    now = time.time()
    tools = ["lab_overview", "backup_status", "list_alerts", "container_status", "pending_updates"]
    recent = [{"t": now - i * 1900, "tool": tools[i % len(tools)], "ok": i != 7, "ms": 40 + (i * 13) % 90}
              for i in range(20)]
    days = {time.strftime("%Y-%m-%d", time.gmtime(now - d * 86400)): [6, 14, 3, 0, 9, 21, 12][d % 7]
            for d in range(13, -1, -1)}
    return {"version": "0.2.0", "started": now - 3 * 86400, "uptime_seconds": 3 * 86400, "calls_total": 87,
            "errors_total": 1, "per_tool": {"lab_overview": 34, "backup_status": 19, "list_alerts": 15,
                                            "container_status": 11, "pending_updates": 8},
            "per_day": days, "recent": recent,
            "auth_failures": {"total": 2, "last_hour": 0, "last_24h": 0, "last_at": now - 2 * 86400}}


SOURCES = {"websites": websites, "proxmox": proxmox, "pbs": pbs, "portainer": portainer, "homeassistant": homeassistant,
           "unifi": unifi, "protect": protect, "github": github, "services": services, "mcp": mcp,
           "pve_updates": pve_updates, "portainer_updates": portainer_updates, "disks": disks, "unas": unas, "snapshots": snapshots}


def nut() -> dict:
    """A second UPS, read over NUT. Like many models it doesn't report its load."""
    from .connectors.nut import parse
    return {"ups": [parse("Server UPS", "192.168.1.13", {
        "ups.status": "OL", "ups.model": "Smart-UPS 750", "ups.firmware": "UPS 06.0 / ID=1", "battery.charge": "100",
        "battery.runtime": str(8000 + int(_wave(5, 120, 60))), "battery.voltage": "27.1"})]}


SOURCES["nut"] = nut


def network_events() -> list[dict]:
    """Sample rendered UniFi events for the machine API in demo mode (newest first)."""
    now = int(time.time())
    rows = []
    for k, (key, title, text, client) in enumerate([
        ("CLIENT_DISCONNECTED_WIRELESS_2", "WiFi Client Disconnected",
         "Front Doorbell disconnected from Cameras. Time Connected: 3h 2m. Last Connected To: AP Hall at -61 dBm.",
         "Front Doorbell"),
        ("CLIENT_CONNECTED_WIRELESS_2", "WiFi Client Connected",
         "Front Doorbell connected to Cameras on AP Hall. IP: 192.0.2.15", "Front Doorbell"),
        ("CLIENT_ROAMED_2", "WiFi Client Roamed", "Laptop roamed from AP Hall to AP Office.", "Laptop"),
        ("CLIENT_DISCONNECTED_WIRED_2", "Wired Client Disconnected",
         "pve2 disconnected from Servers on Core Switch Port 2.", "pve2"),
    ]):
        rows.append({"time": now - 300 * k, "key": key, "category": "CLIENT_DEVICES",
                     "subcategory": "MONITORING_WIFI", "severity": "LOW", "title": title, "text": text,
                     "client": client})
    return rows


# ---------------------------------------------------------------- history (2.0.0): 30 made-up days
def _shape(seed: float, t: float, base: float, amp: float, noise: float = 0.0) -> float:
    """Daily rhythm plus a slower wobble, deterministic per seed so screenshots don't jump around."""
    day = math.sin((t / 86400 + seed) * 2 * math.pi)
    week = math.sin((t / 604800 + seed * 3) * 2 * math.pi)
    jitter = math.sin(t / 997 + seed * 7) * math.sin(t / 313 + seed)
    return base + amp * (0.7 * day + 0.3 * week) + noise * jitter


def _filling(age_days: float) -> float:
    """Share of today's storage use at some age: about 0.6 % less per day, never below a fifth."""
    return max(0.2, 1 - age_days * 0.006)


def history_value(key: str, unit: str, now_value: float, t: float) -> float:
    """A believable past value for a metric, ending at today's demo value: storage grows, the rest wobbles."""
    seed = sum(map(ord, key)) % 23
    age_days = (time.time() - t) / 86400
    if unit == "bool":
        return 0.0 if key.startswith("service/") and seed % 5 == 0 and 4.30 < age_days < 4.33 else now_value
    if key.startswith("storage/"):
        return now_value * _filling(age_days)
    if key.endswith("/used_pct"):
        return max(0.0, now_value - age_days * (0.05 + seed % 4 * 0.12) + _shape(seed, t, 0, 0.2))
    if key.endswith("/used"):
        return max(0.0, now_value * (1 - age_days * 0.006))
    if key.endswith("/wear"):
        return max(0.0, now_value - age_days * 0.01)
    if unit == "count":
        return float(max(0, round(_shape(seed, t, now_value, now_value * 0.12 if now_value > 5 else 0))))
    if key.endswith("/battery"):
        return now_value
    if unit == "%":
        return max(0.0, min(100.0, _shape(seed, t, now_value, 2, 1)))
    if key.startswith("alerts/"):
        return 1.0 if key.endswith("warning") and 9.2 < age_days < 9.6 else 0.0
    return max(0.0, _shape(seed, t, now_value, abs(now_value) * 0.08, abs(now_value) * 0.03))


def history_events(now: float) -> list[dict]:
    day = 86400
    out = []
    for d in range(30):
        t = now - d * day
        start = t - t % day + 3600            # 01:00 UTC
        out.append({"ts": start + 900, "kind": "backup", "level": "info", "text": "Backup: all guests on pve1, pve2, pve3",
                    "ref": f"demo:backup:{d}"})
    out += [
        {"ts": now - 4.32 * day, "kind": "alert", "level": "critical", "text": "Alert: Media is down", "ref": "demo:a1"},
        {"ts": now - 4.30 * day, "kind": "alert", "level": "ok", "text": "Cleared: Media is down", "ref": "demo:a2"},
        {"ts": now - 6.5 * day, "kind": "migration", "level": "info", "text": "Migrated: webhost on pve3", "ref": "demo:m1"},
        {"ts": now - 6.49 * day, "kind": "power", "level": "info", "text": "Rebooted: pve2 (kernel update)", "ref": "demo:p1"},
        {"ts": now - 9.6 * day, "kind": "alert", "level": "warning", "text": "Alert: pve1 nvme0n1 at 71 °C", "ref": "demo:a3"},
        {"ts": now - 9.2 * day, "kind": "alert", "level": "ok", "text": "Cleared: pve1 nvme0n1 at 71 °C", "ref": "demo:a4"},
        {"ts": now - 2.1 * day, "kind": "network", "level": "warning",
         "text": "Front Doorbell disconnected from Cameras. Last connected to AP Hall.", "ref": "demo:n1"},
        {"ts": now - 2.09 * day, "kind": "update", "level": "info", "text": "Packages upgraded on pve1", "ref": "demo:u1"},
        {"ts": now - 0.2 * day, "kind": "power", "level": "info", "text": "Started: photos on pve2", "ref": "demo:p2"},
    ]
    return out


def seed_history(store, current: list[tuple], days: int = 30) -> None:  # noqa: ANN001 (history.Store)
    """Fill an empty demo database with 5-minute samples for `days`, for the same metrics the recorder sees
    in demo mode (current: history.samples() on the demo data), rolled up like real data."""
    if store.meta("demo_seeded") or not current:
        return
    now = time.time()
    start = now - days * 86400
    first = start - start % 300
    times = [first + i * 300 for i in range(int((now - 300 - first) // 300))]
    store.write_many((t, [(k, label, unit, grp, history_value(k, unit, v, t)) for k, label, unit, grp, v in current])
                     for t in times)
    store.rollup(now, since=start)
    store.add_events(history_events(now))
    store.meta("demo_seeded", str(int(now)))


def rrd(kind: str, name: str, frame: str) -> list[dict]:
    """Proxmox-style RRD rows for a demo node or guest, or for a storage (name: its history key, without the field)."""
    span = {"hour": 3600, "day": 86400, "week": 7 * 86400, "month": 31 * 86400, "year": 366 * 86400}[frame]
    step = span / 70
    now = time.time()
    if kind == "storage":
        _, sid, *node = name.split("/")
        s = next(x for x in proxmox()["storage"] if x["storage"] == sid and (not node or x["node"] == node[0]))
        # The demo lab is 200 days old: no data before that, like a pool that was created then.
        return [{"time": int(t), "total": s["maxdisk"], "used": s["disk"] * _filling((now - t) / 86400)}
                for t in (now - span + i * step for i in range(70)) if now - t < 200 * 86400]
    seed = sum(map(ord, name)) % 17
    rows = []
    for i in range(70):
        t = now - span + i * step
        cpu = max(0.005, min(0.95, _shape(seed, t, 0.12 if kind == "node" else 0.06, 0.06, 0.04)))
        net = max(0.0, _shape(seed + 1, t, 2.5e6, 1.5e6, 0.8e6))
        row = {"time": int(t), "cpu": cpu, "netin": net, "netout": net * 0.6}
        if kind == "node":
            row |= {"memused": _shape(seed + 2, t, 0.45, 0.05, 0.01) * 64 * GB, "memtotal": 64 * GB,
                    "loadavg": cpu * 20, "iowait": cpu / 20}
        else:
            row |= {"mem": _shape(seed + 2, t, 0.55, 0.08, 0.02) * 8 * GB, "maxmem": 8 * GB,
                    "diskread": net * 0.3, "diskwrite": net * 0.5}
        rows.append(row)
    return rows
