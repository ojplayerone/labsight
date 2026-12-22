"""Read-only lab summary for machine clients such as labsight-mcp (GET /api/v1/summary).

Security model:
- Off unless DASH_API_TOKEN is set (32+ characters). Without it the endpoint answers 404.
- Bearer token compared in constant time, optional source-IP allowlist (config.yaml api.from).
- Curated, not the raw cache: counts, states and names only. No IP addresses, MAC addresses,
  URLs of internal services, client lists, notes, camera snapshots or tokens.
- Physical-security data (UniFi Protect: alarm, sirens, door/motion sensors, cameras; Home
  Assistant entities and presence) is left out unless api.include_security is true, because it
  tells an outsider when a home is empty or unprotected.
"""
from __future__ import annotations

import time
from typing import Any

from .redact import redact

SECURITY_SOURCES = {"protect"}


def _pct(used: Any, total: Any) -> int | None:
    try:
        return round(100 * float(used) / float(total)) if total else None
    except (TypeError, ValueError):
        return None


def _data(cache: dict, name: str) -> dict:
    return (cache.get(name) or {}).get("data") or {}


def build(cache: dict, alerts: list[dict], updates: list[dict], *, site: str, version: str,
          include_security: bool = False) -> dict:
    now = time.time()
    out: dict[str, Any] = {
        "site": site,
        "labsight_version": version,
        "generated": int(now),
        "sources": {
            name: {"ok": bool(e.get("ok")), "error": e.get("error"),
                   "age_seconds": int(now - e["fetched"]) if e.get("fetched") else None}
            for name, e in sorted(cache.items())
            if include_security or name not in SECURITY_SOURCES
        },
        "alerts": [
            {"level": a["level"], "source": a["source"], "text": a["text"],
             **({"silenced": "acknowledged" if a.get("acked_at") else "muted"}
                if a.get("acked_at") or a.get("muted_until") else {})}
            for a in alerts if include_security or a.get("source") not in SECURITY_SOURCES
        ],
        "updates": [
            {k: u.get(k) for k in ("source", "name", "current", "latest", "detail", "help")
             if u.get(k) not in (None, "")}
            for u in updates
        ],
    }

    px = _data(cache, "proxmox")
    if px:
        out["compute"] = {
            "cluster": {"name": px.get("cluster", {}).get("name"), "quorate": px.get("cluster", {}).get("quorate")},
            "nodes": [{"name": n.get("name"), "status": n.get("status"),
                       "cpu_pct": round(100 * float(n.get("cpu") or 0)),
                       "mem_pct": _pct(n.get("mem"), n.get("maxmem")),
                       "uptime_hours": int((n.get("uptime") or 0) / 3600)} for n in px.get("nodes", [])],
            "guests": [{"id": g.get("vmid"), "name": g.get("name"), "type": g.get("type"), "status": g.get("status"),
                        "node": g.get("node"), "ha": g.get("hastate"),
                        "cpu_pct": round(100 * float(g.get("cpu") or 0), 1),
                        "mem_pct": _pct(g.get("mem"), g.get("maxmem")),
                        **{k: round(g[k]) for k in ("diskread_bps", "diskwrite_bps", "netin_bps", "netout_bps")
                           if isinstance(g.get(k), (int, float))}}
                       for g in px.get("guests", []) if not g.get("template")],
            "storage": [{"name": s.get("storage"), "node": s.get("node"),
                         "used_pct": _pct(s.get("disk"), s.get("maxdisk"))} for s in px.get("storage", [])],
            "replication_failing": [r.get("id") for r in px.get("replication", []) if r.get("fail_count")],
            # Detail for diagnosis (1.18.0): HA manager state and rules, every replication job, recent tasks.
            "ha": {**{k: (px.get("ha_manager") or {}).get(k) for k in ("quorum", "master", "fencing", "lrm", "rules")},
                   "services": [{k: h.get(k) for k in ("sid", "state", "node", "request")} for h in px.get("ha", [])]},
            "replication": [
                {"id": r.get("id"), "guest": r.get("guest"), "target": r.get("target"),
                 "last_sync_minutes_ago": round((now - r["last_sync"]) / 60) if r.get("last_sync") else None,
                 "duration_s": round(r["duration"], 1) if isinstance(r.get("duration"), (int, float)) else None,
                 "next_sync_in_minutes": round((r["next_sync"] - now) / 60)
                 if isinstance(r.get("next_sync"), (int, float)) else None,
                 "schedule": r.get("schedule"), "rate_mb_s": r.get("rate"),
                 "fail_count": r.get("fail_count") or 0, "error": redact(r.get("error"), 200) or None}
                for r in px.get("replication", [])],
            "recent_tasks": [
                {"upid": t.get("upid"), "type": t.get("type"), "id": t.get("id"), "node": t.get("node"),
                 "user": t.get("user"), "status": redact(t.get("status"), 120), "start": t.get("start"),
                 "duration_s": (t["end"] - t["start"]) if t.get("end") and t.get("start") else None}
                for t in px.get("recent_tasks", [])],
            "failed_tasks": [
                {"type": t.get("type"), "id": t.get("id"), "node": t.get("node"),
                 "status": redact(t.get("status"), 120), "time": t.get("time"), "cause": t.get("cause")}
                for t in px.get("failed_tasks", [])],
        }

    sn = _data(cache, "snapshots")
    if sn:
        out["snapshots"] = [{"guest": x.get("guest"), "id": x.get("vmid"), "name": x.get("name"), "time": x.get("time"),
                             "with_ram": x.get("ram")} for x in sn.get("snapshots", []) if not x.get("error")]

    un = _data(cache, "unas")
    if un:
        out["unas"] = {"pools": un.get("pools", []), "disks": un.get("disks", [])}   # already without serials

    dk = _data(cache, "disks")
    if dk:
        out["disks"] = [
            {k: d.get(k) for k in ("node", "model", "type", "used_for", "health", "life_left_pct", "used_pct",
                                   "temp_c", "spare_pct", "media_errors", "reallocated", "pending",
                                   "power_on_hours", "unsafe_shutdowns", "error")
             if d.get(k) not in (None, "")}
            for d in dk.get("disks", [])
        ]   # no serial numbers or device paths

    pb = _data(cache, "pbs")
    if pb:
        out["backups"] = {
            "datastores": [{"name": d.get("store"), "used_pct": _pct(d.get("used"), d.get("total"))}
                           for d in pb.get("datastores", [])],
            "guests": [{"guest": f"{b.get('type')}/{b.get('id')}", "comment": b.get("comment") or None,
                        "last_backup_hours_ago": round((now - b["last"]) / 3600, 1) if b.get("last") else None,
                        "snapshots": b.get("count")} for b in pb.get("backups", [])],
        }

    pt = _data(cache, "portainer")
    if pt:
        out["containers"] = []
        for inst in pt.get("instances", []):
            cs = [c for h in inst.get("hosts", []) for c in h.get("containers", [])]
            out["containers"].append({
                "host": inst.get("name"),
                "running": sum(1 for c in cs if c.get("state") == "running"),
                "total": len(cs),
                **({"hidden": inst["hidden"]} if inst.get("hidden") else {}),
                "containers": [{"name": c.get("name"), "state": c.get("state"), "status": c.get("status"),
                                "stack": c.get("stack")} for c in cs],
            })

    un = _data(cache, "unifi")
    if un:
        out["network"] = {
            "devices": [{"name": d.get("name"), "model": d.get("model"), "state": d.get("state"),
                         "firmware": d.get("firmware"), "update_available": bool(d.get("update")),
                         "clients": d.get("clients")} for d in un.get("devices", [])],
            "clients": un.get("clients"),
        }
    ups = [u for source in ("unifi", "nut") for u in (_data(cache, source) or {}).get("ups") or []]
    if ups:
        keys = ("name", "model", "online", "on_battery", "charging", "battery_pct", "runtime_s", "load_w",
                "budget_w", "load_pct", "input_v", "output_v", "anomaly", "last_self_test", "shutdown_minutes",
                "power_cycle_on_restore")
        out["power"] = {"ups": [{k: u.get(k) for k in keys} | {
            "battery_outlets_on": sum(1 for o in u.get("outlets", []) if o["battery"] and o["on"]),
            "surge_outlets_on": sum(1 for o in u.get("outlets", []) if not o["battery"] and o["on"]),
        } for u in ups]}

    ha = _data(cache, "homeassistant")
    if ha:
        out["home_assistant"] = {"version": ha.get("version"), "entities": ha.get("entity_count"),
                                 "unavailable": ha.get("unavailable_count"),
                                 "updates": len(ha.get("updates") or [])}

    sv = _data(cache, "services")
    if sv:
        out["services"] = [{"name": s.get("name"), "group": s.get("group"), "state": s.get("state"),
                            "response_ms": s.get("ms")} for s in sv.get("services", [])]

    gh = _data(cache, "github")
    if gh:
        out["github"] = [{"repo": r.get("full_name"), "ci": (r.get("ci") or {}).get("conclusion"),
                          "open_prs": r.get("open_prs"), "dependabot_alerts": r.get("dependabot_alerts"),
                          "release": (r.get("release") or {}).get("tag")} for r in gh.get("repos", [])]

    ws = _data(cache, "websites")
    if ws:
        out["websites"] = []
        for w in ws.get("sites", []):
            http = w.get("http") or {}
            out["websites"].append({
                "name": w.get("name"), "state": http.get("state"), "http_code": http.get("code"),
                "response_ms": http.get("ms"), "cert_days_left": (w.get("cert") or {}).get("days"),
                "missing_headers": [k for k, ok in (http.get("headers") or {}).items() if not ok],
                "ci": ((w.get("github") or {}).get("ci") or {}).get("conclusion"),
            })

    pr = _data(cache, "protect")
    if pr and include_security:
        out["protect"] = {"arm_status": (pr.get("nvr") or {}).get("arm_status"),
                          "devices": [{"kind": d.get("kind"), "name": d.get("name"), "state": d.get("state")}
                                      for d in pr.get("devices", [])]}
    return out
