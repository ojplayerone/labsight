"""UniFi Network official Integration API (API key from Settings > Integrations).
Reads devices with live statistics, ports and radios, clients, networks (VLANs) and Wi-Fi.
UniFi UPS units (battery, runtime, load, outlets) come from the classic stat/device call, which
accepts the same read-only API key; if it doesn't, the UPS list is just empty. The topology page uses the
same call plus stat/sta (clients), reduced to a few fields by app/topology.py."""

from __future__ import annotations

import asyncio
import logging
import re
import time

import httpx

from ..topology import trim_clients, trim_devices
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

        details, stats, clients, networks, wifi, classic, sta = await asyncio.gather(
            asyncio.gather(*(get(f"{BASE}/sites/{sid}/devices/{d['id']}") if d.get("id") else _nothing()
                             for d in dev_list)),
            asyncio.gather(*(get(f"{BASE}/sites/{sid}/devices/{d['id']}/statistics/latest") if d.get("id")
                             else _nothing() for d in dev_list)),
            get(f"{BASE}/sites/{sid}/clients", limit=200),
            get(f"{BASE}/sites/{sid}/networks", limit=100),
            get(f"{BASE}/sites/{sid}/wifi/broadcasts", limit=100),
            get(f"/proxy/network/api/s/{site_ref}/stat/device"),
            get(f"/proxy/network/api/s/{site_ref}/stat/sta"),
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
        # Only for topology.py: main.py never sends keys that start with "_" to the browser.
        "_topology": {"devices": trim_devices((classic or {}).get("data") if isinstance(classic, dict) else None),
                      "clients": trim_clients((sta or {}).get("data") if isinstance(sta, dict) else None)},
    }


# ---------------------------------------------------------------- network events (1.18.0, machine API only)
SYSLOG = "/proxy/network/v2/api/site/{site}/system-log/all"
_ADDRESS_PARAMS = {"IP", "SUBNET", "MAC", "GATEWAY"}   # rendered as <ip>, never their values
_PLACEHOLDER = re.compile(r"\{([A-Z0-9_]+)\}")


def render_event(x: dict) -> dict:
    """A UniFi system-log record reduced to names: placeholders become the parameter's display name.
    Address parameters and any address left in a name are masked by the caller (redact)."""
    params = x.get("parameters") if isinstance(x.get("parameters"), dict) else {}

    def name(key: str) -> str:
        if key in _ADDRESS_PARAMS:
            return "<ip>"
        p = params.get(key)
        return str(p.get("name", "")) if isinstance(p, dict) else ""

    text = _PLACEHOLDER.sub(lambda m: name(m.group(1)), str(x.get("message_raw") or ""))
    title = _PLACEHOLDER.sub(lambda m: name(m.group(1)), str(x.get("title_raw") or ""))
    ts = x.get("timestamp")
    out = {"time": int(ts / 1000) if isinstance(ts, (int, float)) and ts > 1e11 else ts,
           "key": x.get("key"), "category": x.get("category"), "subcategory": x.get("subcategory"),
           "severity": x.get("severity"), "title": title, "text": text}
    for field, key in (("client", "CLIENT"), ("device", "DEVICE"), ("wlan", "WLAN"), ("network", "NETWORK"),
                       ("from_device", "DEVICE_FROM"), ("to_device", "DEVICE_TO"), ("port_device", "DEVICE_WITH_PORT")):
        if name(key):
            out[field] = name(key)
    return out


async def fetch_events(cfg: dict, hours: float, max_pages: int = 5, page_size: int = 200) -> list[dict]:
    """Network events of the last `hours` from the console's system log (newest first), rendered by name."""
    require(cfg, "url", "api_key")
    site = str(cfg.get("site_ref") or "default")
    if not re.fullmatch(r"[A-Za-z0-9_-]{1,40}", site):
        raise ConnectorError("bad site name")
    headers = {"X-API-KEY": cfg["api_key"], "Accept": "application/json", "Content-Type": "application/json"}
    now = int(time.time() * 1000)
    body = {"timestampFrom": now - int(hours * 3_600_000), "timestampTo": now, "pageSize": page_size}
    out: list[dict] = []
    async with client(cfg["url"], headers, cfg.get("verify_tls", True)) as c:
        for page in range(max_pages):
            try:
                r = await c.post(SYSLOG.format(site=site), json={**body, "pageNumber": page})
            except httpx.HTTPError as exc:
                raise ConnectorError(f"{type(exc).__name__} reading the UniFi system log") from None
            if r.status_code in (401, 403):
                raise ConnectorError(f"HTTP {r.status_code} on the UniFi system log: check the API key")
            if r.status_code != 200:
                raise ConnectorError(f"HTTP {r.status_code} on the UniFi system log (UniFi Network 9+ needed)")
            try:
                data = r.json()
            except ValueError:
                raise ConnectorError("non-JSON answer from the UniFi system log") from None
            rows = data.get("data") if isinstance(data, dict) else None
            if not isinstance(rows, list):
                raise ConnectorError("unexpected answer from the UniFi system log")
            out += [render_event(x) for x in rows if isinstance(x, dict)]
            if page + 1 >= int(data.get("total_page_count") or 0):
                break
    out.sort(key=lambda e: e.get("time") or 0, reverse=True)
    return out
