"""UniFi Network official Integration API (API key from Settings > Integrations).
Reads devices with live statistics, ports and radios, clients, networks (VLANs) and Wi-Fi.
UniFi UPS units (battery, runtime, load, outlets) come from the classic stat/device call, which
accepts the same read-only API key; if it doesn't, the UPS list is just empty."""

from __future__ import annotations

import asyncio
import logging

from .base import ConnectorError, client, get_json, require

log = logging.getLogger(__name__)
BASE = "/proxy/network/integration/v1"


async def _opt(c, path: str, **params):
    try:
        return await get_json(c, path, **params)
    except ConnectorError:
        return None


def _iface(obj, kind: str) -> list:
    """interfaces.<kind> from a device detail/statistics record. In the device *list* UniFi sends
    `interfaces` as a list of names (e.g. ["ports", "radios"]), so anything that isn't a dict is ignored."""
    ifs = (obj or {}).get("interfaces") if isinstance(obj, dict) else None
    out = ifs.get(kind) if isinstance(ifs, dict) else None
    return out if isinstance(out, list) else []


def _ports(detail: dict) -> list[dict]:
    ports = _iface(detail, "ports")
    out = []
    for p in ports:
        if not isinstance(p, dict):
            continue
        poe = p.get("poe") if isinstance(p.get("poe"), dict) else {}
        out.append({
            "idx": p.get("idx"), "state": p.get("state"), "connector": p.get("connector"),
            "speed": p.get("speedMbps"), "max": p.get("maxSpeedMbps"),
            "poe": poe.get("state") or (poe.get("enabled") and "ON") or None,
        })
    return sorted(out, key=lambda x: x["idx"] or 0)


BATTERY_OUTLET = 0x8  # bit in outlet_caps: outlet is battery-backed (the others are surge-only)


def _num(v):
    return v if isinstance(v, (int, float)) and not isinstance(v, bool) else None


def ups_from_stat(rows) -> list[dict]:
    """UPS records (anything with a vbms_table) from /api/s/<site>/stat/device, reduced to what Labsight shows."""
    out = []
    for d in rows or []:
        vb = d.get("vbms_table") if isinstance(d, dict) else None
        if not isinstance(vb, dict):
            continue
        bp = vb.get("battpool") if isinstance(vb.get("battpool"), dict) else {}
        budget, load = _num(bp.get("device_total_power_budget")), _num(bp.get("device_total_power_output"))
        runtime = _num(bp.get("timeToRemain"))
        outlets = [{"index": o.get("index"), "name": o.get("name") or f"Outlet {o.get('index')}",
                    "on": bool(o.get("relay_state")),
                    "battery": bool((_num(o.get("outlet_caps")) or 0) & BATTERY_OUTLET)}
                   for o in d.get("outlet_table") or [] if isinstance(o, dict)]
        interval = _num((d.get("vbms_override") or {}).get("self_test_interval"))
        out.append({
            "name": (d.get("name") or d.get("model") or "UPS").strip(), "model": d.get("model"), "ip": d.get("ip"),
            "online": d.get("state") == 1, "firmware": d.get("version"),
            "on_battery": bool(vb.get("is_battery_mode")), "charging": bool(bp.get("ischarging")),
            "battery_pct": _num(bp.get("batteryLevel")),
            "runtime_s": runtime if runtime is not None and runtime >= 0 else None,
            "load_w": load, "budget_w": budget,
            "load_pct": round(load / budget * 100, 1) if load is not None and budget else None,
            "output_v": _num(bp.get("device_output_voltage")), "input_v": _num(bp.get("device_bypass_voltage")),
            "current_a": _num(bp.get("device_output_current")),
            "power_factor": _num(bp.get("device_total_power_factor")),
            "batteries_ready": _num(bp.get("readycnt")), "batteries": _num(bp.get("batt_available_cnt")),
            "anomaly": _num(vb.get("bms_run_anomaly")) or 0,
            "last_self_test": _num(vb.get("last_self_test_timestamp")),
            "self_test_interval_s": interval,
            "shutdown_minutes": _num(d.get("ups_shutdown_remaining_minutes")),
            "power_cycle_on_restore": bool(d.get("outlet_power_cycle_on_ac_recovery_enabled")),
            "outlets": sorted(outlets, key=lambda o: o["index"] or 0),
        })
    return out


def _radios(detail: dict, stats: dict) -> list[dict]:
    radios = _iface(detail, "radios")
    retries = {r.get("frequencyGHz"): r.get("txRetriesPct") for r in _iface(stats, "radios") if isinstance(r, dict)}
    return [{"ghz": r.get("frequencyGHz"), "channel": r.get("channel"), "width": r.get("channelWidthMHz"),
             "standard": r.get("wlanStandard"), "retries": retries.get(r.get("frequencyGHz"))}
            for r in radios if isinstance(r, dict)]


async def fetch(cfg: dict) -> dict:
    require(cfg, "url", "api_key")
    headers = {"X-API-KEY": cfg["api_key"], "Accept": "application/json"}
    sem = asyncio.Semaphore(4)  # stay polite to the console

    async with client(cfg["url"], headers, cfg.get("verify_tls", True)) as c:

        async def get(path: str, **params):
            async with sem:
                return await _opt(c, path, **params)

        info, sites = await asyncio.gather(get_json(c, f"{BASE}/info"), get_json(c, f"{BASE}/sites", limit=50))
        site_list = sites.get("data", [])
        wanted = cfg.get("site")
        site = next((s for s in site_list if wanted in (s.get("name"), s.get("internalReference"), s.get("id"))),
                    site_list[0] if site_list else None)
        if not site:
            return {"version": info.get("applicationVersion"), "site": None, "devices": [], "clients": 0}
        sid = site["id"]
        devices = await get_json(c, f"{BASE}/sites/{sid}/devices", limit=200)
        dev_list = [d for d in devices.get("data", []) or [] if isinstance(d, dict)]
        missing = [d.get("name") or d.get("model") or "?" for d in dev_list if not d.get("id")]
        if missing:
            # Seen on UniFi Network after changing a device's IP settings: the device list returns
            # some records without an id. Show them from the list fields (no ports/radios/stats).
            log.warning("unifi: %d device record(s) without an id: %s", len(missing), ", ".join(missing))
        site_ref = site.get("internalReference") or "default"

        async def _nothing():
            return None

        details, stats, clients, networks, wifi, classic = await asyncio.gather(
            asyncio.gather(*(get(f"{BASE}/sites/{sid}/devices/{d['id']}") if d.get("id") else _nothing()
                             for d in dev_list)),
            asyncio.gather(*(get(f"{BASE}/sites/{sid}/devices/{d['id']}/statistics/latest") if d.get("id")
                             else _nothing() for d in dev_list)),
            get(f"{BASE}/sites/{sid}/clients", limit=200),
            get(f"{BASE}/sites/{sid}/networks", limit=100),
            get(f"{BASE}/sites/{sid}/wifi/broadcasts", limit=100),
            get(f"/proxy/network/api/s/{site_ref}/stat/device"),
        )

    names = {d["id"]: d.get("name") or d.get("model") for d in dev_list if d.get("id")}
    client_rows = (clients or {}).get("data", [])
    per_device: dict[str, int] = {}
    for cl in client_rows:
        per_device[cl.get("uplinkDeviceId")] = per_device.get(cl.get("uplinkDeviceId"), 0) + 1

    dev = []
    for d, det, st in zip(dev_list, details, stats, strict=True):
        det, st = (det if isinstance(det, dict) else {}), (st if isinstance(st, dict) else {})
        uplink = st.get("uplink") or {}
        dev.append({
            "id": d.get("id") or f"mac:{d.get('macAddress') or d.get('name')}",
            "name": (d.get("name") or "").strip(), "model": d.get("model"),
            "ip": d.get("ipAddress"), "mac": d.get("macAddress"), "state": d.get("state"),
            "features": d.get("features") or [],
            "firmware": d.get("firmwareVersion"), "update": bool(d.get("firmwareUpdatable")),
            "uptime": st.get("uptimeSec"), "cpu": st.get("cpuUtilizationPct"), "mem": st.get("memoryUtilizationPct"),
            "load": st.get("loadAverage5Min"), "tx": uplink.get("txRateBps"), "rx": uplink.get("rxRateBps"),
            "uplink_to": names.get((det.get("uplink") or {}).get("deviceId")),
            "ports": _ports(det), "radios": _radios(det, st), "clients": per_device.get(d.get("id"), 0),
        })
    dev.sort(key=lambda x: (x["state"] != "ONLINE", x["name"] or ""))

    by_type: dict[str, int] = {}
    rows = []
    for cl in client_rows:
        t = (cl.get("type") or "OTHER").title()
        by_type[t] = by_type.get(t, 0) + 1
        rows.append({"name": cl.get("name") or cl.get("macAddress"), "type": t, "ip": cl.get("ipAddress"),
                     "since": cl.get("connectedAt"), "via": names.get(cl.get("uplinkDeviceId")),
                     "access": (cl.get("access") or {}).get("type")})
    rows.sort(key=lambda r: (r["via"] or "~", r["name"] or ""))

    net_rows = [{"id": n.get("id"), "name": n.get("name"), "vlan": n.get("vlanId"), "enabled": n.get("enabled"),
                 "default": n.get("default"), "management": n.get("management")}
                for n in (networks or {}).get("data", [])]
    net_names = {n["id"]: n["name"] for n in net_rows}
    default_net = next((n["name"] for n in net_rows if n.get("default")), None) or next(
        (n["name"] for n in net_rows if n.get("vlan") == 1), "default")
    net_rows.sort(key=lambda n: n["vlan"] if isinstance(n["vlan"], int) else 0)
    wifi_rows = [{"name": w.get("name"), "enabled": w.get("enabled"),
                  "security": ((w.get("securityConfiguration") or {}).get("type") or "").replace("_", " "),
                  "bands": w.get("broadcastingFrequenciesGHz") or [],
                  "network": net_names.get((w.get("network") or {}).get("networkId"), default_net)}
                 for w in (wifi or {}).get("data", [])]

    for n in net_rows:
        n.pop("id", None)
    return {
        "version": info.get("applicationVersion"), "site": site.get("name"), "devices": dev,
        "clients": (clients or {}).get("totalCount", len(client_rows)), "clients_by_type": by_type,
        "client_list": rows, "networks": net_rows, "wifi": wifi_rows,
        "ups": ups_from_stat((classic or {}).get("data") if isinstance(classic, dict) else None),
    }
